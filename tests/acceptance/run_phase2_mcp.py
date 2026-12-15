"""Phase 2 acceptance: drive the real MCP server over stdio, as Claude Desktop would.

The server runs with the simulated DeepSeek transport (phase2_harness.py) in an
isolated root. Writes evidence JSON to acceptance/phase2/evidence/mcp.json.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

import anyio
from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters

PROJECT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("phase2_harness.py")
OUT = PROJECT / "acceptance/phase2"
ROOT = OUT / "roots" / f"mcp-{time.strftime('%H%M%S')}"
EVENTS = ROOT / "events.jsonl"
log: list[dict] = []


def env(mode: str = "desktop") -> dict:
    e = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "DEEPSEEK_"))}
    return e | {"ORCHESTRA_ROOT": str(ROOT), "ORCHESTRA_MODE": mode, "ACCEPT_EVENTS": str(EVENTS)}


def params(mode: str = "desktop") -> StdioServerParameters:
    return StdioServerParameters(command=sys.executable, args=[str(HARNESS), "mcp"], env=env(mode))


async def call(client, tool: str, args: dict) -> tuple[bool, object, float]:
    t0 = time.monotonic()
    r = await client.call_tool(tool, args)
    dt = round(time.monotonic() - t0, 2)
    text = r.content[0].text if r.content else ""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = text
    log.append({"tool": tool, "args": args, "is_error": r.is_error, "seconds": dt,
                "response": data if tool != "orchestra_status" else {"mode": data.get("mode")}})
    return r.is_error, data, dt


def check(name: str, ok: bool, detail: object = "") -> None:
    log.append({"check": name, "result": "PASS" if ok else "FAIL", "detail": detail})
    print(("PASS " if ok else "FAIL ") + name, detail if not ok else "")


async def main() -> None:
    shutil.copytree(PROJECT / "config", ROOT / "config")

    async with Client(params()) as c:
        tools = (await c.list_tools()).tools
        names = sorted(t.name for t in tools)
        check("15 tools listed", names == sorted(["orchestra_status", "create_project", "list_projects", "list_plans",
                                                  "submit_plan", "get_plan", "delegate_task", "cancel_plan",
                                                  "get_task", "import_document", "list_documents",
                                                  "preview_document", "preview_picture", "send_document",
                                                  "get_evidence"]), names)
        check("every tool has a description and input schema",
              all(t.description and t.input_schema for t in tools))
        log.append({"tool_schemas": {t.name: t.input_schema for t in tools}})

        err, st, _ = await call(c, "orchestra_status", {})
        check("orchestra_status reports desktop mode", not err and st["mode"] == "desktop")

        err, prj, _ = await call(c, "create_project", {"name": "Acceptance"})
        pid = prj["id"]
        check("create_project", not err and pid.startswith("PRJ-"))
        err, _, _ = await call(c, "create_project", {"name": "Acceptance"})
        check("duplicate project refused", err)
        err, lp, _ = await call(c, "list_projects", {})
        check("list_projects shows it", not err and lp["projects"][0]["id"] == pid)

        tasks = [{"key": "m1", "title": "m1|sleep=1", "instructions": "first"},
                 {"key": "m2", "title": "m2|ok", "instructions": "second", "depends_on": ["m1"]}]
        err, plan, dt = await call(c, "submit_plan", {"project_id": pid, "goal": "dependency via MCP", "tasks": tasks})
        check("submit_plan returns at once (< 2 s) with tasks PENDING",
              not err and dt < 2 and plan["status_counts"] == {"PENDING": 2}, dt)
        plan_id = plan["plan_id"]
        err, done, dt = await call(c, "get_plan", {"plan_id": plan_id, "wait_s": 45})
        by = {t["task_key"]: t for t in done["tasks"]}
        check("get_plan waits until settled; both COMPLETED",
              done["settled"] and done["status_counts"] == {"COMPLETED": 2}, done["status_counts"])
        check("m2 received m1's result", by["m2"]["result"]["findings"] == ["saw: result of m1"], by["m2"]["result"]["findings"])
        err, _, dt = await call(c, "get_plan", {"plan_id": plan_id, "wait_s": 0})
        check("get_plan wait_s=0 returns at once", dt < 1, dt)

        err, dl, _ = await call(c, "delegate_task", {"project_id": pid, "title": "d1|ok", "instructions": "solo"})
        check("delegate_task returns a settled COMPLETED one-task plan",
              not err and dl["settled"] and dl["tasks"][0]["status"] == "COMPLETED")
        err, gt, _ = await call(c, "get_task", {"task_id": by["m2"]["id"]})
        check("get_task returns the full record", not err and gt["result"]["summary"] == "result of m2")
        err, _, _ = await call(c, "get_task", {"task_id": "TASK-nope"})
        check("get_task unknown id is an error", err)
        err, _, _ = await call(c, "get_plan", {"plan_id": "PLAN-nope", "wait_s": 0})
        check("get_plan unknown id is an error", err)

        err, bad, _ = await call(c, "submit_plan", {"project_id": pid, "goal": "cycle", "tasks": [
            {"key": "a", "title": "a|ok", "instructions": "x", "depends_on": ["b"]},
            {"key": "b", "title": "b|ok", "instructions": "x", "depends_on": ["a"]}]})
        check("cyclic plan refused", err and "cycle" in str(bad), bad)

        long = [{"key": "l1", "title": "l1|sleep=8", "instructions": "long"},
                {"key": "l2", "title": "l2|ok", "instructions": "after", "depends_on": ["l1"]}]
        err, lp1, _ = await call(c, "submit_plan", {"project_id": pid, "goal": "cancel test", "tasks": long})
        await anyio.sleep(2.5)  # let l1 start
        err, cx, _ = await call(c, "cancel_plan", {"plan_id": lp1["plan_id"]})
        check("cancel_plan cancels the waiting task, reports the running one",
              not err and len(cx["cancelled"]) == 1 and len(cx["still_running"]) == 1, cx)
        err, after, _ = await call(c, "get_plan", {"plan_id": lp1["plan_id"], "wait_s": 45})
        st2 = {t["task_key"]: t["status"] for t in after["tasks"]}
        check("after cancel: l1 finished COMPLETED, l2 CANCELLED", st2 == {"l1": "COMPLETED", "l2": "CANCELLED"}, st2)

        err, zp, _ = await call(c, "submit_plan", {"project_id": pid, "goal": "clamp + crash",
                                                   "tasks": [{"key": "z1", "title": "z1|sleep_first=70",
                                                              "instructions": "very long"}]})
        err, z, dt = await call(c, "get_plan", {"plan_id": zp["plan_id"], "wait_s": 999})
        check("get_plan wait is capped at 40 s and returns within 45 s", not z["settled"] and 39 <= dt < 45, dt)
        err, lpl, _ = await call(c, "list_plans", {"project_id": pid})
        check("list_plans shows all 4 plans", not err and len(lpl["plans"]) == 4, len(lpl["plans"]))
    # The client closed: the server process is gone while z1 was RUNNING (as when Claude Desktop quits).

    con = sqlite3.connect(ROOT / "storage/orchestra.db")
    z_row = con.execute("SELECT id, status, lease_owner, attempts FROM tasks WHERE task_key='z1'").fetchone()
    check("after server exit z1 is left RUNNING with the dead server as owner", z_row[1] == "RUNNING", z_row)

    async with Client(params()) as c:  # Claude Desktop reopens
        err, z, dt = await call(c, "get_plan", {"plan_id": zp["plan_id"], "wait_s": 45})
        zt = z["tasks"][0]
        check("restarted server resumed z1 and completed it on attempt 2",
              z["settled"] and zt["status"] == "COMPLETED" and zt["attempts"] == 2, zt)
    audit = [r[0] for r in con.execute("SELECT detail FROM audit_log WHERE target=? ORDER BY id", (z_row[0],))]
    check("audit trail records the lost worker", any("worker lost" in (d or "") for d in audit), audit)

    async with Client(params("api")) as c:
        err, msg, _ = await call(c, "submit_plan", {"project_id": pid, "goal": "g",
                                                     "tasks": [{"key": "a", "title": "a|ok", "instructions": "x"}]})
        check("api mode: submit_plan refused", err and "api mode" in str(msg), msg)
        err, msg, _ = await call(c, "delegate_task", {"project_id": pid, "title": "a|ok", "instructions": "x"})
        check("api mode: delegate_task refused", err and "api mode" in str(msg), msg)

    (OUT / "evidence").mkdir(parents=True, exist_ok=True)
    (OUT / "evidence/mcp.json").write_text(json.dumps({"root": str(ROOT.relative_to(PROJECT)), "log": log},
                                                      indent=1, default=str))
    fails = [x for x in log if x.get("result") == "FAIL"]
    print(f"\n{sum(1 for x in log if x.get('result') == 'PASS')} PASS, {len(fails)} FAIL")


if __name__ == "__main__":
    anyio.run(main)
