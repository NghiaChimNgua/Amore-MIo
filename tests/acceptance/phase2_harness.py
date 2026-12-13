"""Phase 2 acceptance harness. Test tooling only: not imported by the runtime.

Runs the real runtime (planner, orchestrator, worker, DeepSeek adapter, call
ledger, SQLite, CLI, MCP server) against a simulated DeepSeek endpoint. Only
the HTTP transport is replaced (httpx.MockTransport), so request building,
response parsing, retries, cost and logging are the production code paths.

Isolation: every run uses its own ORCHESTRA_ROOT (a copy of config/ and its own
storage/), a dummy DEEPSEEK_API_KEY (so the Keychain is never read), and no
network access to any provider.

Task behaviour is chosen by the task title, "<name>|<behaviour>":
  ok              answer at once          sleep=S        answer after S seconds
  sleep_first=S   sleep S s on attempt 1 only
  fail503=N       HTTP 503 for the first N attempts, then answer
  timeout=N       raise a read timeout for the first N attempts, then answer
  badjson         always malformed JSON   http401        always HTTP 401
  worker_failed   worker reports "failed" length         finish_reason "length"
Every simulated HTTP call is appended to $ACCEPT_EVENTS as one JSON line.

Usage:
  python phase2_harness.py work [N]  # run queued tasks until idle; N = this process's own pool size
  python phase2_harness.py mcp    # MCP server on stdio with the simulated provider
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import httpx

from orchestra import budget
from orchestra.integrations import deepseek_api

def _events() -> str:
    return os.environ.get("ACCEPT_EVENTS", "events.jsonl")


def _log(event: dict) -> None:
    with open(_events(), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(event) + "\n")


def _attempts_before(name: str) -> int:
    try:
        with open(_events()) as f:
            events = [json.loads(line) for line in f]
        return sum(1 for e in events if e["name"] == name and e["kind"] == "start")
    except FileNotFoundError:
        return 0


def _answer(name: str, prompt: str, status: str = "completed", finish: str = "stop") -> dict:
    seen = sorted(set(re.findall(r'"summary": "result of ([\w-]+)"', prompt)))  # summaries of dependency results
    findings = [f"saw: result of {s}" for s in seen] or ["simulated finding"]
    content = {
        "status": status, "summary": f"result of {name}", "findings": findings,
        "evidence": [{"supports": [n for n, _ in enumerate(findings, 1)], "claim": "simulated", "source": "model knowledge",
                      "location": "", "quote": ""}], "methodology": ["simulated"], "assumptions": [], "limitations": ["simulated worker"],
        "risk_signals": [], "confidence": 0.5, "recommended_next_steps": [],
    }
    return {"id": f"sim-{name}-{time.time_ns()}", "model": "deepseek-v4-pro",
            "choices": [{"finish_reason": finish, "message": {"content": json.dumps(content)}}],
            "usage": {"prompt_tokens": len(prompt) // 4, "completion_tokens": 100,
                      "prompt_cache_hit_tokens": 0, "completion_tokens_details": {"reasoning_tokens": 40}}}


def handler(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    prompt = body["messages"][1]["content"]
    title = re.search(r"Title: (.*)", prompt).group(1)
    name, _, behaviour = title.partition("|")
    kind, _, arg = behaviour.partition("=")
    attempt = _attempts_before(name) + 1
    start = time.time()
    _log({"kind": "start", "name": name, "attempt": attempt, "pid": os.getpid(), "t": start,
          "dependency_results_in_prompt": sorted(set(re.findall(r"result of earlier task ([\w-]+)", prompt)))})

    def done(outcome: str, response: httpx.Response | None = None, summary: str | None = None):
        _log({"kind": "end", "name": name, "attempt": attempt, "pid": os.getpid(), "t": time.time(),
              "outcome": outcome, "summary": summary})
        return response

    if kind == "sleep" or (kind == "sleep_first" and attempt == 1):
        time.sleep(float(arg))
    if kind == "fail503" and attempt <= int(arg):
        return done("http503", httpx.Response(503, text="simulated overload"))
    if kind == "timeout" and attempt <= int(arg):
        done("read_timeout")
        raise httpx.ReadTimeout("simulated read timeout", request=request)
    if kind == "http401":
        return done("http401", httpx.Response(401, json={"error": {"message": "simulated bad key"}}))
    if kind == "badjson":
        data = _answer(name, prompt)
        data["choices"][0]["message"]["content"] = "{not json"
        return done("badjson", httpx.Response(200, json=data))
    status = "failed" if kind == "worker_failed" else "completed"
    finish = "length" if kind == "length" else "stop"
    data = _answer(name, prompt, status, finish)
    return done(f"ok:{status}:{finish}", httpx.Response(200, json=data), f"result of {name}")


def install() -> None:
    budget.now = lambda: datetime(2026, 12, 16, 2, tzinfo=timezone.utc)  # DeepSeek's peak hours: costs at the full price
    os.environ["DEEPSEEK_API_KEY"] = "acceptance-dummy-not-a-key"
    deepseek_api._http = lambda cfg: httpx.Client(base_url=cfg.provider("deepseek")["base_url"],
                                                  transport=httpx.MockTransport(handler))


if __name__ == "__main__":
    install()
    if sys.argv[1] == "work":
        from orchestra.orchestrator import Orchestrator
        print(f"worker process {os.getpid()} starting", flush=True)
        orch = Orchestrator()
        if len(sys.argv) > 2:  # a smaller local pool, so two processes must share the global limit
            orch.slots = int(sys.argv[2])
        orch.run_until_idle()
        print(f"worker process {os.getpid()} idle", flush=True)
    elif sys.argv[1] == "mcp":
        from orchestra.integrations import claude_desktop_mcp
        claude_desktop_mcp.serve()
