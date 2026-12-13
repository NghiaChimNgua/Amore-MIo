import json

import pytest

from orchestra import conductor, config
from orchestra.agents import deepseek_worker
from orchestra.database import Store
from orchestra.integrations.base import LLMResult, ModeError

VALID = {
    "status": "completed", "summary": "workers found X", "findings": ["X"], "methodology": [],
    "evidence": [{"supports": [1], "claim": "c", "source": "model knowledge", "location": "", "quote": ""}],
    "assumptions": [], "limitations": [], "risk_signals": [], "confidence": 0.7, "recommended_next_steps": [],
}


def test_needs_api_mode(cfg, store, project):
    with pytest.raises(ModeError):
        conductor.run(cfg, store, project["id"], "goal")


def test_plan_run_synthesise(root, monkeypatch):
    monkeypatch.setenv("ORCHESTRA_MODE", "api")
    cfg = config.load()
    store = Store(cfg.db_path)
    project = store.create_project("P")
    claude_calls = []

    def claude(cfg, store, prompt, *, system=None, json_schema=None, purpose="", project_id=None, task_id=None):
        claude_calls.append((purpose, json_schema is not None, prompt))
        if purpose == "plan":
            text = json.dumps({"tasks": [
                {"key": "a", "title": "A", "instructions": "do a", "context": "", "depends_on": []},
                {"key": "b", "title": "B", "instructions": "do b", "context": "", "depends_on": ["a"]}]})
        else:
            text = "# Report\nX (unverified)"
        return LLMResult(text=text, model="claude-opus-5-5", stop_reason="end_turn")

    monkeypatch.setattr(conductor.claude_api, "complete", claude)
    monkeypatch.setattr(deepseek_worker.deepseek_api, "complete", lambda cfg, store, **kw: LLMResult(
        text=json.dumps(VALID), model="deepseek-v4-pro", stop_reason="stop"))

    out = conductor.run(cfg, store, project["id"], "Assess X")
    assert out["status_counts"] == {"COMPLETED": 2}
    assert [(p, schema) for p, schema, _ in claude_calls] == [("plan", True), ("synthesis", False)]
    assert "workers found X" in claude_calls[1][2] and '"unverified"' in claude_calls[1][2]
    assert open(out["report_path"]).read().startswith("# Report")
    assert store.get_plan(out["plan_id"])["synthesis"].startswith("# Report")
