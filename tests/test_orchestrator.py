import json
import re
import threading

import pytest

from orchestra import planner
from orchestra.agents import deepseek_worker
from orchestra.integrations.base import LLMResult
from orchestra.orchestrator import Orchestrator

VALID = {
    "status": "completed", "summary": "", "findings": ["f"], "methodology": [],
    "evidence": [{"supports": [1], "claim": "c", "source": "model knowledge", "location": "", "quote": ""}],
    "assumptions": [], "limitations": [], "risk_signals": [], "confidence": 0.7, "recommended_next_steps": [],
}


@pytest.fixture
def workers(monkeypatch):
    """Fake DeepSeek: the summary names the task; status per title can be overridden."""
    seen, lock, overrides = [], threading.Lock(), {}

    def complete(cfg, store, **kw):
        title = re.search(r"Title: (.*)", kw["prompt"]).group(1)
        with lock:
            seen.append((title, kw["prompt"]))
        out = {**VALID, "summary": f"result of {title}", **overrides.get(title, {})}
        return LLMResult(text=json.dumps(out), model="deepseek-v4-pro", stop_reason="stop")

    monkeypatch.setattr(deepseek_worker.deepseek_api, "complete", complete)
    return seen, overrides


def T(key, deps=()):
    return {"key": key, "title": key, "instructions": f"do {key}", "depends_on": list(deps)}


def test_runs_plan_in_dependency_order(cfg, store, project, workers):
    seen, _ = workers
    plan = planner.submit(cfg, store, project["id"], "goal", [T("a"), T("b"), T("c", ["a", "b"])])
    Orchestrator().run_until_idle(plan["plan_id"])
    view = planner.view(store.get_plan(plan["plan_id"]))
    assert view["settled"] and view["status_counts"] == {"COMPLETED": 3}
    order = [title for title, _ in seen]
    assert order.index("c") == 2
    prompt_c = dict(seen)["c"]
    assert "result of a" in prompt_c and "result of b" in prompt_c


def test_failed_dependency_blocks_dependents(cfg, store, project, workers):
    _, overrides = workers
    overrides["a"] = {"status": "failed", "summary": "no data"}
    plan = planner.submit(cfg, store, project["id"], "goal", [T("a"), T("b", ["a"]), T("c", ["b"]), T("d")])
    Orchestrator().run_until_idle(plan["plan_id"])
    status = {t["task_key"]: t["status"] for t in store.get_plan(plan["plan_id"])["tasks"]}
    assert status == {"a": "FAILED", "b": "BLOCKED", "c": "BLOCKED", "d": "COMPLETED"}


def test_worker_limit_holds_across_processes(cfg, store, project):
    planner.submit(cfg, store, project["id"], "goal", [T(k) for k in "abcde"])
    claimed = [store.claim_next(owner, 60, 3, "w") for owner in ("h:1", "h:2", "h:1", "h:2")]
    assert claimed[3] is None and len(set(claimed[:3])) == 3


def test_recovers_tasks_of_dead_process(cfg, store, project, workers):
    plan = planner.submit(cfg, store, project["id"], "goal", [T("a")])
    orch = Orchestrator()
    task_id = store.claim_next(f"{orch.host}:999999", 3600, 3, "w")  # a pid that does not exist
    store.transition(task_id, "RUNNING")
    orch.run_until_idle(plan["plan_id"])
    t = store.get_task(task_id)
    assert t["status"] == "COMPLETED" and t["attempts"] == 2
    assert any(a["action"] == "task.status" and "worker lost" in (a["detail"] or "")
               for a in store.recent("audit_log", 50))


def test_leaves_live_foreign_tasks_alone(cfg, store, project):
    planner.submit(cfg, store, project["id"], "goal", [T("a")])
    orch = Orchestrator()
    task_id = store.claim_next("other-host:1", 3600, 3, "w")  # another machine, lease still valid
    orch._recover(cfg, store)
    assert store.get_task(task_id)["status"] == "ASSIGNED"


def test_expired_lease_is_recovered(cfg, store, project):
    planner.submit(cfg, store, project["id"], "goal", [T("a")])
    task_id = store.claim_next("other-host:1", -1, 3, "w")  # lease already over
    Orchestrator()._recover(cfg, store)
    t = store.get_task(task_id)
    assert t["status"] == "PENDING" and "lease expired" in t["error"]


def test_background_loop_picks_up_new_plans(cfg, store, project, workers):
    orch = Orchestrator()
    orch.start_background(poll_s=0.05)
    try:
        plan = planner.submit(cfg, store, project["id"], "goal", [T("a"), T("b", ["a"])])
        orch.wake()
        assert planner.wait(store, plan["plan_id"], wait_s=10, poll_s=0.05)["status_counts"] == {"COMPLETED": 2}
    finally:
        orch.stop()
