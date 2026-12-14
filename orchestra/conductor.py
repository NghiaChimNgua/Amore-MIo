"""Claude as conductor through the Anthropic API (`api` mode): plan, run, synthesise.

In desktop mode Claude Desktop does these steps itself through the MCP tools.
"""

from __future__ import annotations

import json
from typing import Callable

from orchestra import planner
from orchestra.config import Config
from orchestra.database import Store
from orchestra.integrations import claude_api
from orchestra.integrations.base import ModeError, ProviderError
from orchestra.orchestrator import Orchestrator

PLAN_SCHEMA = {
    "type": "object",
    "properties": {"tasks": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "key": {"type": "string"}, "title": {"type": "string"}, "instructions": {"type": "string"},
            "context": {"type": "string"}, "depends_on": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["key", "title", "instructions", "context", "depends_on"],
        "additionalProperties": False,
    }}},
    "required": ["tasks"],
    "additionalProperties": False,
}

PLANNER_SYSTEM = """You are the conductor of AI Orchestra. Split the user's goal into tasks for DeepSeek workers.
- Use as few tasks as the goal needs, at most {max_tasks}. Do not split work that one worker can do well.
- Make tasks independent where possible so they run in parallel. Use depends_on only when a task needs
  another task's result; the dependent task then receives that result.
- Each task's instructions must be self-contained: the worker sees only its instructions, its context and
  the results of the tasks it depends on. Workers have no web or file access.
- Ask workers for evidence, assumptions and limitations, not just answers.
- Keys are short unique labels. Leave context empty unless you have source material to pass."""

SYNTH_SYSTEM = """You are the conductor of AI Orchestra. Write the final report for the user's goal from the
workers' results.
- Use only what the results support. Resolve or state contradictions between tasks.
- Worker confidence is self-reported, and evidence marked "model knowledge" is unverified: label such claims
  as unverified.
- finding_states gives the runtime's check of each finding, in order. "sourced": its quote is in the source the task
  was given, which does not prove that the finding follows from it. "unverified": model knowledge, read from a
  picture, or only what an earlier task concluded. "unsupported": no evidence, or a quote that is not in its source; never present it as
  established.
- Say which tasks failed, were blocked or were held for the owner (ESCALATED), and what that leaves open.
- End with limitations and recommended next steps. Write in Markdown."""


def run(cfg: Config, store: Store, project_id: str, goal: str,
        progress: Callable[[str], None] = lambda msg: None) -> dict:
    if cfg.mode != "api":
        raise ModeError("`orchestra run` needs api mode: in desktop mode Claude Desktop is the conductor.")
    store.get_project(project_id)
    max_tasks = int(cfg.settings.get("max_tasks_per_plan", 12))

    progress("planning with Claude...")
    r = claude_api.complete(cfg, store, f"Goal:\n{goal}", system=PLANNER_SYSTEM.format(max_tasks=max_tasks),
                            json_schema=PLAN_SCHEMA, purpose="plan", project_id=project_id)
    try:
        tasks = json.loads(r.text)["tasks"]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        raise ProviderError(f"Claude returned an unusable plan: {e}") from e
    plan = planner.submit(cfg, store, project_id, goal, tasks, actor="conductor:api")
    progress(f"{plan['plan_id']}: {len(plan['tasks'])} tasks queued; running workers...")

    Orchestrator().run_until_idle(plan["plan_id"])
    view = planner.view(store.get_plan(plan["plan_id"]))
    progress(f"workers done: {view['status_counts']}; synthesising with Claude...")

    results = json.dumps([{k: t.get(k) for k in ("task_key", "title", "status", "error", "result", "finding_states")}
                          for t in view["tasks"]], ensure_ascii=False, indent=1)
    report = claude_api.complete(cfg, store, f"Goal:\n{goal}\n\nWorker results (JSON):\n{results}",
                                 system=SYNTH_SYSTEM, purpose="synthesis", project_id=project_id).text
    store.set_synthesis(plan["plan_id"], report)
    out = cfg.data_dir / "outputs" / f"{plan['plan_id']}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report)
    return view | {"report_path": str(out)}
