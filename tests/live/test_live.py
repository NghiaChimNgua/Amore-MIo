"""Real provider calls. They cost a little money and need keys in the Keychain.

Run on purpose only:  uv run pytest -m live
"""

import shutil

import pytest

from orchestra import config, planner, secrets
from orchestra.database import Store
from orchestra.integrations import claude_api, deepseek_api
from orchestra.orchestrator import Orchestrator

pytestmark = pytest.mark.live
PROJECT_ROOT = config.PROJECT_ROOT


@pytest.fixture
def live(tmp_path, monkeypatch):
    shutil.copytree(PROJECT_ROOT / "config", tmp_path / "config")
    monkeypatch.setenv("ORCHESTRA_ROOT", str(tmp_path))
    return tmp_path


def need(provider):
    if not secrets.get(provider):
        pytest.skip(f"no {provider} key (orchestra secrets set {provider})")


def test_deepseek_online_and_worker(live):
    need("deepseek")
    cfg = config.load()
    store = Store(cfg.db_path)
    assert "available" in deepseek_api.check_online(cfg)
    project = store.create_project("live")
    plan = planner.submit(cfg, store, project["id"], "Arithmetic", [
        {"key": "a", "title": "Multiply", "instructions": "Compute 17 * 23. Report only the number as the summary."},
        {"key": "b", "title": "Square", "instructions": "Take the number from the earlier task's result and "
                                                         "compute its square.", "depends_on": ["a"]},
    ])
    Orchestrator().run_until_idle(plan["plan_id"])
    tasks = {t["task_key"]: t for t in store.get_plan(plan["plan_id"])["tasks"]}
    assert tasks["a"]["status"] == "COMPLETED", tasks["a"]["error"]
    assert tasks["b"]["status"] == "COMPLETED", tasks["b"]["error"]
    assert "391" in str(tasks["a"]["result"]) and "152881" in str(tasks["b"]["result"]).replace(",", "")
    calls = store.recent("api_calls")
    assert len(calls) == 2 and all(c["status"] == "ok" and c["cost_usd"] > 0 for c in calls)


def test_claude_api_mode(live, monkeypatch):
    need("anthropic")
    monkeypatch.setenv("ORCHESTRA_MODE", "api")
    cfg = config.load()
    store = Store(cfg.db_path)
    r = claude_api.complete(cfg, store, "Reply with the single word: ready", project_id=store.create_project("live")["id"])
    assert "ready" in r.text.lower() and r.cost_usd > 0
