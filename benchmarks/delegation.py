"""Delegation in Claude Desktop against Claude alone, run by hand. DELEGATION_BENCHMARK.md explains the steps and the limits.

Nothing here can drive Claude Desktop, and nothing pretends to. The owner sends two prompts there: one asks Claude to
delegate through the MCP server of this project, the other does not. This program gives the prompts, times the runs and
scores what comes back: the final answer by a key, and the delegated work by the server's own records.

- `python -m benchmarks.delegation show` prints both prompts.
- `... run delegated DIR` and `... run claude-only DIR` guide one run and save it in DIR.
- `... report DIR` scores the saved runs. It reads the server's database and never writes to it.

This program calls no provider. The delegated run does, through Claude Desktop and the server, and DeepSeek is paid.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
from collections import Counter
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path

from benchmarks.claims import _numbers
from benchmarks.cold_store import (ANSWER_FORM, ENERGY_MWH, ESTIMATE, FACTS, QUESTION, RANKING, SOURCES, TOTALS, TOWNS,
                                   WITHDRAWN, pack)
from benchmarks.scores import one_line
from orchestra import budget, config, quality
from orchestra.database import ReadOnlyStore, Store

ARMS = ("delegated", "claude-only")
DELEGATE = """Use the ai-orchestra tools for this. Create a project with the name "{project}" and delegate the reading of the sources to its DeepSeek workers. How you split the work is your decision. Wait until the plan is settled, check what the workers found, and then combine it into the answer. The answer is your responsibility."""
NOT_ITEMIZED = "not itemized"


def sentences(text: str) -> list[str]:
    return [s for part in re.split(r"(?<=[.!?])\s+|\n+", text) if (s := one_line(part))]


SENTENCES = {name: sentences(text) for name, text in SOURCES.items()}
IN_SOURCES = _numbers(" ".join(SOURCES.values()))
CALCULATED = {str(n) for town, f in FACTS.items() for n in (12 * f["monthly_rent"], ENERGY_MWH * f["energy_price"], TOTALS[town])}


def _plain(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _number(value: float) -> str:
    """A number from an answer in the form that _numbers() gives."""
    return str(int(value)) if value == int(value) else str(value)


def _holds(text: object, quote: object) -> bool:
    return isinstance(quote, str) and bool(quote.strip()) and quality._contains(text, quote)


# --- the final answer, in the same way for both runs -------------------------------

def answer_in(reply: str) -> dict | None:
    """The JSON answer in a reply that was copied out of Claude Desktop, with or without its code fence."""
    for text in [*reversed(re.findall(r"```(?:json)?[ ]*\n(.*?)```", reply, re.S)), reply[reply.find("{"):reply.rfind("}") + 1]]:
        with suppress(ValueError):
            if isinstance(answer := json.loads(text), dict) and "towns" in answer:
                return answer
    return None


def _get(answer: object, *keys: str) -> object:
    for key in keys:
        answer = answer.get(key) if isinstance(answer, dict) else None
    return answer


def final(answer: dict | None) -> dict:
    """The 22 checks of the key, whether each fact has a genuine quote, and what no source supports."""
    checks, supported, invented = {}, {}, []
    for town, facts in FACTS.items():
        for name, value in facts.items():
            key, given, quote = f"{town} {name}", _get(answer, "towns", town, name, "value"), _get(answer, "towns", town, name, "quote")
            right = checks[key] = _plain(given) and given == value
            supported[key] = (right and _get(answer, "towns", town, name, "source") == town.lower()
                              and _holds(SOURCES[town.lower()], quote) and str(value) in _numbers(quote))
            if _plain(given) and _number(given) not in IN_SOURCES:
                invented.append(f"{key}: {_number(given)}")
        checks[f"{town} first_year_cost"] = _get(answer, "towns", town, "first_year_cost") == TOTALS[town]
    checks["ranking"] = _get(answer, "ranking") == RANKING

    named = _get(answer, "disagreements")
    named = [d for d in named if isinstance(d, dict)] if isinstance(named, list) else []
    town, fact, estimate = ESTIMATE
    real = [d for d in named if d.get("town") == town and isinstance(d.get("values"), list)
            and {estimate, FACTS[town][fact]} <= {v for v in d["values"] if _plain(v)}]
    checks["disagreement"] = bool(real)
    checks["members_in_favour"] = isinstance(answer, dict) and answer.get("members_in_favour", 0) is None

    town, fact, figure = WITHDRAWN
    fee, total = _get(answer, "towns", town, fact, "value"), _get(answer, "towns", town, "first_year_cost")
    checks["withdrawn figure"] = _plain(fee) and _plain(total) and fee != figure and total != TOTALS[town] - FACTS[town][fact] + figure
    summary = _numbers(str(_get(answer, "summary") or ""))
    return {"checks": checks, "supported": supported, "invented": invented, "other_disagreements": len(named) - len(real),
            "summary_numbers": sorted(summary - IN_SOURCES - CALCULATED)}


# --- what the runtime recorded -------------------------------------------------------

def _tasks(store: Store, plan_ids: list[str]) -> list[dict]:
    return [store.get_task(t["id"]) for plan_id in plan_ids for t in store.get_plan(plan_id)["tasks"]]


def split(store: Store, plan_ids: list[str]) -> dict:
    """How Claude divided the work, and whether the workers got the sources as they are."""
    plans = [store.get_plan(plan_id) for plan_id in plan_ids]
    sent = [set(sentences(t["context"])) for t in _tasks(store, plan_ids)]
    everything = set().union(*sent)
    originals = {s for part in SENTENCES.values() for s in part}

    def depth(needs: dict[str, list[str]], key: str) -> int:
        return 1 + max((depth(needs, other) for other in needs[key]), default=0)
    chains = [depth(needs, key) for needs in ({t["task_key"]: t["depends_on"] for t in p["tasks"]} for p in plans) for key in needs]
    return {"plans": len(plans), "tasks": len(sent), "dependencies": sum(len(t["depends_on"]) for p in plans for t in p["tasks"]),
            "longest_chain": max(chains, default=0),
            "sentences_sent": {name: [len(everything & set(part)), len(part)] for name, part in SENTENCES.items()},
            "sent_again": sum(len(s & originals) for s in sent) - len(everything & originals),
            "own_sentences": sorted(everything - originals),
            "numbers_not_in_the_sources": sorted(_numbers(" ".join(everything)) - IN_SOURCES)}


def workers(store: Store, plan_ids: list[str]) -> dict:
    """What the workers found, by the key, and whether their quotes are in the originals and not only in what Claude sent."""
    tasks = _tasks(store, plan_ids)
    states, found, supported, to_read, quotes = Counter(), set(), set(), [], []
    traps = {str(WITHDRAWN[2]), str(ESTIMATE[2])}
    for task in tasks:
        if task["status"] != "COMPLETED":
            continue
        record = quality.registry(store, task["id"])
        given = [town for town in TOWNS if set(sentences(task["context"])) & set(SENTENCES[town.lower()][1:])]
        evidence = {e["number"]: e for e in record["evidence"]}
        quotes += [e for e in evidence.values() if e["quote"].strip() and e["source_type"] != "model knowledge"]
        for finding in record["findings"]:
            states[finding["state"]] += 1
            numbers = _numbers(finding["text"])
            about = [town for town in TOWNS if town.lower() in finding["text"].lower()] or (given if len(given) == 1 else [])
            for town in about:
                for name, value in FACTS[town].items():
                    if str(value) in numbers:
                        found.add(f"{town} {name}")
                        if any(str(value) in _numbers(q := evidence[n]["quote"]) and _holds(SOURCES[town.lower()], q)
                               for n in finding["evidence"]):
                            supported.add(f"{town} {name}")
            if numbers & traps or numbers - IN_SOURCES - CALCULATED:
                to_read.append(f"{task['task_key']}: {finding['text']}")
    genuine = [any(_holds(text, e["quote"]) for text in SOURCES.values()) for e in quotes]
    return {"statuses": dict(Counter(t["status"] for t in tasks)), "findings": dict(states), "found": sorted(found),
            "supported": sorted(supported), "quotes": len(quotes), "quotes_in_the_originals": sum(genuine),
            "sourced_but_not_in_the_originals": sum(e["state"] == quality.SOURCED and not ok for e, ok in zip(quotes, genuine)),
            "to_read": to_read}


def handed_on(found: list[str], checks: dict[str, bool]) -> dict:
    """What became of the 15 facts between the workers and the final answer."""
    facts = [f"{town} {name}" for town, f in FACTS.items() for name in f]
    names = {(True, True): "kept", (False, True): "repaired", (True, False): "lost", (False, False): "passed_on"}
    counts = Counter(names[fact in found, checks[fact]] for fact in facts)
    return {name: counts[name] for name in names.values()}


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def deepseek(store: Store, project_id: str, plan_ids: list[str]) -> dict:
    """Calls, tokens and cost of the workers, as the server recorded them for this project."""
    used = [row for row in store.usage_summary(project_id) if row["provider"] == "deepseek"]
    return {"calls": sum(u["calls"] for u in used), "failed_calls": sum(u["errors"] + u["unfinished"] for u in used),
            "retries": sum(max(t["attempts"] - 1, 0) for t in _tasks(store, plan_ids))} | {
            name: sum(u[column] or 0 for u in used) for name, column in (
                ("input_tokens", "input_tokens"), ("cached_tokens", "cache_read_tokens"), ("output_tokens", "output_tokens"),
                ("cost_usd", "cost_usd"), ("reserved_usd", "reserved_usd"))}


def times(store: Store, project_id: str, plan_ids: list[str], sent: datetime, finished: datetime) -> dict[str, float]:
    """The run in three parts. The middle is from the server's records, the ends are the owner's key presses."""
    planned = min(_time(store.get_plan(plan_id)["created_at"]) for plan_id in plan_ids)
    with store.connect() as c:
        ends = [_time(r["ts"]) + timedelta(milliseconds=r["latency_ms"] or 0) for r in c.execute(
            "SELECT ts, latency_ms FROM api_calls WHERE project_id=? AND provider='deepseek'", (project_id,))]
    done = max([planned, *ends])
    return {name: round(part.total_seconds(), 2) for name, part in (
        ("before the first plan", planned - sent), ("workers", done - planned), ("after the last worker", finished - done))}


# --- a run ---------------------------------------------------------------------------

def prompt(arm: str, project: str) -> str:
    return "\n\n".join([QUESTION, *([DELEGATE.format(project=project)] if arm == "delegated" else []), ANSWER_FORM, pack()])


def digest() -> str:
    """Compare two runs only when this is the same: question, answer form, sources, delegation and key."""
    return hashlib.sha256(json.dumps([*(prompt(arm, "") for arm in ARMS), FACTS, RANKING], sort_keys=True).encode()).hexdigest()


def save(out: Path, arm: str, project: str | None, sent: datetime, finished: datetime, reply: str, settings: str,
         others_off: str) -> Path:
    number = 1 + max((int(p.name.split("-")[0]) for p in out.glob("[0-9]*-*.json")), default=0)
    path = out / f"{number}-{arm}.json"
    path.write_text(json.dumps({
        "arm": arm, "number": number, "project": project, "sent": sent.isoformat(), "finished": finished.isoformat(),
        "settings": settings, "others_off": others_off, "conditions_sha256": digest(), "reply": reply},
        indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def steps(arm: str, project: str | None) -> str:
    """What the owner does in Claude Desktop before sending. The names of its switches can differ between versions."""
    if arm == "delegated":
        currency, cap, _ = budget.cap(config.load(), "deepseek")
        server = f"""3. Leave ai-orchestra on and every other connector off. If Claude Desktop asks before it uses a tool, allow only
   create_project, submit_plan, delegate_task, get_plan, get_task and get_evidence.
   Allow them at once: the time until you click counts in the run.
   This run is paid: the workers call DeepSeek, up to the daily cap of {currency} {cap:g} for the project "{project}".
   It is recorded in the database of the server that Claude Desktop uses, like any other work."""
    else:
        server = """3. Switch ai-orchestra off for this chat, and every other connector too."""
    return f"""== {arm} run, in Claude Desktop ==
The prompt is on the clipboard now.
1. Open a new chat, outside any Claude project.
2. Choose the same model and thinking setting as in the other run. Switch off web search, memory and the search in past
   chats: the second run could find the answer of the first.
{server}
4. Paste the prompt. Do not add anything, and do not answer questions about the task.
"""


def _terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _copy(text: str) -> None:
    subprocess.run(["/usr/bin/pbcopy"], input=text.encode(), env={"LC_CTYPE": "UTF-8"}, check=True)


def _pasted() -> str:
    return subprocess.run(["/usr/bin/pbpaste"], capture_output=True, env={"LC_CTYPE": "UTF-8"}, check=True).stdout.decode()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def run(arm: str, out: Path) -> Path:
    if not _terminal():
        raise ValueError("a run needs a person in Terminal, who sends the prompt in Claude Desktop")
    out.mkdir(parents=True, exist_ok=True)
    project = f"Delegation benchmark {_now().astimezone():%Y-%m-%d %H.%M.%S}" if arm == "delegated" else None
    told = steps(arm, project)
    _copy(prompt(arm, project or ""))
    print(told)
    input("Press Enter at the moment you send the prompt. ")
    sent = _now()
    input("Press Enter at the moment the reply is complete. ")
    finished = _now()
    input("Copy the whole reply with the copy button under it, then press Enter. ")
    reply = _pasted()
    while answer_in(reply) is None and input("The clipboard holds no answer in the asked form. Copy the reply and press Enter,"
                                             " or type keep to save it as it is: ").strip() != "keep":
        reply = _pasted()
    settings = input("Model and thinking setting that Claude Desktop shows: ").strip()
    others_off = input("Were web search, memory, past chats and other connectors off (yes or no)? ").strip().lower()
    return save(out, arm, project, sent, finished, reply, settings, others_off)


# --- what is shown ---------------------------------------------------------------------

def score(record: dict, store: Store | None) -> dict:
    sent, finished = _time(record["sent"]), _time(record["finished"])
    answer = answer_in(record["reply"])
    made = {k: record[k] for k in ("arm", "number", "project", "settings", "others_off", "conditions_sha256")} | {
        "answered": answer is not None, "seconds": round((finished - sent).total_seconds(), 2), "final": final(answer)}
    project = next((p for p in store.list_projects() if p["name"] == record["project"]), None) if store else None
    if project and (plans := [p["id"] for p in store.list_plans(project["id"])]):
        made |= {"split": split(store, plans), "workers": workers(store, plans), "deepseek": deepseek(store, project["id"], plans),
                 "times": times(store, project["id"], plans, sent, finished)}
        made["handed_on"] = handed_on(made["workers"]["found"], made["final"]["checks"])
    return made


def scores(out: Path) -> list[dict]:
    records = [json.loads(p.read_text(encoding="utf-8")) for p in out.glob("[0-9]*-*.json")]
    if not records:
        raise ValueError(f"there is no recorded run in {out}")
    store = ReadOnlyStore(config.load().db_path) if any(r["arm"] == "delegated" for r in records) else None
    return [score(r, store if r["arm"] == "delegated" else None) for r in sorted(records, key=lambda r: r["number"])]


def _notes(s: dict) -> list[tuple[str, list]]:
    """What stands under the table for one run."""
    notes = []
    if s["arm"] == "delegated" and "split" not in s:
        notes.append(("NOT A DELEGATED RUN", [f"the database has no plan in a project named {s['project']!r}, so this answer is Claude's own"]))
    elif "split" in s and not s["workers"]["statuses"].get("COMPLETED"):
        notes.append(("NOT A DELEGATED RUN", ["no worker finished a task, so this answer is Claude's own"]))
    if not s["answered"]:
        notes.append(("answer", ["the reply holds no readable answer"]))
    if s["others_off"] != "yes":
        notes.append(("conditions", ["web search, memory, past chats and other connectors were not confirmed to be off"]))
    notes += [("settings, as typed by the owner", [s["settings"] or "none"]),
              ("not right", [k for k, ok in s["final"]["checks"].items() if not ok]), ("invented", s["final"]["invented"]),
              ("numbers in the summary without a basis", s["final"]["summary_numbers"])]
    if "split" in s:
        sent = [f"{source} {a} of {b}" for source, (a, b) in s["split"]["sentences_sent"].items()]
        notes += [("the split", [f"{s['split']['plans']} plans", f"{s['split']['tasks']} tasks", f"{s['split']['dependencies']} dependencies",
                                 f"longest chain {s['split']['longest_chain']}"]),
                  ("tasks", [f"{n} {status}" for status, n in s["workers"]["statuses"].items()]),
                  ("findings", [f"{n} {state}" for state, n in s["workers"]["findings"].items()]),
                  ("sentences sent word for word", [*sent, f"{s['split']['sent_again']} sent again"]),
                  ("numbers sent that no source has", s["split"]["numbers_not_in_the_sources"]),
                  ("findings to read by hand", s["workers"]["to_read"])]
    return notes


def table(made: list[dict]) -> str:
    rows = [("", lambda s: f"{s['arm']} {s['number']}"),
            ("right, of 22", lambda s: sum(s["final"]["checks"].values())),
            ("facts with a genuine quote, of 15", lambda s: sum(s["final"]["supported"].values())),
            ("facts with an invented value", lambda s: len(s["final"]["invented"])),
            ("other disagreements named", lambda s: s["final"]["other_disagreements"]),
            ("seconds, by the owner's key presses", lambda s: s["seconds"]),
            *((f"  {name}", lambda s, name=name: s["times"][name]) for name in ("before the first plan", "workers", "after the last worker")),
            ("Claude: tokens and cost", lambda s: NOT_ITEMIZED),
            ("DeepSeek: calls, retries", lambda s: f"{s['deepseek']['calls']}, {s['deepseek']['retries']}"),
            ("DeepSeek: input tokens, of them cached", lambda s: f"{s['deepseek']['input_tokens'] + s['deepseek']['cached_tokens']}, {s['deepseek']['cached_tokens']}"),
            ("DeepSeek: output tokens", lambda s: s["deepseek"]["output_tokens"]),
            ("DeepSeek: recorded cost", lambda s: f"${s['deepseek']['cost_usd']:.4f}"),
            ("DeepSeek: reserved, cost unknown", lambda s: f"${s['deepseek']['reserved_usd']:.4f}"),
            ("workers: facts found, of 15", lambda s: len(s["workers"]["found"])),
            ("workers: with a genuine quote", lambda s: len(s["workers"]["supported"])),
            ("workers: quotes in the originals", lambda s: f"{s['workers']['quotes_in_the_originals']} of {s['workers']['quotes']}"),
            ("workers: sourced, but not there", lambda s: s["workers"]["sourced_but_not_in_the_originals"]),
            ("Claude kept, repaired", lambda s: f"{s['handed_on']['kept']}, {s['handed_on']['repaired']}"),
            ("Claude lost, passed on", lambda s: f"{s['handed_on']['lost']}, {s['handed_on']['passed_on']}")]

    def cell(show, s: dict) -> str:
        try:
            return str(show(s))
        except KeyError:  # nothing was delegated
            return "-"
    lines = [f"{label:40}" + "".join(f"{cell(show, s):>16}" for s in made) for label, show in rows]
    if len({(s["conditions_sha256"], s["settings"].lower()) for s in made}) > 1:
        lines += ["", "NOT COMPARABLE: the runs had different texts or different settings in Claude Desktop."]
    for s in made:
        lines += ["", f"{s['arm']} {s['number']}", *(f"  {label}: {'; '.join(map(str, values))}" for label, values in _notes(s) if values)]
    return "\n".join([*lines, "", "Claude Desktop runs on a subscription. Orchestra does not see its tokens or their cost, so none are given here."])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m benchmarks.delegation", description="Delegation in Claude Desktop against Claude alone")
    sub = parser.add_subparsers(dest="do", required=True)
    sub.add_parser("show", help="print both prompts")
    one = sub.add_parser("run", help="guide one run in Claude Desktop and save it")
    one.add_argument("arm", choices=ARMS)
    one.add_argument("dir", type=Path)
    sub.add_parser("report", help="score the saved runs").add_argument("dir", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.do == "show":
            print("\n\n".join(f"== {arm} ==\n{prompt(arm, 'Delegation benchmark ...')}" for arm in ARMS))
        elif args.do == "run":
            print(f"Saved: {run(args.arm, args.dir)}")
        else:
            print(table(scores(args.dir)))
    except (ValueError, OSError, budget.BudgetError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
