"""Phase 2 acceptance scenarios: dependencies, parallelism, retries, failure propagation,
cancellation, crash recovery, persistence, idempotency, and CLI / SQLite / result consistency.

Real runtime, simulated DeepSeek transport (phase2_harness.py), one isolated root per
scenario. Evidence: acceptance/phase2/evidence/scenarios.json.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("phase2_harness.py")
OUT = PROJECT / "acceptance/phase2"
STAMP = time.strftime("%H%M%S")
ORCHESTRA = str(Path(sys.prefix) / "bin" / "orchestra")
results: list[dict] = []


def use_root(name: str) -> Path:
    root = OUT / "roots" / f"{name}-{STAMP}"
    shutil.copytree(PROJECT / "config", root / "config")
    for k in [k for k in os.environ if k.startswith(("ANTHROPIC_", "DEEPSEEK_", "ORCHESTRA_MODE"))]:
        del os.environ[k]
    os.environ["ORCHESTRA_ROOT"] = str(root)
    os.environ["ACCEPT_EVENTS"] = str(root / "events.jsonl")
    return root


def check(scenario: str, name: str, ok: bool, detail: object = "") -> None:
    results.append({"scenario": scenario, "check": name, "result": "PASS" if ok else "FAIL", "detail": detail})
    print(("PASS " if ok else "FAIL ") + f"[{scenario}] {name}" + ("" if ok else f" :: {detail}"), flush=True)


def events(root: Path) -> list[dict]:
    p = root / "events.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def max_concurrency(evts: list[dict]) -> int:
    marks = sorted([(e["t"], 1 if e["kind"] == "start" else -1) for e in evts], key=lambda m: (m[0], m[1]))
    cur = best = 0
    for _, d in marks:
        cur += d
        best = max(best, cur)
    return best


def span(evts: list[dict], name: str, attempt: int = 1) -> tuple[float, float | None]:
    s = next(e["t"] for e in evts if e["name"] == name and e["kind"] == "start" and e["attempt"] == attempt)
    e = next((e["t"] for e in evts if e["name"] == name and e["kind"] == "end" and e["attempt"] == attempt), None)
    return s, e


def T(name: str, behaviour: str = "ok", deps=()) -> dict:
    return {"key": name, "title": f"{name}|{behaviour}", "instructions": f"task {name}", "depends_on": list(deps)}


def setup(name: str):
    from tests.acceptance import phase2_harness
    from orchestra import config
    from orchestra.database import Store
    root = use_root(name)
    phase2_harness.install()
    cfg = config.load()
    store = Store(cfg.db_path)
    project = store.create_project(f"acceptance {name}")
    return root, cfg, store, project


def statuses(store, plan_id: str) -> dict:
    return {t["task_key"]: (t["status"], t["attempts"]) for t in store.get_plan(plan_id)["tasks"]}


def run_cli(root: Path, *args: str) -> str:
    """The real `orchestra` command in a fresh process, pointed at one isolated root."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "DEEPSEEK_"))}
    return subprocess.run([ORCHESTRA, *args], capture_output=True, text=True, timeout=60,
                          env=env | {"ORCHESTRA_ROOT": str(root)}).stdout


# --- scenarios ---------------------------------------------------------------

def s_sequential():
    from orchestra import planner
    from orchestra.orchestrator import Orchestrator
    root, cfg, store, prj = setup("sequential")
    plan = planner.submit(cfg, store, prj["id"], "chain", [T("a", "sleep=0.5"), T("b", "sleep=0.5", ["a"]),
                                                          T("c", "ok", ["b"])])
    Orchestrator().run_until_idle(plan["plan_id"])
    ev, st = events(root), statuses(store, plan["plan_id"])
    check("sequential", "all COMPLETED on attempt 1", st == {k: ("COMPLETED", 1) for k in "abc"}, st)
    a, b, c = span(ev, "a"), span(ev, "b"), span(ev, "c")
    check("sequential", "b starts after a ends; c after b ends", b[0] >= a[1] and c[0] >= b[1],
          {"a": a, "b": b, "c": c})
    starts = {e["name"]: e["dependency_results_in_prompt"] for e in ev if e["kind"] == "start"}
    check("sequential", "b's prompt holds a's result, c's holds b's (not a's)",
          starts == {"a": [], "b": ["a"], "c": ["b"]}, starts)
    tasks = {t["task_key"]: t for t in store.get_plan(plan["plan_id"])["tasks"]}
    check("sequential", "stored result of b reflects a", tasks["b"]["result"]["findings"] == ["saw: result of a"],
          tasks["b"]["result"]["findings"])
    return root, plan["plan_id"]


def s_parallel():
    from orchestra import planner
    from orchestra.orchestrator import Orchestrator
    root, cfg, store, prj = setup("parallel")
    plan = planner.submit(cfg, store, prj["id"], "fan out", [T(f"p{i}", "sleep=2") for i in range(6)])
    t0 = time.monotonic()
    Orchestrator().run_until_idle(plan["plan_id"])
    wall = round(time.monotonic() - t0, 1)
    mc = max_concurrency(events(root))
    check("parallel", "6 independent tasks: at most 3 at once, and 3 did run at once", mc == 3, mc)
    check("parallel", "wall time ~2 waves (4-7 s), not 12 s sequential", 4 <= wall < 7, wall)
    check("parallel", "all COMPLETED", set(statuses(store, plan["plan_id"]).values()) == {("COMPLETED", 1)})
    return root, plan["plan_id"]


def s_cross_process():
    from orchestra import planner
    root, cfg, store, prj = setup("crossprocess")
    plan = planner.submit(cfg, store, prj["id"], "two processes", [T(f"x{i}", "sleep=2") for i in range(6)])
    env = os.environ | {"PYTHONPATH": str(PROJECT)}
    # Each process may hold 2 tasks locally (4 in total), but the global limit is 3: if the limit were
    # per process, 4 tasks would run at once.
    procs = [subprocess.Popen([sys.executable, str(HARNESS), "work", "2"], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True) for _ in range(2)]
    for p in procs:
        p.wait(timeout=120)
    ev = events(root)
    pids = sorted({e["pid"] for e in ev})
    check("cross-process", "two OS processes shared the queue", len(pids) == 2, pids)
    check("cross-process", "global limit held: exactly 3 at once across both, not 4",
          max_concurrency(ev) == 3, max_concurrency(ev))
    st = statuses(store, plan["plan_id"])
    check("cross-process", "each task ran exactly once, all COMPLETED",
          set(st.values()) == {("COMPLETED", 1)} and sum(e["kind"] == "start" for e in ev) == 6, st)
    return root, plan["plan_id"]


def s_retries():
    from orchestra import planner
    from orchestra.orchestrator import Orchestrator
    root, cfg, store, prj = setup("retries")
    plan = planner.submit(cfg, store, prj["id"], "retries", [
        T("r503", "fail503=1"), T("rtimeout", "timeout=1"), T("rbadjson", "badjson"),
        T("r401", "http401"), T("rfailed", "worker_failed"), T("rlength", "length")])
    t0 = time.monotonic()
    Orchestrator().run_until_idle(plan["plan_id"])
    st, ev = statuses(store, plan["plan_id"]), events(root)
    expect = {"r503": ("COMPLETED", 2), "rtimeout": ("COMPLETED", 2), "rbadjson": ("FAILED", 3),
              "r401": ("FAILED", 1), "rfailed": ("FAILED", 1), "rlength": ("FAILED", 1)}
    check("retries", "final status and attempts per failure type", st == expect, st)
    g1 = span(ev, "r503", 2)[0] - span(ev, "r503", 1)[1]
    check("retries", "503 retried after >= 30 s", g1 >= 30, round(g1, 1))
    b1 = span(ev, "rbadjson", 2)[0] - span(ev, "rbadjson", 1)[1]
    b2 = span(ev, "rbadjson", 3)[0] - span(ev, "rbadjson", 2)[1]
    check("retries", "malformed output retried with growing delay (>= 30 s, then >= 60 s)", b1 >= 30 and b2 >= 60,
          [round(b1, 1), round(b2, 1)])
    calls = {n: sum(1 for e in ev if e["name"] == n and e["kind"] == "start") for n in expect}
    check("retries", "non-retryable failures called the provider once", all(calls[n] == 1 for n in
                                                                            ("r401", "rfailed", "rlength")), calls)
    errs = {t["task_key"]: t["error"] for t in store.get_plan(plan["plan_id"])["tasks"]}
    check("retries", "error text kept on final failures", all(errs[k] for k in ("rbadjson", "r401", "rfailed", "rlength")),
          errs)
    with store.connect() as c:
        trail = [json.loads(r[0]) for r in c.execute(
            "SELECT a.detail FROM audit_log a JOIN tasks t ON t.id=a.target WHERE t.task_key='rbadjson'"
            " AND a.action='task.status' ORDER BY a.id")]
    check("retries", "audit trail shows RUNNING->PENDING retries with delay 30, 60, then FAILED",
          [(d["from"], d["to"], d.get("retry_in_s")) for d in trail if d["from"] == "RUNNING"]
          == [("RUNNING", "PENDING", 30), ("RUNNING", "PENDING", 60), ("RUNNING", "FAILED", None)],
          [(d["from"], d["to"], d.get("retry_in_s")) for d in trail])
    results.append({"scenario": "retries", "wall_s": round(time.monotonic() - t0, 1)})
    return root, plan["plan_id"]


def s_propagation():
    from orchestra import planner
    from orchestra.orchestrator import Orchestrator
    root, cfg, store, prj = setup("propagation")
    plan = planner.submit(cfg, store, prj["id"], "propagation", [
        T("f1", "worker_failed"), T("f2", "ok", ["f1"]), T("f3", "ok", ["f2"]), T("f4", "ok")])
    Orchestrator().run_until_idle(plan["plan_id"])
    st = statuses(store, plan["plan_id"])
    check("propagation", "f1 FAILED, f2 and f3 BLOCKED, independent f4 COMPLETED",
          {k: v[0] for k, v in st.items()} == {"f1": "FAILED", "f2": "BLOCKED", "f3": "BLOCKED", "f4": "COMPLETED"}, st)
    called = sorted({e["name"] for e in events(root)})
    check("propagation", "blocked tasks never reached the provider", called == ["f1", "f4"], called)
    errs = {t["task_key"]: t["error"] for t in store.get_plan(plan["plan_id"])["tasks"]}
    check("propagation", "BLOCKED tasks name the dependency that stopped them",
          "is FAILED" in errs["f2"] and "is BLOCKED" in errs["f3"], errs)
    return root, plan["plan_id"]


def s_cancel():
    from orchestra import planner
    from orchestra.orchestrator import Orchestrator
    root, cfg, store, prj = setup("cancel")
    plan = planner.submit(cfg, store, prj["id"], "cancel", [
        T("c1", "sleep=4"), T("c2", "ok", ["c1"]), T("c3", "sleep=4"), T("c4", "ok", ["c3"])])
    orch = Orchestrator()
    orch.start_background(poll_s=0.2)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and statuses(store, plan["plan_id"])["c3"][0] != "RUNNING":
        time.sleep(0.1)
    out = planner.cancel(store, plan["plan_id"], actor="acceptance")
    final = planner.wait(store, plan["plan_id"], wait_s=20)
    orch.stop()
    st = {t["task_key"]: t["status"] for t in final["tasks"]}
    check("cancel", "cancel reports 2 cancelled and 2 still running",
          len(out["cancelled"]) == 2 and len(out["still_running"]) == 2, out)
    check("cancel", "running tasks finish COMPLETED; dependents CANCELLED",
          st == {"c1": "COMPLETED", "c2": "CANCELLED", "c3": "COMPLETED", "c4": "CANCELLED"}, st)
    check("cancel", "cancelled tasks never reached the provider",
          sorted({e["name"] for e in events(root)}) == ["c1", "c3"])
    return root, plan["plan_id"]


def s_crash():
    from orchestra import planner
    root, cfg, store, prj = setup("crash")
    plan = planner.submit(cfg, store, prj["id"], "crash", [T("k1", "sleep_first=30"), T("k2", "ok", ["k1"])])
    env = os.environ | {"PYTHONPATH": str(PROJECT)}
    p1 = subprocess.Popen([sys.executable, str(HARNESS), "work"], env=env, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and statuses(store, plan["plan_id"])["k1"][0] != "RUNNING":
        time.sleep(0.2)
    time.sleep(1)
    held = store.get_task(store.get_plan(plan["plan_id"])["tasks"][0]["id"])
    os.kill(p1.pid, signal.SIGKILL)
    p1.wait()
    check("crash", "k1 RUNNING and leased to the worker process before the kill",
          held["status"] == "RUNNING" and held["lease_owner"].endswith(f":{p1.pid}"), held["lease_owner"])
    after_kill = store.get_task(held["id"])
    check("crash", "after SIGKILL the task is still RUNNING (nothing cleaned up)", after_kill["status"] == "RUNNING")
    t0 = time.monotonic()
    p2 = subprocess.run([sys.executable, str(HARNESS), "work"], env=env, capture_output=True, text=True, timeout=120)
    st = statuses(store, plan["plan_id"])
    check("crash", "a new process recovered k1 (attempt 2) and then ran k2",
          st == {"k1": ("COMPLETED", 2), "k2": ("COMPLETED", 1)}, st)
    check("crash", "recovery was immediate (no backoff wait)", time.monotonic() - t0 < 10,
          round(time.monotonic() - t0, 1))
    ev = events(root)
    first = [e for e in ev if e["name"] == "k1"]
    check("crash", "events: attempt 1 started in the killed pid and never ended; attempt 2 in a new pid",
          first[0]["pid"] == p1.pid and first[0]["kind"] == "start"
          and not any(e["kind"] == "end" and e["attempt"] == 1 for e in first)
          and any(e["attempt"] == 2 and e["kind"] == "end" and e["pid"] != p1.pid for e in first),
          [(e["kind"], e["attempt"], e["pid"]) for e in first])
    with store.connect() as c:
        lost = c.execute("SELECT detail FROM audit_log WHERE target=? AND detail LIKE '%worker lost%'",
                         (held["id"],)).fetchone()
    check("crash", "audit log records 'worker lost: worker process ... exited'",
          lost is not None and f":{p1.pid} exited" in lost[0], lost and lost[0])
    with store.connect() as c:
        ledger = c.execute("SELECT status FROM api_calls WHERE task_id=? ORDER BY id", (held["id"],)).fetchall()
    check("crash", "cost ledger keeps the killed call as 'started' (cost unknown), then the retry as 'ok'",
          [r[0] for r in ledger] == ["started", "ok"], [r[0] for r in ledger])
    return root, plan["plan_id"]


def s_idempotency():
    from orchestra import planner
    root, cfg, store, prj = setup("idempotency")
    a = planner.submit(cfg, store, prj["id"], "g", [T("i1")], idempotency_key="key-1")
    b = planner.submit(cfg, store, prj["id"], "g", [T("i1")], idempotency_key="key-1")
    check("idempotency", "same key + same request returns the same plan", a["plan_id"] == b["plan_id"])
    try:
        planner.submit(cfg, store, prj["id"], "g", [T("i1", "sleep=1")], idempotency_key="key-1")
        refused = False
    except ValueError:
        refused = True
    check("idempotency", "same key + different request is refused", refused)
    with store.connect() as c:
        check("idempotency", "only one plan stored", c.execute("SELECT COUNT(*) FROM plans").fetchone()[0] == 1)
    return root, a["plan_id"]


# --- consistency and persistence (fresh processes, read-only) ------------------

def consistency(name: str, root: Path, plan_id: str) -> None:
    db = sqlite3.connect(f"file:{root / 'storage/orchestra.db'}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    tasks = {r["task_key"]: dict(r) for r in db.execute("SELECT * FROM tasks WHERE plan_id=?", (plan_id,))}
    ev = events(root)
    calls = [dict(r) for r in db.execute("SELECT * FROM api_calls")]
    starts = [e for e in ev if e["kind"] == "start"]
    check(f"{name}/consistency", "one api_calls row per simulated HTTP call", len(calls) == len(starts),
          [len(calls), len(starts)])
    http_err = sum(1 for e in ev if e["kind"] == "end" and e["outcome"] in ("http503", "http401", "read_timeout"))
    check(f"{name}/consistency", "api_calls error rows match HTTP failures",
          sum(c["status"] == "error" for c in calls) == http_err)
    price = {"input": 1.32, "output": 3.96, "cache_read": 0.044}
    bad_cost = [c["id"] for c in calls if c["status"] == "ok" and abs(
        c["cost_usd"] - (c["input_tokens"] * price["input"] + c["output_tokens"] * price["output"]
                         + c["cache_read_tokens"] * price["cache_read"]) / 1e6) > 1e-12]
    check(f"{name}/consistency", "every ok call's cost equals tokens x configured price", bad_cost == [], bad_cost)
    returned = {e["name"]: e["summary"] for e in ev if e["kind"] == "end" and e.get("summary")}
    mismatch = {k: (json.loads(t["result"])["summary"], returned.get(k)) for k, t in tasks.items()
                if t["status"] == "COMPLETED" and json.loads(t["result"])["summary"] != returned.get(k)}
    check(f"{name}/consistency", "stored result of each COMPLETED task equals what the worker returned",
          mismatch == {}, mismatch)
    cli = run_cli(root, "plan", plan_id)
    cli_status = {line.split()[0]: line.split()[2] for line in cli.splitlines()
                  if line.split() and line.split()[0] in tasks}
    check(f"{name}/consistency", "`orchestra plan` (new process) shows the same statuses as SQLite",
          cli_status == {k: t["status"] for k, t in tasks.items()}, cli_status)
    usage = run_cli(root, "usage")
    total = db.execute("SELECT COUNT(*), SUM(status='error') FROM api_calls").fetchone()
    row = next((line.split() for line in usage.splitlines() if line.startswith("deepseek")), None)
    check(f"{name}/consistency", "`orchestra usage` call and error counts equal SQLite",
          row is not None and int(row[2]) == total[0] and int(row[3]) == (total[1] or 0), [row, tuple(total)])
    check(f"{name}/consistency", "database integrity check", db.execute("PRAGMA quick_check").fetchone()[0] == "ok")


def main() -> None:
    sys.path.insert(0, str(PROJECT))
    runs = []
    chosen = sys.argv[1:]  # optional scenario names, e.g. cross_process
    for scenario in (s_sequential, s_parallel, s_cross_process, s_propagation, s_cancel, s_crash, s_idempotency,
                     s_retries):
        if chosen and scenario.__name__[2:] not in chosen:
            continue
        print(f"--- {scenario.__name__}", flush=True)
        runs.append((scenario.__name__[2:], *scenario()))
    for name, root, plan_id in runs:
        if name != "idempotency":
            consistency(name, root, plan_id)
    (OUT / "evidence").mkdir(parents=True, exist_ok=True)
    (OUT / f"evidence/{os.environ.get('ACCEPT_EVIDENCE_PREFIX', '')}scenarios{'-' + '-'.join(chosen) if chosen else ''}.json").write_text(json.dumps(
        {"roots": {n: str(r.relative_to(PROJECT)) for n, r, _ in runs}, "results": results}, indent=1, default=str))
    checks = [r for r in results if "result" in r]
    print(f"\n{sum(r['result'] == 'PASS' for r in checks)} PASS, {sum(r['result'] == 'FAIL' for r in checks)} FAIL")


if __name__ == "__main__":
    main()
