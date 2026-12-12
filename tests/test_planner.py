import pytest

from orchestra import planner


def T(key, deps=(), **kw):
    return {"key": key, "title": key.upper(), "instructions": f"do {key}", "depends_on": list(deps), **kw}


@pytest.mark.parametrize("tasks,error", [
    ([], "non-empty"),
    ([T(str(i)) for i in range(13)], "at most 12"),
    ([T("a"), T("a")], "unique"),
    ([T("a", ["zz"])], "unknown keys"),
    ([T("a", ["a"])], "itself"),
    ([T("a", ["b"]), T("b", ["c"]), T("c", ["a"])], "cycle"),
    ([{"key": "a", "title": "", "instructions": "x"}], "title must be"),
    ([{"key": "a", "title": "t", "instructions": "x", "depends_on": "b"}], "list of task keys"),
    (["not a dict"], "must be an object"),
])
def test_invalid_plans_rejected(tasks, error):
    with pytest.raises(ValueError, match=error):
        planner.validate(tasks, 12)


def test_submit_stores_tasks_and_dependencies(cfg, store, project):
    plan = planner.submit(cfg, store, project["id"], "goal", [T("a"), T("b"), T("c", ["a", "b"])])
    assert plan["settled"] is False and plan["status_counts"] == {"PENDING": 3}
    by_key = {t["task_key"]: t for t in plan["tasks"]}
    assert by_key["c"]["depends_on"] == ["a", "b"] and by_key["a"]["depends_on"] == []
    assert store.list_plans(project["id"])[0]["tasks"] == 3


def test_idempotent_submit(cfg, store, project):
    a = planner.submit(cfg, store, project["id"], "goal", [T("a")], idempotency_key="k")
    b = planner.submit(cfg, store, project["id"], "goal", [T("a")], idempotency_key="k")
    assert a["plan_id"] == b["plan_id"]
    with pytest.raises(ValueError, match="already used"):
        planner.submit(cfg, store, project["id"], "goal", [T("a", context="other doc")], idempotency_key="k")
    other = store.create_project("Other")
    with pytest.raises(ValueError, match="already used"):
        planner.submit(cfg, store, other["id"], "goal", [T("a")], idempotency_key="k")


def test_cancel_only_unstarted(cfg, store, project):
    plan = planner.submit(cfg, store, project["id"], "goal", [T("a"), T("b")])
    running = store.claim_next("h:1", 60, 10, "w")
    out = planner.cancel(store, plan["plan_id"])
    assert out["still_running"] == [running] and len(out["cancelled"]) == 1


def test_wait_returns_when_settled(cfg, store, project):
    plan = planner.submit(cfg, store, project["id"], "goal", [T("a")])
    planner.cancel(store, plan["plan_id"])
    assert planner.wait(store, plan["plan_id"], wait_s=30)["settled"] is True  # returns at once, not after 30 s
