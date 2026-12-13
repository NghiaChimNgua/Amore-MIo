import pytest

from orchestra.database import MIGRATIONS, InvalidTransition, NotFound, Store


def test_migrations_apply_once(cfg, store):
    assert store.schema_version() == len(MIGRATIONS)
    assert Store(cfg.db_path).schema_version() == len(MIGRATIONS)  # reopening does not re-run
    assert store.quick_check() == "ok"


def test_project_rules(store, project):
    assert project["id"].startswith("PRJ-")
    with pytest.raises(ValueError, match="already exists"):
        store.create_project("Demo")
    with pytest.raises(ValueError):
        store.create_project("  ")
    with pytest.raises(NotFound):
        store.get_project("PRJ-nope")


def test_task_happy_path(store, project):
    t = store.create_task(project["id"], "t", "do it", mode="desktop")
    assert t["status"] == "PENDING" and t["attempts"] == 0
    store.transition(t["id"], "ASSIGNED", assigned_to="deepseek:x")
    store.transition(t["id"], "RUNNING")
    store.transition(t["id"], "REVIEW", result={"summary": "ok"})
    done = store.transition(t["id"], "COMPLETED", result={"summary": "ok"})
    assert done["status"] == "COMPLETED"
    assert done["attempts"] == 1 and done["assigned_to"] == "deepseek:x"
    assert done["result"] == {"summary": "ok"}


def test_completed_needs_result_and_is_final(store, project):
    t = store.create_task(project["id"], "t", "x", mode="desktop")
    with pytest.raises(InvalidTransition):
        store.transition(t["id"], "COMPLETED", result={"a": 1})  # PENDING -> COMPLETED skips execution
    store.transition(t["id"], "ASSIGNED")
    store.transition(t["id"], "RUNNING")
    with pytest.raises(InvalidTransition, match="not allowed"):
        store.transition(t["id"], "COMPLETED", result={"a": 1})  # RUNNING -> COMPLETED skips the quality gate
    with pytest.raises(InvalidTransition, match="without a result"):
        store.transition(t["id"], "REVIEW")
    store.transition(t["id"], "REVIEW", result={})
    with pytest.raises(InvalidTransition, match="without a result"):
        store.transition(t["id"], "COMPLETED")
    store.transition(t["id"], "COMPLETED", result={})
    with pytest.raises(InvalidTransition):
        store.transition(t["id"], "RUNNING")


def test_retry_counts_attempts(store, project):
    t = store.create_task(project["id"], "t", "x", mode="api")
    for status in ("ASSIGNED", "RUNNING", "FAILED", "PENDING", "ASSIGNED", "RUNNING"):
        store.transition(t["id"], status, error="boom" if status == "FAILED" else None)
    assert store.get_task(t["id"])["attempts"] == 2
    assert store.get_task(t["id"])["error"] is None  # cleared on retry; kept in the audit log


def test_unknown_project_and_idempotency(store, project):
    with pytest.raises(NotFound):
        store.create_task("PRJ-missing", "t", "x", mode="desktop")
    t = store.create_task(project["id"], "t", "x", mode="desktop", idempotency_key="k1")
    assert store.find_task_by_key("k1")["id"] == t["id"]
    with pytest.raises(Exception):
        store.create_task(project["id"], "t2", "x", mode="desktop", idempotency_key="k1")


def test_config_versions_dedupe(store):
    a = store.record_config({"settings.yaml": "mode: desktop"})
    b = store.record_config({"settings.yaml": "mode: desktop"})
    c = store.record_config({"settings.yaml": "mode: api"})
    assert a == b != c
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM config_versions").fetchone()[0] == 2


def test_usage_summary_and_persistence(cfg, store, project):
    for cost in (0.01, 0.02):
        store.log_call(provider="deepseek", model="m", mode="desktop", purpose="worker", project_id=project["id"],
                       sent_bytes=10, sent_sha256="x", input_tokens=100, output_tokens=50, cost_usd=cost, status="ok")
    store.log_call(provider="deepseek", model="m", mode="desktop", purpose="worker",
                   sent_bytes=10, sent_sha256="x", status="error", error="boom")
    reopened = Store(cfg.db_path)  # simulates a runtime restart
    [row] = reopened.usage_summary()
    assert row["calls"] == 3 and row["errors"] == 1 and row["input_tokens"] == 200
    assert row["cost_usd"] == pytest.approx(0.03)
    assert reopened.usage_summary(project["id"])[0]["calls"] == 2
    assert reopened.get_project(project["id"])["name"] == "Demo"


def test_upgrade_from_v1_keeps_data(tmp_path, monkeypatch):
    import sqlite3

    from orchestra import database
    path = tmp_path / "old.db"
    monkeypatch.setattr(database, "MIGRATIONS", database.MIGRATIONS[:1])
    old = Store(path)
    pid = old.create_project("Legacy")["id"]
    old.create_task(pid, "t", "x", mode="desktop")
    monkeypatch.undo()
    new = Store(path)
    assert new.schema_version() == len(MIGRATIONS)
    [task] = new.list_tasks(pid)
    assert task["title"] == "t" and task["plan_id"] is None
    assert sqlite3.connect(path).execute("SELECT COUNT(*) FROM task_deps").fetchone()[0] == 0


def test_upgrade_from_v2_keeps_call_ledger(tmp_path, monkeypatch):
    from orchestra import database
    path = tmp_path / "v2.db"
    monkeypatch.setattr(database, "MIGRATIONS", database.MIGRATIONS[:2])
    old = Store(path)
    old.log_call(provider="deepseek", model="m", mode="desktop", purpose="worker", sent_bytes=5,
                 sent_sha256="x", input_tokens=7, cost_usd=0.5, status="ok")
    monkeypatch.undo()
    new = Store(path)
    assert new.schema_version() == len(MIGRATIONS)
    [row] = new.recent("api_calls")
    assert (row["input_tokens"], row["cost_usd"], row["status"]) == (7, 0.5, "ok")
    new.log_call(provider="deepseek", model="m", mode="desktop", purpose="worker", sent_bytes=1,
                 sent_sha256="y", status="started")  # refused by the v2 CHECK constraint
    assert new.usage_summary()[0]["unfinished"] == 1


def test_parallel_first_start(tmp_path):
    """Several processes creating the same new database at once (this failed ~1 in 20 before)."""
    import sqlite3
    import threading
    errors = []
    for i in range(60):
        path = tmp_path / f"race{i}.db"

        def open_store():
            try:
                Store(path)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=open_store) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sqlite3.connect(path).execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert Store(path).schema_version() == len(MIGRATIONS)
    assert errors == []
