"""Offline benchmark of the local parts: `uv run python -m benchmarks [--out FILE]`. PHASE7_PLAN.md explains the numbers.

Everything runs in a temporary folder with its own database. No provider is called. The result holds counts, times
and versions only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path
from statistics import median

from benchmarks import fixtures, scores
from orchestra import config, documents, gate, planner, quality
from orchestra.agents import deepseek_worker
from orchestra.database import Store

CONFIG = config.PROJECT_ROOT / "config"
RUNS = 3
LIMIT_S = 300  # for the whole command; one file has the 30 s limit of the import
DOCUMENT_LIMITS = dict(zip(gate.LIMITS, (2.0, 10.0)))  # USD; nothing is sent, so nothing is spent
PACKAGES = ("openpyxl", "pdfplumber", "pillow", "pyobjc-framework-Quartz", "pyobjc-framework-Vision", "pypdf",
            "python-docx", "python-pptx", "XlsxWriter")
NOT_MEASURED = ("real scans, photos, handwriting and stamps", "real business documents", "languages other than English and Vietnamese",
                "long files and the 30 s limit", "charts in DOCX files", "answers of DeepSeek or Claude, their cost and their speed")


class TimeUp(Exception):
    pass


def _environment(ocr: dict) -> dict:
    chip = subprocess.run(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True, timeout=5)
    return {"python": platform.python_version(), "macos": platform.mac_ver()[0], "chip": chip.stdout.strip() or platform.machine(),
            "packages": {name: version(name) for name in PACKAGES},
            "ocr": {k: ocr[k] for k in ("engine", "request", "revision", "languages", "language_correction") if k in ocr}}


def _code() -> str:
    """Which pipeline was measured."""
    total = hashlib.sha256()
    for path in sorted((config.PROJECT_ROOT / "orchestra").rglob("*.py")):
        total.update(path.relative_to(config.PROJECT_ROOT).as_posix().encode() + hashlib.sha256(path.read_bytes()).digest())
    return total.hexdigest()


def unsupported(capability: str, tried: int, handled: int, reported: bool) -> dict:
    return {"capability": capability, "status": "no longer unsupported: measure it" if handled else "unsupported",
            "tried": tried, "handled": handled, "reported": reported}


# --- files -------------------------------------------------------------------------

def _import(cfg: config.Config, store: Store, project: str, file: fixtures.File) -> tuple[dict, float]:
    """The real import, with its child process, its time limit and the database."""
    (documents.inbox(cfg) / file.name).write_bytes(file.data)
    started = time.perf_counter()
    try:
        found = documents.ingest(cfg, store, project, file.name)
    except documents.DocumentError:
        return {"units": [], "warnings": [], "metadata": {}, "refused": True}, time.perf_counter() - started
    seconds = time.perf_counter() - started
    return documents.get_document(store, found["id"]), seconds


def _probe(file: fixtures.File, doc: dict) -> dict:
    wanted, gap = file.truth
    handled = any(u["unit_type"] == "chart_metadata" if wanted == "chart" else wanted in u["content"] for u in doc["units"])
    return unsupported(file.case, 1, int(handled), any(gap in w.lower() for w in doc["warnings"]))


# --- evidence ----------------------------------------------------------------------

def _answered(store: Store, plan: dict, findings: list[str], evidence: list[dict]) -> tuple[list[str], float]:
    """Give the queued task this answer, as if a worker had written it. Returns the states that the check gave."""
    answer = {"status": "completed", "summary": "made up", "findings": findings, "evidence": evidence, "methodology": [],
              "assumptions": [], "limitations": [], "risk_signals": [], "confidence": 0.5, "recommended_next_steps": []}
    if problems := deepseek_worker.validate(answer):
        raise ValueError(f"the made-up answer is malformed: {problems[0]}")
    task = store.claim_next("benchmark", 60, 10, "benchmark")
    if task != plan["tasks"][0]["id"]:
        raise RuntimeError("another task was in the queue")
    store.transition(task, "RUNNING")
    store.transition(task, "REVIEW", result=answer)
    started = time.perf_counter()
    quality.review(store, task)
    seconds = time.perf_counter() - started
    return [f["state"] for f in quality.registry(store, task)["findings"]], seconds


def _evidence(cfg: config.Config, store: Store, project: str) -> tuple[dict[str, dict], list[float], dict]:
    """The check of Phase 4 on one answer for a context and one for a document. Returns counts by category."""
    context, instructions = "\n".join(fixtures.STATEMENTS), "Say what the source says."
    names = {"context": deepseek_worker.CONTEXT}
    plans = {"context": lambda: planner.submit(cfg, store, project, "benchmark", [
        {"key": "a", "title": "context", "instructions": instructions, "context": context}])}

    def approved() -> dict:
        # The approval is given by this program, for a made-up document in a temporary database. Nothing is sent.
        (documents.inbox(cfg) / "evidence.docx").write_bytes(fixtures.evidence_document())
        document = documents.ingest(cfg, store, project, "evidence.docx")["id"]
        names["document"] = f"Document {document}"
        preview = gate.preview(cfg, store, document, gate.DEEPSEEK, fixtures.APPROVED, instructions)["preview_id"]
        gate.decide(cfg, store, preview, gate.owner_view(cfg, store, preview)[2])
        return gate.queue(cfg, store, preview)
    plans["document"] = approved
    counts, times = {}, []
    right = {"genuine": ("genuine_accepted", quality.SOURCED), "false": ("false_held", quality.UNSUPPORTED),
             "memory": ("memory_labelled", quality.UNVERIFIED)}
    for source, queued in plans.items():
        plan, cases = queued(), [e for e in fixtures.evidence() if e.source == source]
        states, seconds = _answered(store, plan, [f"finding {n}" for n in range(1, len(cases) + 1)], [
            {"supports": [n], "claim": "made up", "source": e.named or names[source], "location": e.part, "quote": e.quote}
            for n, e in enumerate(cases, 1)])
        times.append(seconds)
        for case, state in zip(cases, states, strict=True):
            name, wanted = right[case.expected]
            counts.setdefault(case.category, Counter()).update({case.expected: 1, name: state == wanted})
    # A real quote under a finding that says something else: the check cannot see that.
    states, _ = _answered(store, plans["context"](), ["The route was profitable"] * len(fixtures.STATEMENTS), [
        {"supports": [n], "claim": "made up", "source": names["context"], "location": "", "quote": s}
        for n, s in enumerate(fixtures.STATEMENTS, 1)])
    held = sum(state == quality.UNSUPPORTED for state in states)
    return counts, times, unsupported("whether a finding follows from its quote", len(states), held, False)


# --- the run -----------------------------------------------------------------------

def run() -> dict:
    """Measure everything RUNS times. Raises TimeUp when the whole run takes longer than LIMIT_S."""
    until = time.monotonic() + LIMIT_S

    def in_time():
        if time.monotonic() >= until:
            raise TimeUp(f"stopped at the limit of {LIMIT_S} s; nothing was written")
    in_time()
    made = fixtures.files()
    cases, missing, varied, ocr = {}, {}, set(), {}

    def record(suite: str, case: str, pages: int | None, counts: dict, seconds: list[float]) -> None:
        first = cases.setdefault((suite, case), {"suite": suite, "case": case} | ({"pages": pages} if pages else {})
                                 | {"counts": dict(counts), "seconds": []})
        first["seconds"] += seconds
        if first["counts"] != counts:
            varied.add(f"{suite}: {case}")

    def record_gap(gap: dict) -> None:
        if missing.setdefault(gap["capability"], gap) != gap:
            varied.add(f"unsupported: {gap['capability']}")

    with tempfile.TemporaryDirectory(prefix="orchestra-benchmark-") as folder:
        root = Path(folder)
        shutil.copytree(CONFIG, root / "config")
        cfg = config.load(root)
        # Both only for this run, in memory. settings.yaml can hold an absolute data_dir, which would be the real
        # database, and empty document limits, with which the gate refuses even the made-up document.
        cfg = replace(cfg, data_dir=root / "storage", settings=cfg.settings | DOCUMENT_LIMITS)
        store = Store(cfg.db_path)
        for number in range(1, RUNS + 1):
            project = store.create_project(f"run {number}")["id"]  # a file is imported only once into each project
            for file in made:
                in_time()
                doc, seconds = _import(cfg, store, project, file)
                ocr = ocr or doc["metadata"].get("ocr", {})
                if file.suite == "unsupported":
                    record_gap(_probe(file, doc))
                    continue
                counts = getattr(scores, file.suite)(file.truth, doc["units"])
                record(file.suite, file.case, file.pages, counts | ({"files_refused": 1} if doc.get("refused") else {}), [seconds])
            in_time()
            categories, seconds, gap = _evidence(cfg, store, project)
            record_gap(gap)
            for category, counts in categories.items():
                record("evidence", category, None, dict(counts), [])
            record("evidence", "one whole answer", None, {}, seconds)
        calls = len(store.recent("api_calls"))
    for case in cases.values():
        seconds = case.pop("seconds")
        if seconds:
            case["seconds"] = {"median": round(median(seconds), 3), "min": round(min(seconds), 3), "max": round(max(seconds), 3)}
    return {"date": dt.date.today().isoformat(), "runs": RUNS, "cases_that_varied": sorted(varied), "provider_calls": calls,
            "inputs_sha256": fixtures.digest(made), "orchestra_sha256": _code(), "environment": _environment(ocr),
            "cases": list(cases.values()), "unsupported": list(missing.values()), "not_measured": list(NOT_MEASURED)}


# --- what is shown -----------------------------------------------------------------

TOTALS = {"lines_exact": "lines", "character_edits": "characters", "numbers_exact": "numbers",
          "lines_wrong_unmarked": "lines", "tables_found": "tables", "tables_exact": "tables", "cells_exact": "cells",
          "cells_marked_unreadable": "cells", "cells_wrong_unmarked": "cells", "cells_missing": "cells",
          "charts_found": "charts", "values_exact": "values", "labels_exact": "labels",
          "genuine_accepted": "genuine", "false_held": "false", "memory_labelled": "memory"}


def table(result: dict) -> str:
    out = []
    for case in result["cases"]:
        counts = case["counts"]
        shown = [f"{name} {n} of {counts[TOTALS[name]]}" if name in TOTALS else f"{name} {n}"
                 for name, n in counts.items() if name not in TOTALS.values() and counts.get(TOTALS.get(name), 1)]
        if "seconds" in case:
            shown.append("seconds {median} ({min} to {max})".format(**case["seconds"])
                         + (f" for {case['pages']} pages" if case.get("pages", 1) > 1 else ""))
        out.append(f"{case['suite']:9} {case['case']:38} {', '.join(shown)}")
    out += [f"{'':9} {u['capability']:50} {u['status']}; {u['handled']} of {u['tried']} handled; the import or check"
            f" {'reports the gap' if u['reported'] else 'does NOT report the gap'}" for u in result["unsupported"]]
    return "\n".join([*out, "Not measured: " + "; ".join(result["not_measured"]) + ".", f"Inputs {result['inputs_sha256'][:12]}, "
                      f"{result['runs']} runs, {result['provider_calls']} provider calls."])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m benchmarks", description="Offline benchmark of the local pipeline")
    parser.add_argument("--out", type=Path, help="also write the result to this JSON file")
    args = parser.parse_args(argv)
    if args.out and not args.out.parent.is_dir():
        parser.error("the folder for --out does not exist")  # now, not after the run
    try:
        result = run()
    except TimeUp as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(table(result))
    if args.out:
        args.out.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    if result["cases_that_varied"]:
        print(f"error: not the same in every run: {'; '.join(result['cases_that_varied'])}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
