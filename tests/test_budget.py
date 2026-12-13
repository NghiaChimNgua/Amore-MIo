"""Daily spend caps per project and provider. Both providers are mocks: nothing leaves this machine."""

import json
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import httpx2
import pytest

from orchestra import budget, cli, config, database, gate, planner
from orchestra.budget import BudgetError
from orchestra.database import Store
from orchestra.integrations import claude_api, claude_desktop_mcp, deepseek_api
from orchestra.integrations.base import LLMResult, ProviderError, logged_call
from orchestra.orchestrator import Orchestrator

DEEPSEEK_CAP, ANTHROPIC_CAP, RATE = budget.SETTINGS
ANSWER = {"status": "completed", "summary": "Done", "findings": ["f"], "methodology": [],
          "evidence": [{"supports": [1], "claim": "c", "source": "model knowledge", "location": "", "quote": ""}],
          "assumptions": [], "limitations": [], "risk_signals": [], "confidence": 0.5, "recommended_next_steps": []}
MIDNIGHT = ("localtime", "start of day", "utc")


@pytest.fixture
def cfg(root, monkeypatch):
    """Both providers usable, with fixed caps and a fixed rate, whatever the repository ships with."""
    for key, value in (("DEEPSEEK_API_KEY", "sk-test"), ("ANTHROPIC_API_KEY", "sk-test"), ("ORCHESTRA_MODE", "api")):
        monkeypatch.setenv(key, value)
    cfg = config.load()
    cfg.settings.update({DEEPSEEK_CAP: 20.0, ANTHROPIC_CAP: 10.0, RATE: 6.7, "document_task_limit_usd": 2.0,
                         "document_project_day_limit_usd": 10.0})
    return cfg


def claude_events(message):
    start = {"id": "msg_1", "type": "message", "role": "assistant", "model": message["model"], "content": [],
             "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1000, "output_tokens": 1}}
    events = [{"type": "message_start", "message": start},
              {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
              {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hello"}},
              {"type": "content_block_stop", "index": 0},
              {"type": "message_delta", "delta": {"stop_reason": message.get("stop", "end_turn"), "stop_sequence": None},
               "usage": {"output_tokens": 500, "iterations": message.get("iterations")}},
              {"type": "message_stop"}]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


@pytest.fixture(autouse=True)
def providers(root, monkeypatch):
    """Real request and response code for both providers, over mock transports. `reply` holds an exception class,
    a status code, a Claude message or None for a normal answer; a list gives one reply per request."""
    state = SimpleNamespace(sent=[], reply=None, hold=lambda: None, waits=[])

    def next_reply():
        state.hold()
        return state.reply.pop(0) if isinstance(state.reply, list) else state.reply

    def deepseek(request):
        state.sent.append("deepseek")
        reply = next_reply()
        if isinstance(reply, type):
            raise reply("simulated", request=request)
        usage = {"prompt_tokens": 1000, "completion_tokens": 2000}
        if isinstance(reply, int):
            return httpx.Response(reply, text="simulated error")
        return httpx.Response(200, json={"id": "r", "model": "deepseek-v4-pro",
                                         "usage": usage if reply is None else reply, "choices": [
                                             {"finish_reason": "stop", "message": {"content": json.dumps(ANSWER)}}]})

    def claude(request):
        state.sent.append("anthropic")
        reply = next_reply()
        if isinstance(reply, type):
            raise reply("simulated", request=request)
        if isinstance(reply, int):
            return httpx2.Response(reply, json={"type": "error", "error": {"type": "api_error", "message": "no"}})
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                               text=claude_events(reply or {"model": "claude-opus-5-5"}))
    monkeypatch.setattr(deepseek_api, "_http", lambda c: httpx.Client(
        base_url="https://api.deepseek.com", transport=httpx.MockTransport(deepseek)))
    real_client = claude_api.client
    monkeypatch.setattr(claude_api, "client", lambda c: real_client(c).copy(
        http_client=httpx2.Client(transport=httpx2.MockTransport(claude))))
    monkeypatch.setattr(claude_api.time, "sleep", state.waits.append)
    return state


def call(cfg, store, provider, project_id):
    if provider == "deepseek":
        return deepseek_api.complete(cfg, store, system="s", prompt="p", project_id=project_id)
    return claude_api.complete(cfg, store, "p", system="s", project_id=project_id)


def today(cfg, store, provider, project_id):
    with store.connect() as c:
        return budget.today(cfg, c, project_id, provider)


def record(store, provider, project_id, usd=None, *, ts=(), **fields):
    """One earlier call in the ledger; `ts` moves its start time."""
    model = {"deepseek": "deepseek-v4-pro", "anthropic": "claude-opus-5-5"}[provider]
    row = dict(provider=provider, model=model, mode="desktop", purpose="worker", project_id=project_id,
               sent_bytes=100, sent_sha256="x", status="ok", cost_usd=usd) | fields
    call_id = store.log_call(**row)
    if ts:
        with store.connect() as c:
            c.execute(f"UPDATE api_calls SET ts=strftime('%Y-%m-%dT%H:%M:%fZ','now',{', '.join('?' * len(ts))})"
                      " WHERE id=?", (*ts, call_id))


def need(cfg, store, provider):
    """What one call() reserves, in the currency of the cap."""
    pid = store.create_project(f"measure {provider}")["id"]
    call(cfg, store, provider, pid)
    reserved = store.recent("api_calls", 1)[0]["reserved_usd"]
    return reserved * budget.cap(cfg, provider)[2]


def refusals(store):
    return [json.loads(r["detail"]) for r in store.recent("audit_log", 200) if r["action"] == "budget.refused"]


both = pytest.mark.parametrize("provider", budget.CAPS)
CAP = {"deepseek": 20.0, "anthropic": 10.0}
TO_CAP = {"deepseek": 6.7, "anthropic": 1.0}


# --- the caps --------------------------------------------------------------------

def test_shipped_caps_and_rate_are_usable(root):
    shipped = config.load()
    assert budget.cap(shipped, "deepseek")[0] == "CNY" and budget.cap(shipped, "anthropic")[0] == "USD"


@both
@pytest.mark.parametrize("room, allowed", [(0.01, True), (-0.01, False)])
def test_a_call_must_fit_what_is_left(cfg, store, project, providers, provider, room, allowed):
    spent = CAP[provider] - need(cfg, store, provider) - room
    record(store, provider, project["id"], spent / TO_CAP[provider])  # the ledger holds USD
    providers.sent.clear()
    if allowed:
        call(cfg, store, provider, project["id"])
        assert providers.sent == [provider] and refusals(store) == []
        return
    with pytest.raises(BudgetError, match=f"Over the daily {provider} cap"):
        call(cfg, store, provider, project["id"])
    assert providers.sent == [] and len(store.usage_summary(project["id"])) == 1
    assert store.usage_summary(project["id"])[0]["calls"] == 1  # only the earlier call
    assert refusals(store)[0]["provider"] == provider


def test_usd_is_converted_to_cny(cfg, store, project):
    record(store, "deepseek", project["id"], 1.0)
    record(store, "anthropic", project["id"], 1.0)
    t = today(cfg, store, "deepseek", project["id"])
    assert (t["currency"], t["cap"]) == ("CNY", 20.0)
    assert t["spent"] == pytest.approx(6.70) and t["remaining"] == pytest.approx(13.30)
    assert today(cfg, store, "anthropic", project["id"])["spent"] == pytest.approx(1.0)
    cfg.settings[RATE] = 7.0
    assert today(cfg, store, "deepseek", project["id"])["spent"] == pytest.approx(7.0)


BAD = [None, 0, -1, "20", True, float("nan"), float("inf")]


@both
@pytest.mark.parametrize("value", BAD)
def test_a_missing_or_invalid_cap_refuses_every_call(cfg, store, project, providers, provider, value):
    cfg.settings[dict(zip(CAP, (DEEPSEEK_CAP, ANTHROPIC_CAP)))[provider]] = value
    with pytest.raises(BudgetError, match="are off"):
        call(cfg, store, provider, project["id"])
    assert providers.sent == [] and store.recent("api_calls") == [] and len(refusals(store)) == 1


@pytest.mark.parametrize("value", [*BAD, "6.7", 0.149, 67])  # 0.149 is USD per CNY, 67 a lost decimal point
def test_a_missing_or_invalid_rate_refuses_deepseek(cfg, store, project, providers, value):
    cfg.settings[RATE] = value
    with pytest.raises(BudgetError, match="CNY per USD"):
        call(cfg, store, "deepseek", project["id"])
    assert providers.sent == [] and store.recent("api_calls") == []
    call(cfg, store, "anthropic", project["id"])  # its cap is in USD


@both
def test_an_unknown_price_refuses_the_call(cfg, store, project, providers, provider):
    cfg.models["pricing"] = {}
    with pytest.raises(BudgetError, match="No valid price"):
        call(cfg, store, provider, project["id"])
    assert providers.sent == [] and store.recent("api_calls") == []


@both
@pytest.mark.parametrize("project_id", [None, "", "PRJ-typo"])
def test_a_call_without_an_existing_project_is_refused(cfg, store, project, providers, provider, project_id):
    with pytest.raises(BudgetError, match="needs an existing project"):
        call(cfg, store, provider, project_id)
    assert providers.sent == [] and store.recent("api_calls") == []


def test_the_ask_command_needs_a_project(cfg, store, project, providers, capsys):
    assert cli.main(["ask", "hi"]) == 1 and cli.main(["ask", "hi", "--provider", "claude"]) == 1
    assert "--project" in capsys.readouterr().err and providers.sent == []
    assert cli.main(["ask", "hi", "--project", project["id"]]) == 0 and providers.sent == ["deepseek"]


@both
def test_projects_and_providers_have_separate_caps(cfg, store, project, providers, provider):
    other = next(p for p in CAP if p != provider)
    record(store, provider, project["id"], 100)
    with pytest.raises(BudgetError):
        call(cfg, store, provider, project["id"])
    call(cfg, store, other, project["id"])
    call(cfg, store, provider, store.create_project("Other")["id"])
    assert providers.sent == [other, provider]


@both
def test_the_cap_resets_at_local_midnight(cfg, store, project, providers, provider):
    record(store, provider, project["id"], 100, ts=(*MIDNIGHT, "-1 seconds"))
    record(store, provider, project["id"], reserved_usd=100, status="started", ts=("-2 days",))
    call(cfg, store, provider, project["id"])
    record(store, provider, project["id"], 100, ts=MIDNIGHT)
    with pytest.raises(BudgetError):
        call(cfg, store, provider, project["id"])
    assert providers.sent == [provider]


# --- reservations ----------------------------------------------------------------

@both
def test_a_running_call_reserves_its_maximum_and_then_counts_its_real_cost(cfg, store, project, providers, provider):
    during = []
    providers.hold = lambda: during.append(today(cfg, store, provider, project["id"]))
    cost = call(cfg, store, provider, project["id"]).cost_usd
    [row], [running] = store.recent("api_calls"), during
    assert running["spent"] == 0 and running["reserved"] == pytest.approx(row["reserved_usd"] * TO_CAP[provider])
    after = today(cfg, store, provider, project["id"])
    assert after["reserved"] == 0 and after["spent"] == pytest.approx(cost * TO_CAP[provider])
    assert 0 < cost < row["reserved_usd"]


def test_the_maximum_counts_every_byte_and_the_full_answer(cfg, store, project):
    for provider in CAP:
        call(cfg, store, provider, project["id"])
    claude, worker = store.recent("api_calls")
    tokens = worker["sent_bytes"] + 1000
    assert worker["reserved_usd"] == pytest.approx((tokens * 1.32 + 64_000 * 3.96) / 1e6)
    tokens = claude["sent_bytes"] + 1000  # Claude may decline after a full answer; a fallback model then reads it
    assert claude["reserved_usd"] == pytest.approx(
        (tokens * 4 + 64_000 * 20 + (tokens + 64_000) * 5 + 64_000 * 25) / 1e6)


def test_the_answer_limit_is_always_stated(cfg):
    def limit(**role):
        cfg.models["worker"] = {"provider": "deepseek", "model": "deepseek-v4-pro"} | role
        return deepseek_api.body(cfg, system="s", prompt="p")["max_tokens"]
    assert limit() == limit(reasoning_effort="high") == 64_000
    assert limit(reasoning_effort="max") == 128_000 and limit(max_tokens=500) == 500


@pytest.mark.parametrize("provider, reply, known", [
    ("deepseek", httpx.ConnectError, True), ("deepseek", 401, True),
    ("deepseek", httpx.ReadTimeout, False), ("deepseek", 503, False), ("deepseek", 429, False),
    ("deepseek", 400, False),  # DeepSeek bills the input of a request that its safety review rejects
    ("deepseek", {}, False),   # an answer without token counts
    ("anthropic", httpx2.ConnectError, True), ("anthropic", 401, True),
    ("anthropic", httpx2.ReadTimeout, False), ("anthropic", 529, False), ("anthropic", 400, False)])
def test_only_a_certain_cost_frees_the_reservation(cfg, store, project, providers, provider, reply, known):
    providers.reply, cfg.settings["max_retries"] = reply, 0
    try:
        call(cfg, store, provider, project["id"])
    except ProviderError:
        pass
    [row] = store.recent("api_calls")
    assert row["cost_usd"] == (0 if known else None) and providers.sent == [provider]
    assert (today(cfg, store, provider, project["id"])["reserved"] == 0) == known


def test_a_missing_key_costs_nothing(cfg, store, project, providers, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    with pytest.raises(ProviderError, match="not set"):
        call(cfg, store, "deepseek", project["id"])
    assert today(cfg, store, "deepseek", project["id"])["reserved"] == 0 and providers.sent == []


@both
def test_a_call_cut_off_by_a_crash_stays_reserved(cfg, store, project, providers, provider):
    class Killed(BaseException):
        pass

    def die():
        raise Killed
    providers.hold = die
    with pytest.raises(Killed):
        call(cfg, store, provider, project["id"])
    [row] = Store(cfg.db_path).recent("api_calls")
    assert row["status"] == "started"
    assert today(cfg, store, provider, project["id"])["reserved"] == pytest.approx(
        row["reserved_usd"] * TO_CAP[provider])


@both
def test_an_old_call_without_a_reservation_counts_at_its_maximum(cfg, store, project, provider):
    record(store, provider, project["id"], status="error")  # written by a version before schema v6
    model = "deepseek-v4-pro" if provider == "deepseek" else "claude-opus-5-5"
    assert today(cfg, store, provider, project["id"])["reserved"] == pytest.approx(
        budget.maximum(cfg, provider, model, 100, 64_000) * TO_CAP[provider])


# --- peak and off-peak -----------------------------------------------------------

def at(day, clock):
    """A moment in UTC. 2026-12-14 is a Monday."""
    return datetime.fromisoformat(f"2026-12-{day}T{clock}").replace(tzinfo=timezone.utc)


@pytest.fixture
def clock(monkeypatch):
    """The times that a call starts and ends."""
    def set_(start, end):
        times = iter((start, end))
        monkeypatch.setattr(budget, "now", lambda: next(times))
    return set_


SATURDAY = at(19, "02:00"), at(19, "02:10")


@pytest.mark.parametrize("start, end, share", [
    (at(14, "02:00"), at(14, "02:10"), 1), (at(18, "09:00"), at(18, "09:30"), 1),
    (at(14, "04:30"), at(14, "05:30"), 0.5), (at(14, "10:30"), at(14, "23:00"), 0.5),
    (at(19, "02:00"), at(19, "09:00"), 0.5), (at(20, "07:00"), at(20, "08:00"), 0.5),  # the weekend
    (at(14, "00:30"), at(14, "01:10"), 1),    # runs into peak hours
    (at(14, "03:50"), at(14, "04:30"), 1),    # runs out of them
    (at(14, "04:30"), at(14, "10:30"), 1),    # spans them
    (at(20, "23:00"), at(21, "00:30"), 0.5), (at(20, "23:00"), at(21, "01:30"), 1),    # Sunday night to Monday
    (at(18, "10:30"), at(21, "00:30"), 0.5), (at(18, "10:30"), at(22, "00:30"), 1),    # days, after a sleeping Mac
    (at(14, "00:54"), at(14, "00:54"), 0.5), (at(14, "00:56"), at(14, "00:56"), 1),    # five minutes of margin
    (at(14, "04:04"), at(14, "04:04"), 1), (at(14, "04:06"), at(14, "04:06"), 0.5),
    (at(19, "02:10"), at(19, "02:00"), 1)])   # the clock went backwards: the times prove nothing
def test_the_off_peak_share_needs_the_whole_call_outside_peak_hours(cfg, start, end, share):
    assert budget.share(cfg, "deepseek", start, end) == share
    assert budget.share(cfg, "anthropic", start, end) == 1
    del cfg.models["off_peak"]
    assert budget.share(cfg, "deepseek", start, end) == 1


CACHED = {"prompt_tokens": 1000, "completion_tokens": 2000, "prompt_cache_hit_tokens": 400,
          "prompt_cache_miss_tokens": 600}


@pytest.mark.parametrize("times, share", [
    (SATURDAY, 0.5), ((at(14, "00:30"), at(14, "01:10")), 1), ((at(14, "03:50"), at(14, "04:30")), 1)])
def test_a_finished_call_costs_the_rate_of_its_hours_and_reserves_the_peak_price(cfg, store, project, providers,
                                                                                  clock, times, share):
    during = []
    providers.hold = lambda: during.append(today(cfg, store, "deepseek", project["id"])["reserved"])
    providers.reply = CACHED
    clock(*times)
    result = call(cfg, store, "deepseek", project["id"])
    [row] = store.recent("api_calls")
    assert row["cost_usd"] == result.cost_usd == pytest.approx(
        share * (600 * 1.32 + 400 * 0.044 + 2000 * 3.96) / 1e6)
    assert row["reserved_usd"] == pytest.approx(((row["sent_bytes"] + 1000) * 1.32 + 64_000 * 3.96) / 1e6)
    assert during == [pytest.approx(row["reserved_usd"] * 6.7)]
    assert today(cfg, store, "deepseek", project["id"])["spent"] == pytest.approx(row["cost_usd"] * 6.7)


def test_a_call_must_fit_at_the_peak_price_off_peak_too(cfg, store, project, providers, clock):
    clock(*SATURDAY)
    record(store, "deepseek", project["id"], (20 - 0.75 * need(cfg, store, "deepseek")) / 6.7)
    providers.sent.clear()
    with pytest.raises(BudgetError, match="Over the daily deepseek cap"):
        call(cfg, store, "deepseek", project["id"])
    assert providers.sent == []


@pytest.mark.parametrize("reply", [httpx.ReadTimeout, 503, {}])
def test_an_unknown_cost_stays_at_the_peak_maximum_off_peak_too(cfg, store, project, providers, clock, reply):
    clock(*SATURDAY)
    providers.reply = reply
    try:
        call(cfg, store, "deepseek", project["id"])
    except ProviderError:
        pass
    [row] = store.recent("api_calls")
    assert row["cost_usd"] is None
    assert today(cfg, store, "deepseek", project["id"])["reserved"] == pytest.approx(
        ((row["sent_bytes"] + 1000) * 1.32 + 64_000 * 3.96) / 1e6 * 6.7)


@pytest.mark.parametrize("asked, served", [("deepseek-v4-pro", "deepseek-flash"), ("deepseek-flash", "deepseek-v4-pro"),
                                          ("deepseek-v4-pro", "unlisted")])
def test_a_call_answered_by_another_model_costs_the_dearer_one(cfg, store, project, asked, served):
    def answer():
        return LLMResult(text="x", model=served, stop_reason="stop", input_tokens=1000, output_tokens=2000)
    cost = logged_call(cfg, store, provider="deepseek", model=asked, purpose="worker", payload={"max_tokens": 10},
                       call=answer, project_id=project["id"]).cost_usd
    assert cost == pytest.approx((1000 * 1.32 + 2000 * 3.96) / 1e6)


def test_claude_costs_the_same_at_every_hour(cfg, store, project, clock):
    clock(*SATURDAY)
    assert call(cfg, store, "anthropic", project["id"]).cost_usd == pytest.approx((1000 * 4 + 500 * 20) / 1e6)


# --- retries ---------------------------------------------------------------------

def work(cfg, store):
    with store.connect() as c:
        c.execute("UPDATE tasks SET not_before=NULL")  # no waiting for the retry delay
    o = Orchestrator(lambda: cfg)
    o.tick()
    o._pool.shutdown(wait=True)


def test_retries_of_an_ordinary_task_stop_at_the_cap(cfg, store, project, providers):
    planner.submit(cfg, store, project["id"], "g", [{"key": "a", "title": "t", "instructions": "x"}])
    providers.reply = 503
    work(cfg, store)
    one = today(cfg, store, "deepseek", project["id"])["reserved"]
    cfg.settings[DEEPSEEK_CAP] = 2.5 * one
    work(cfg, store)
    work(cfg, store)
    [task] = store.list_tasks()
    assert providers.sent == ["deepseek"] * 2 and task["status"] == "FAILED"
    assert "Over the daily deepseek cap" in task["error"] and refusals(store)[0]["task"] == task["id"]


def test_claude_retries_are_recorded_one_by_one(cfg, store, project, providers):
    providers.reply = [529, httpx2.ReadTimeout, None]
    cfg.settings[ANTHROPIC_CAP] = 20
    assert call(cfg, store, "anthropic", project["id"]).text == "Hello"
    assert [r["status"] for r in store.recent("api_calls")] == ["ok", "error", "error"]
    assert len(providers.sent) == 3 and providers.waits == [2, 4]
    t = today(cfg, store, "anthropic", project["id"])
    assert t["reserved"] == pytest.approx(2 * store.recent("api_calls")[0]["reserved_usd"])


def test_claude_retries_stop_at_the_cap(cfg, store, project, providers):
    cfg.settings[ANTHROPIC_CAP] = 1.5 * need(cfg, store, "anthropic")
    providers.sent.clear()
    providers.reply = 529
    with pytest.raises(BudgetError, match="Over the daily anthropic cap"):
        call(cfg, store, "anthropic", project["id"])
    assert providers.sent == ["anthropic"]


def test_claude_errors_that_cannot_pass_are_not_retried(cfg, store, project, providers):
    providers.reply = 400
    with pytest.raises(ProviderError, match="400"):
        call(cfg, store, "anthropic", project["id"])
    assert len(providers.sent) == 1


@pytest.mark.parametrize("stop", ["end_turn", "refusal"])
def test_a_claude_fallback_counts_both_attempts(cfg, store, project, providers, stop):
    def used(kind, model, tokens):
        return {"type": kind, "model": model, "input_tokens": 1000, "output_tokens": tokens,
                "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    providers.reply = {"model": "claude-opus-4-8", "stop": stop, "iterations": [
        used("message", "claude-opus-5-5", 300), used("fallback_message", "claude-opus-4-8", 500)]}
    try:
        call(cfg, store, "anthropic", project["id"])
    except ProviderError as e:
        assert stop == "refusal" and "declined" in str(e)
    assert store.recent("api_calls")[0]["cost_usd"] == pytest.approx(
        (1000 * 4 + 300 * 20 + 1000 * 5 + 500 * 25) / 1e6)


# --- calls at the same time ------------------------------------------------------

@both
def test_calls_at_once_cannot_exceed_the_cap(cfg, store, project, providers, provider):
    fits, total = 3, 8
    key = DEEPSEEK_CAP if provider == "deepseek" else ANTHROPIC_CAP
    cfg.settings[key] = cap = (fits + 0.5) * need(cfg, store, provider)
    providers.sent.clear()
    all_refused, barrier, results = threading.Event(), threading.Barrier(total), []
    providers.hold = lambda: all_refused.wait(20)  # no answer, so no real cost, before every refusal has happened

    def go():
        barrier.wait()
        try:
            results.append(call(cfg, Store(cfg.db_path), provider, project["id"]))
        except BudgetError as e:
            results.append(e)
            if sum(isinstance(r, BudgetError) for r in results) == total - fits:
                all_refused.set()
    threads = [threading.Thread(target=go) for _ in range(total)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert sum(isinstance(r, BudgetError) for r in results) == total - fits and len(providers.sent) == fits
    rows = [r for r in store.recent("api_calls") if r["project_id"] == project["id"]]
    assert len(rows) == fits and sum(r["reserved_usd"] for r in rows) * TO_CAP[provider] <= cap


# --- documents and Claude Desktop ------------------------------------------------

@pytest.fixture
def desktop(cfg, store, project, monkeypatch):
    """The same configuration in desktop mode, and a document."""
    monkeypatch.setenv("ORCHESTRA_MODE", "desktop")
    with store.connect() as c:
        c.execute("INSERT INTO documents (id, project_id, original_name, media_type, byte_size, sha256, local_path)"
                  " VALUES ('DOC-1',?,'synthetic.pdf','application/pdf',1,?,'x')", (project["id"], "a" * 64))
        c.execute("INSERT INTO document_units (document_id, unit_type, locator, content, warnings, extraction_method)"
                  " VALUES ('DOC-1','page_text','page:1','Synthetic text','[]','test')")
    return config.Config(**vars(cfg) | {"mode": "desktop"})


def approved(cfg, store, destination):
    p = gate.preview(cfg, store, "DOC-1", destination, (), "Summarise")
    gate.decide(cfg, store, p["preview_id"], gate.owner_view(cfg, store, p["preview_id"])[2])
    return p


def test_documents_and_ordinary_tasks_share_the_deepseek_cap(desktop, store, project, providers):
    p = approved(desktop, store, "deepseek")
    record(store, "deepseek", project["id"], 2.9)  # an ordinary task: CNY 19.43 of 20
    with pytest.raises(BudgetError, match="Over the daily deepseek cap"):
        gate.queue(desktop, store, p["preview_id"])
    assert store.list_tasks() == [] and gate.get(store, p["preview_id"])["status"] == "approved"  # usable tomorrow
    with pytest.raises(BudgetError):
        gate.run(desktop, store, p["preview_id"], None)
    with pytest.raises(BudgetError):
        approved(desktop, store, "deepseek")
    assert providers.sent == [] and gate.get(store, p["preview_id"])["status"] == "approved"


def test_a_document_task_uses_up_the_cap_for_ordinary_tasks(desktop, store, project, providers):
    p = approved(desktop, store, "deepseek")
    gate.queue(desktop, store, p["preview_id"])
    work(desktop, store)
    desktop.settings[DEEPSEEK_CAP] = today(desktop, store, "deepseek", project["id"])["spent"]
    assert desktop.settings[DEEPSEEK_CAP] > 0
    with pytest.raises(BudgetError):
        call(desktop, store, "deepseek", project["id"])


def test_claude_desktop_is_not_metered(desktop, store, project, providers):
    record(store, "deepseek", project["id"], 100)
    record(store, "anthropic", project["id"], 100)
    p = gate.preview(desktop, store, "DOC-1", "claude-desktop")
    assert p["billing"] == "non-metered" and p["daily_cap"].startswith("none: a subscription")
    with pytest.raises(gate.GateError, match="is pending"):  # approval is still needed
        gate.read(desktop, store, p["preview_id"])
    p = approved(desktop, store, "claude-desktop")
    before = {x: today(desktop, store, x, project["id"]) for x in CAP}
    assert "Synthetic text" in gate.read(desktop, store, p["preview_id"])
    [row] = [r for r in store.recent("api_calls") if r["provider"] == "claude-desktop"]
    assert (row["billing"], row["cost_usd"], row["reserved_usd"]) == ("non-metered", None, None)
    assert {x: today(desktop, store, x, project["id"]) for x in CAP} == before and providers.sent == []


# --- what the owner and Claude see -----------------------------------------------

def test_a_preview_shows_the_cap(desktop, store, project):
    record(store, "deepseek", project["id"], 1.0)
    record(store, "deepseek", project["id"], reserved_usd=0.5, status="started")
    shown = gate.preview(desktop, store, "DOC-1", "deepseek", (), "Summarise")
    assert "CNY 20.00 per project and day" in shown["daily_cap"] and "ordinary tasks included" in shown["daily_cap"]
    assert "6.70 spent, 3.35 reserved, 9.95 left today" in shown["daily_cap"]
    assert f"One attempt reserves {shown['max_cost_usd'] * 6.7:.2f}" in shown["daily_cap"]
    desktop.settings[RATE] = None
    assert "usd_to_cny_rate" in gate.facts(desktop, store, shown["preview_id"])["daily_cap"]


def test_usage_shows_caps_and_reservations(cfg, store, project, capsys):
    record(store, "deepseek", project["id"], 1.0)
    record(store, "deepseek", project["id"], reserved_usd=0.5, status="started")
    assert cli.main(["usage"]) == 0
    out = capsys.readouterr().out
    table = out.split("== daily caps per project, today ==")[1].split()
    start = table.index("deepseek")
    shipped = config.load().settings
    assert table[start - 1] == project["id"] and table[start + 1] == "CNY"
    assert float(table[start + 2]) == shipped[DEEPSEEK_CAP]
    assert float(table[start + 3]) == pytest.approx(shipped[RATE])
    assert float(table[start + 4]) == pytest.approx(shipped[RATE] / 2)
    assert "anthropic" in table and "metered" in out


@pytest.mark.parametrize("now, rate", [(at(14, "02:00"), "100%"), (at(19, "02:00"), "50%")])
def test_usage_shows_the_peak_hours_and_the_rate_now(cfg, store, monkeypatch, capsys, now, rate):
    monkeypatch.setattr(budget, "now", lambda: now)
    assert cli.main(["usage"]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "Peak hours of deepseek: 01:00-04:00, 06:00-10:00 UTC, Monday to Friday" in out
    assert f"outside them 50% of the listed price. Now: {rate}." in out


@pytest.mark.anyio
async def test_mcp_status_shows_the_caps_and_says_not_to_dodge_them(desktop, store, project):
    record(store, "deepseek", project["id"], 1.0)
    caps = {r["provider"]: r for r in claude_desktop_mcp.orchestra_status()["daily_caps"]}
    assert set(caps) == set(CAP) and caps["deepseek"]["spent"] > 0 and caps["deepseek"]["currency"] == "CNY"
    assert "Do not create another project to get around a cap" in claude_desktop_mcp.INSTRUCTIONS


def test_a_refused_worker_task_fails_without_a_retry(cfg, store, project, providers, run_one):
    cfg.settings[DEEPSEEK_CAP] = None
    task = run_one()
    assert task["status"] == "FAILED" and task["attempts"] == 1 and "BudgetError" in task["error"]
    assert providers.sent == []


def test_migration_6_keeps_the_ledger(tmp_path, monkeypatch):
    path = tmp_path / "v5.db"
    monkeypatch.setattr(database, "MIGRATIONS", database.MIGRATIONS[:5])
    old = Store(path)
    pid = old.create_project("P")["id"]
    record(old, "deepseek", pid, 0.5)
    record(old, "deepseek", pid, status="error")
    before = old.recent("api_calls")
    monkeypatch.undo()
    new = Store(path)
    assert new.schema_version() == len(database.MIGRATIONS) and new.quick_check() == "ok"
    assert new.recent("api_calls") == [r | {"reserved_usd": None, "billing": "metered"} for r in before]
