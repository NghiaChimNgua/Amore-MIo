"""Drive the real MCP server the way Claude Desktop does: a subprocess over stdio."""

import json
import os
import sys
from pathlib import Path

import pytest
from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters

ORCHESTRA = str(Path(sys.prefix) / "bin" / "orchestra")


def data(result):
    """Tools reply with JSON text, the form Claude Desktop reads."""
    assert result.content, "tool returned no text content"
    return json.loads(result.content[0].text)


@pytest.mark.anyio
async def test_stdio_round_trip(root):
    # The subprocess would read the real Keychain, so give it a dummy key and an unreachable
    # DeepSeek address: the test stays offline and free.
    models = root / "config/models.yaml"
    models.write_text(models.read_text().replace("https://api.deepseek.com", "https://127.0.0.1:9"))
    settings = root / "config/settings.yaml"  # one attempt, so the failure is final at once
    settings.write_text(settings.read_text().replace("task_max_attempts: 3", "task_max_attempts: 1"))
    env = {"ORCHESTRA_ROOT": str(root), "PATH": os.environ["PATH"], "HOME": os.environ["HOME"],
           "DEEPSEEK_API_KEY": "sk-test-not-real"}
    params = StdioServerParameters(command=ORCHESTRA, args=["mcp"], env=env)
    async with Client(params) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert {"delegate_task", "create_project", "orchestra_status"} <= tools

        created = await client.call_tool("create_project", {"name": "Supply chain study"})
        assert not created.is_error
        pid = data(created)["id"]

        dup = await client.call_tool("create_project", {"name": "Supply chain study"})
        assert dup.is_error

        status = await client.call_tool("orchestra_status", {})
        assert data(status)["mode"] == "desktop"

        # DeepSeek is unreachable here: the background pool runs the task and it must end FAILED.
        res = await client.call_tool("delegate_task", {"project_id": pid, "title": "t", "instructions": "x"})
        assert not res.is_error
        plan = data(res)
        assert plan["settled"] and plan["tasks"][0]["status"] == "FAILED"
        assert "Cannot reach DeepSeek" in plan["tasks"][0]["error"]

        bad = await client.call_tool("submit_plan", {"project_id": pid, "goal": "g", "tasks": [
            {"key": "a", "title": "A", "instructions": "x", "depends_on": ["a"]}]})
        assert bad.is_error and "itself" in bad.content[0].text

        plans = data(await client.call_tool("list_plans", {"project_id": pid}))["plans"]
        assert plans[0]["id"] == plan["plan_id"]


@pytest.mark.anyio
async def test_delegation_refused_in_api_mode(root, monkeypatch):
    from orchestra import config
    from orchestra.integrations import claude_desktop_mcp

    config.set_mode("api", root)
    async with Client(claude_desktop_mcp.server) as client:
        pid = data(await client.call_tool("create_project", {"name": "P"}))["id"]
        res = await client.call_tool("submit_plan", {"project_id": pid, "goal": "g", "tasks": [
            {"key": "a", "title": "A", "instructions": "x"}]})
        assert res.is_error and "api mode" in res.content[0].text
