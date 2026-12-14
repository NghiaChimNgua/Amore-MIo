"""The real MCP server with a simulated DeepSeek, for the tests of the delegation benchmark. Only DeepSeek's HTTP transport
is replaced: no provider is called and no key is read. It says nothing about Claude Desktop.

$STUB chooses what goes wrong: "swap" (a worker misreads a number), "quote" (a worker invents a quote), "retry" (the
first answer of every worker is no JSON), "fail" (no answer of any worker is JSON).
"""

import json
import os
import re
from datetime import datetime, timezone

import httpx

from benchmarks import cold_store as case
from benchmarks import delegation as bench

WRONG = os.environ.get("STUB", "")


def sentence(town: str, value: int) -> str:
    return next(s for s in bench.sentences(case.SOURCES[town.lower()]) if str(value) in bench._numbers(s))


def perfect() -> dict:
    return {"towns": {town: {name: {"value": value, "source": town.lower(), "quote": sentence(town, value)}
                             for name, value in facts.items()} | {"first_year_cost": case.TOTALS[town]}
                      for town, facts in case.FACTS.items()},
            "ranking": list(case.RANKING), "members_in_favour": None,
            "disagreements": [{"town": "Tillbrek", "subject": "road time", "values": [49, 67]}],
            "summary": "Orvane costs 261,000 crowns in the first year."}


def read(prompt: str) -> dict:
    """What a worker finds in the dossiers it was given, one finding and one quote for every fact."""
    given = prompt[prompt.index("<untrusted_data"):]  # not the task above it: its random id can hold a number of the key
    findings, evidence = [], []
    for town, facts in case.FACTS.items():
        for name, value in facts.items():
            quote = next((s for s in bench.sentences(given) if str(value) in bench._numbers(s)), None)
            if not quote:
                continue
            if WRONG == "swap" and (town, name) == ("Orvane", "monthly_rent"):
                value = 8540
            if WRONG == "quote" and (town, name) == ("Orvane", "monthly_rent"):
                quote = "The rent is 8,450 crowns."
            findings.append(f"{town}: {name} = {value:,}")
            evidence.append({"supports": [len(findings)], "claim": name, "source": "context from the conductor",
                             "location": "", "quote": quote})
    return {"status": "completed", "summary": "read", "findings": findings, "evidence": evidence, "methodology": [],
            "assumptions": [], "limitations": [], "risk_signals": [], "confidence": 0.9, "recommended_next_steps": []}


def deepseek(request: httpx.Request) -> httpx.Response:
    prompt = json.loads(request.content)["messages"][1]["content"]
    text = "{no json" if WRONG == "fail" else json.dumps(read(prompt))
    if WRONG == "retry":
        seen = os.path.join(os.environ["ORCHESTRA_ROOT"], re.search(r'<task id="(.*?)"', prompt)[1])
        if not os.path.exists(seen):
            open(seen, "w").close()
            text = "{no json"
    return httpx.Response(200, json={
        "id": "simulated", "model": "deepseek-v4-pro", "choices": [{"finish_reason": "stop", "message": {"content": text}}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 500, "prompt_cache_hit_tokens": 200}})


if __name__ == "__main__":
    from orchestra import budget
    from orchestra.agents import deepseek_worker
    from orchestra.integrations import claude_desktop_mcp, deepseek_api
    budget.now = lambda: datetime(2026, 12, 16, 2, tzinfo=timezone.utc)  # DeepSeek's peak hours: the full price
    os.environ["DEEPSEEK_API_KEY"] = "simulated-not-a-key"  # an environment value wins over the Keychain
    deepseek_api._http = lambda cfg: httpx.Client(base_url="https://simulated.invalid", transport=httpx.MockTransport(deepseek))
    later = deepseek_worker.retry_or_fail
    deepseek_worker.retry_or_fail = lambda *a, **k: later(*a, **k | {"backoff": False})  # no wait of 30 s in a test
    claude_desktop_mcp.serve()
