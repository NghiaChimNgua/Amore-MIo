"""Plans: a goal split into tasks with dependencies.

The conductor (Claude Desktop, or Claude through the API) writes the plan; the
runtime validates it, stores it, and reports on it. Execution is the
orchestrator's job.
"""

from __future__ import annotations

import graphlib
import hashlib
import json
import time

from orchestra.config import Config
from orchestra.database import ACTIVE, InvalidTransition, Store


def validate(tasks: object, max_tasks: int) -> list[dict]:
    """Return the tasks normalised, or raise ValueError naming every problem."""
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("a plan needs a non-empty list of tasks")
    if len(tasks) > max_tasks:
        raise ValueError(f"a plan may hold at most {max_tasks} tasks, got {len(tasks)}")
    problems, clean = [], []
    for i, t in enumerate(tasks):
        if not isinstance(t, dict):
            problems.append(f"task {i}: must be an object")
            continue
        row = {"key": t.get("key"), "title": t.get("title"), "instructions": t.get("instructions"),
               "context": t.get("context") or "", "depends_on": t.get("depends_on") or []}
        for field in ("key", "title", "instructions"):
            if not isinstance(row[field], str) or not row[field].strip():
                problems.append(f"task {i}: {field} must be a non-empty string")
        if not isinstance(row["context"], str):
            problems.append(f"task {i}: context must be a string")
        if not isinstance(row["depends_on"], list) or not all(isinstance(d, str) for d in row["depends_on"]):
            problems.append(f"task {i}: depends_on must be a list of task keys")
        clean.append(row)
    if problems:
        raise ValueError("; ".join(problems))

    keys = [t["key"] for t in clean]
    if len(set(keys)) != len(keys):
        raise ValueError("task keys must be unique within a plan")
    for t in clean:
        t["depends_on"] = sorted(set(t["depends_on"]))
        unknown = [d for d in t["depends_on"] if d not in keys]
        if unknown:
            raise ValueError(f"task {t['key']!r} depends on unknown keys {unknown}")
        if t["key"] in t["depends_on"]:
            raise ValueError(f"task {t['key']!r} depends on itself")
    try:
        graphlib.TopologicalSorter({t["key"]: t["depends_on"] for t in clean}).prepare()
    except graphlib.CycleError as e:
        raise ValueError(f"dependency cycle: {' -> '.join(e.args[1])}") from None
    return clean


def submit(cfg: Config, store: Store, project_id: str, goal: str, tasks: object, *,
           idempotency_key: str | None = None, actor: str = "conductor") -> dict:
    """Validate and store a plan. Its tasks start as PENDING; the orchestrator runs them.
    Reusing an idempotency_key returns the earlier plan if the request is identical."""
    if not isinstance(goal, str) or not goal.strip():
        raise ValueError("goal must be a non-empty string")
    clean = validate(tasks, int(cfg.settings.get("max_tasks_per_plan", 12)))
    sha = hashlib.sha256(json.dumps([project_id, goal, clean], sort_keys=True).encode()).hexdigest()
    if idempotency_key and (earlier := store.find_plan_by_key(idempotency_key)):
        if earlier["request_sha256"] != sha:
            raise ValueError(f"idempotency_key {idempotency_key!r} is already used by {earlier['id']}, "
                             "a different plan; use a new key")
        return view(earlier)
    plan_id = store.create_plan(project_id, goal, clean, mode=cfg.mode, request_sha256=sha,
                                idempotency_key=idempotency_key, actor=actor)
    return view(store.get_plan(plan_id))


def view(plan: dict, results: bool = True) -> dict:
    """What the conductor needs: status counts, and per task its state and (optionally) its result."""
    counts: dict[str, int] = {}
    tasks = []
    for t in plan["tasks"]:
        counts[t["status"]] = counts.get(t["status"], 0) + 1
        item = {k: t[k] for k in ("task_key", "id", "title", "status", "attempts", "error", "depends_on")}
        if results and t["result"] is not None:
            item["result"] = t["result"]
            if t["finding_states"]:
                item["finding_states"] = t["finding_states"]
        tasks.append(item)
    return {"plan_id": plan["id"], "project_id": plan["project_id"], "goal": plan["goal"],
            "settled": not any(t["status"] in ACTIVE for t in plan["tasks"]),
            "status_counts": counts, "tasks": tasks}


def wait(store: Store, plan_id: str, wait_s: float, poll_s: float = 0.5) -> dict:
    """Return the plan once settled, or its current state after wait_s seconds."""
    deadline = time.monotonic() + max(0.0, wait_s)
    while True:
        plan = store.get_plan(plan_id)
        if not any(t["status"] in ACTIVE for t in plan["tasks"]) or time.monotonic() >= deadline:
            return view(plan)
        time.sleep(poll_s)


def cancel(store: Store, plan_id: str, actor: str = "conductor") -> dict:
    """Cancel tasks that have not started. Running tasks finish; their results are kept."""
    cancelled, running = [], []
    for t in store.get_plan(plan_id)["tasks"]:
        if t["status"] in ("PENDING", "BLOCKED"):
            try:
                store.transition(t["id"], "CANCELLED", error="cancelled by the conductor", actor=actor)
                cancelled.append(t["id"])
            except InvalidTransition:  # a worker claimed it a moment ago
                running.append(t["id"])
        elif t["status"] in ("ASSIGNED", "RUNNING", "REVIEW"):
            running.append(t["id"])
    return {"plan_id": plan_id, "cancelled": cancelled, "still_running": running}
