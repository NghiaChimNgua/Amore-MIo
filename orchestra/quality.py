"""Evidence Registry and quality gate: a worker's result is checked here before its task is COMPLETED.

Every finding needs evidence, and every quote must be in the source the task was given. The check runs on this
Mac and calls no model. A result that fails is held (ESCALATED) until the owner decides in Terminal, never over
MCP. This is separate from gate.py, which decides what document text may leave the Mac. Errors and audit entries
hold numbers and fixed texts only: findings and quotes can repeat a document.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import unicodedata

from orchestra import gate
from orchestra.agents.deepseek_worker import CONTEXT, MODEL_KNOWLEDGE, RESULT_FIELDS_FOR_DEPENDENTS
from orchestra.database import InvalidTransition, Store

log = logging.getLogger(__name__)
DECISIONS = {"accept": "COMPLETED", "retry": "PENDING", "cancel": "CANCELLED"}
SOURCED, UNVERIFIED, UNSUPPORTED = "sourced", "unverified", "unsupported"
# A model read the value from a picture, and nothing on this Mac can compare the two.
READ_FROM_PICTURE = {"source_type": "document", "state": UNVERIFIED, "problem": None, "unit_id": None,
                     "source_task_id": None}


# --- the check -------------------------------------------------------------------

def _one_line(text: str) -> str:
    # NFC, not NFKC: that would also turn 10² into 102
    return " ".join(unicodedata.normalize("NFC", text).split())


def _contains(text: str, quote: str) -> bool:
    """Whether the text holds the quote word for word, without cutting a number or dropping its minus sign."""
    quote = _one_line(quote)
    before = r"(?<!\d)(?<!\d[.,])(?<!(?<!\w)[-−])" if quote[0].isdigit() else ""  # the - in 3-5 is no sign
    after = r"(?!\d)(?![.,]\d)" if quote[-1].isdigit() else ""
    return re.search(before + re.escape(quote) + after, _one_line(text)) is not None


def _texts(value: object) -> list[str]:
    """Every string in a result. Results from before migration 7 can have any form."""
    if isinstance(value, dict):
        value = list(value.values())
    return [value] if isinstance(value, str) else [t for v in value for t in _texts(v)] if isinstance(value, list) else []


def _sourced_quotes(store: Store, task_id: str, known: dict[str, list[str]]) -> list[str]:
    """What an earlier task took word for word from its own sources. Its findings are conclusions, not sources.
    `known` keeps the answers for one check, because tasks can share their dependencies."""
    if task_id not in known:
        # Before Phase 4.1 a quote of a finding was recorded as sourced too, so a quote from a task needs its origin.
        known[task_id] = [
            e["quote"] for e in registry(store, task_id)["evidence"] if e["state"] == SOURCED and (
                e["source_type"] != "task"
                or any(_contains(q, e["quote"]) for q in _sourced_quotes(store, e["source_task_id"], known)))]
    return known[task_id]


def _trace(task: dict, units: list[dict] | None, earlier: list[tuple[dict, list[str]]], e: dict) -> dict:
    """Find the source of one piece of evidence. `units` are the document parts the task was given, if any, and
    `earlier` the tasks it depends on, each with its sourced quotes."""
    name, quote, location = _one_line(e["source"]).lower(), e["quote"], e["location"].strip().strip("[]")

    def found(source_type: str, problem: str | None = None, state: str = SOURCED, **link) -> dict:
        # every field is always set, so that none of the worker's own fields can stand in for it
        return {"source_type": source_type, "state": UNSUPPORTED if problem else state, "problem": problem,
                "unit_id": None, "source_task_id": None} | link

    if name == MODEL_KNOWLEDGE:
        return found("model knowledge", state=UNVERIFIED)
    source, sourced = next(
        ((d, quotes) for d, quotes in earlier if name == f"task {d['task_key']}".lower()
         or (name + ":").startswith(f"result of earlier task {d['task_key']}:".lower())), (None, []))
    is_document = units is not None and name in (CONTEXT, "context", f"document {units[0]['document_id']}".lower())
    if source is None and not is_document and not (task["context"] and name in (CONTEXT, "context")):
        return found("unknown", "names a source the task was not given")
    source_type = "task" if source else "document" if is_document else "context"
    if not quote.strip():
        return found(source_type, "has no quote")
    missing = "has a quote that is not in its source"
    if source:
        given = _texts({k: (source["result"] or {}).get(k) for k in RESULT_FIELDS_FOR_DEPENDENTS})
        if not any(_contains(t, quote) for t in given):
            return found(source_type, missing, source_task_id=source["id"])
        # a claim from memory or a conclusion stays one, however many tasks repeat it
        state = SOURCED if any(_contains(q, quote) for q in sourced) else UNVERIFIED
        return found(source_type, state=state, source_task_id=source["id"])
    if is_document:
        parts = [u for u in units if gate.in_part(u["locator"], location)]
        if not parts:
            return found(source_type, "names a part the task was not given")
        unit = next((u for u in parts if _contains(gate.unit_text(u), quote)), None)
        return found(source_type, unit_id=unit["id"]) if unit else found(source_type, missing)
    return found(source_type, None if _contains(task["context"], quote) else missing)


def check(store: Store, task: dict) -> tuple[list[dict], list[dict], list[str]]:
    """Compare a result with what the task was given. Returns its findings, its evidence and the problems."""
    preview_id = gate.for_task(store, task["id"])
    from_picture = preview_id is not None and gate.picture_source(store, preview_id) is not None
    units = gate.sent_units(store, preview_id) if preview_id and not from_picture else None
    known = {}
    earlier = [(d, _sourced_quotes(store, d["id"], known)) for d in store.dependency_results(task["id"])]
    result = task["result"]
    evidence = [e | {"number": n} | (READ_FROM_PICTURE if from_picture else _trace(task, units, earlier, e))
                for n, e in enumerate(result["evidence"], 1)]
    problems = [f"evidence {e['number']} {e['problem']}" for e in evidence if e["problem"]]
    findings = []
    for n, text in enumerate(result["findings"], 1):
        linked = {e["state"] for e in evidence if n in e["supports"]}
        state = UNSUPPORTED if not linked or UNSUPPORTED in linked else SOURCED if SOURCED in linked else UNVERIFIED
        findings.append({"number": n, "text": text, "state": state})
        if not linked:
            problems.append(f"finding {n} has no evidence")
    return findings, evidence, problems if findings else [*problems, "the result has no findings"]


def review(store: Store, task_id: str) -> dict:
    """Decide a result that waits in REVIEW, and record its findings and evidence in the same transaction."""
    task = store.get_task(task_id)
    if task["status"] != "REVIEW":
        raise InvalidTransition(f"{task_id} is {task['status']}, not REVIEW")
    try:
        findings, evidence, problems = check(store, task)
    except sqlite3.Error:  # for example a locked database: the next scheduler pass tries again
        raise
    except Exception:
        log.exception("the check of %s failed", task_id)
        findings, evidence, problems = [], [], ["the check failed; see orchestra.log"]
    more = f"; and {len(problems) - 10} more" if len(problems) > 10 else ""
    return store.transition(
        task_id, "ESCALATED" if problems else "COMPLETED", result=task["result"], actor="quality-gate",
        error=f"held for the owner: {'; '.join(problems[:10])}{more}" if problems else None,
        also=lambda c: _record(c, task, findings, evidence))


# --- the registry ----------------------------------------------------------------

def _record(c: sqlite3.Connection, task: dict, findings: list[dict], evidence: list[dict]) -> None:
    key = task["id"], task["attempts"]
    ids = [c.execute("INSERT INTO findings (task_id, attempt, number, text, state) VALUES (?,?,?,?,?)",
                     (*key, f["number"], f["text"], f["state"])).lastrowid for f in findings]
    for e in evidence:
        evidence_id = c.execute(
            "INSERT INTO evidence (task_id, attempt, number, claim, source, location, quote, source_type, unit_id,"
            " source_task_id, state, problem) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (*key, *(e[k] for k in ("number", "claim", "source", "location", "quote", "source_type", "unit_id",
                                    "source_task_id", "state", "problem")))).lastrowid
        c.executemany("INSERT INTO finding_evidence (finding_id, evidence_id) VALUES (?,?)",
                      [(ids[n - 1], evidence_id) for n in sorted(set(e["supports"]))])


def registry(store: Store, task_id: str) -> dict:
    """The findings of a task's last attempt, their evidence, and where each piece comes from."""
    task = store.get_task(task_id)
    key = task_id, task["attempts"]
    with store.connect() as c:
        findings = [dict(r) | {"evidence": []} for r in c.execute(
            "SELECT id, number, text, state FROM findings WHERE task_id=? AND attempt=? ORDER BY number", key)]
        evidence = [dict(r) for r in c.execute(
            "SELECT id, number, claim, source, location, quote, source_type, source_task_id, state, problem, unit_id"
            " FROM evidence WHERE task_id=? AND attempt=? ORDER BY number", key)]
        for f in findings:
            f["evidence"] = [n for n, in c.execute(
                "SELECT e.number FROM finding_evidence l JOIN evidence e ON e.id=l.evidence_id WHERE l.finding_id=?"
                " ORDER BY e.number", (f.pop("id"),))]
        for e in evidence:
            del e["id"]
            unit = c.execute(
                "SELECT d.id, d.original_name, d.sha256, u.locator, u.unit_type, u.extraction_method, u.confidence,"
                " u.warnings FROM document_units u JOIN documents d ON d.id=u.document_id WHERE u.id=?",
                (e.pop("unit_id"),)).fetchone()
            e["document"] = dict(unit) | {"warnings": json.loads(unit["warnings"])} if unit else None
    return {"task_id": task_id, "title": task["title"], "status": task["status"], "attempt": task["attempts"],
            "error": task["error"], "findings": findings, "evidence": evidence}


# --- the owner's decision --------------------------------------------------------

def decide(store: Store, task_id: str, decision: str) -> dict:
    """Accept, repeat or reject a held result. The registry stays as it is. A repeat takes the held answer off the
    task, so that it is not shown later without the states of its findings."""
    task = store.get_task(task_id)
    if task["status"] != "ESCALATED":
        raise ValueError(f"{task_id} is {task['status']}; only an ESCALATED task needs a decision")
    if decision not in DECISIONS:
        raise ValueError(f"the decision must be one of {', '.join(DECISIONS)}")
    return store.transition(
        task_id, DECISIONS[decision], result=task["result"], actor="owner",
        error="rejected by the owner" if decision == "cancel" else None,
        also=lambda c: decision == "retry" and c.execute("UPDATE tasks SET result=NULL WHERE id=?", (task_id,)))
