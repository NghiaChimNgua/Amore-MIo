import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from orchestra import budget, config, health, planner, secrets
from orchestra.agents import deepseek_worker
from orchestra.database import Store

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def root(tmp_path, monkeypatch):
    """An isolated project root: copied config, empty data dir, no real keys or Keychain."""
    shutil.copytree(PROJECT_ROOT / "config", tmp_path / "config")
    monkeypatch.setenv("ORCHESTRA_ROOT", str(tmp_path))
    for var in ("ORCHESTRA_MODE", *secrets.ENV_VARS.values()):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(secrets, "_keychain", lambda provider: None)
    monkeypatch.setattr(health, "CLAUDE_DESKTOP_CONFIG", tmp_path / "claude_desktop_config.json")
    # a Wednesday in DeepSeek's peak hours, so that costs do not depend on when the tests run
    monkeypatch.setattr(budget, "now", lambda: datetime(2026, 12, 16, 2, tzinfo=timezone.utc))
    return tmp_path


@pytest.fixture
def cfg(root):
    return config.load()


@pytest.fixture
def store(cfg):
    return Store(cfg.db_path)


@pytest.fixture
def project(store):
    return store.create_project("Demo", "test project")


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def run_one(cfg, store, project):
    """Queue a one-task plan, claim it like the orchestrator does, and run it in this thread."""
    def run(title="t", instructions="x", context=""):
        plan = planner.submit(cfg, store, project["id"], "goal",
                              [{"key": "a", "title": title, "instructions": instructions, "context": context}])
        task_id = store.claim_next("test-host:1", 60, 10, "deepseek:test")
        assert task_id == plan["tasks"][0]["id"]
        return deepseek_worker.run_task(cfg, store, task_id)
    return run
