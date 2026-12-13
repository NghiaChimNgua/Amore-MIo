import json
from types import SimpleNamespace

import httpx
import pytest

from orchestra import config
from orchestra.database import Store
from orchestra.integrations import claude_api, deepseek_api
from orchestra.integrations.base import LLMResult, ModeError, ProviderError, estimate_cost


def test_estimate_cost():
    r = LLMResult(text="", model="m", stop_reason="stop", input_tokens=1_000_000, output_tokens=500_000,
                  cache_read_tokens=2_000_000)
    assert estimate_cost({"input": 1.0, "output": 4.0, "cache_read": 0.1}, r) == pytest.approx(3.2)
    assert estimate_cost(None, r) is None


# --- Claude -----------------------------------------------------------------

class FakeAnthropic:
    def __init__(self, message):
        self.params = None
        outer = self

        class Stream:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def get_final_message(self):
                return message

        def stream(**params):
            outer.params = params
            return Stream()

        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=stream))


def _message(stop_reason="end_turn"):
    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text="Hello")],
        model="claude-opus-5-5", stop_reason=stop_reason, stop_details=SimpleNamespace(category="cyber"),
        usage=SimpleNamespace(input_tokens=1000, output_tokens=500, cache_read_input_tokens=0,
                              cache_creation_input_tokens=0),
    )


@pytest.mark.parametrize("usage, uncached, cached", [
    ({"prompt_tokens": 1000, "prompt_cache_hit_tokens": 400, "prompt_cache_miss_tokens": 600}, 600, 400),
    ({"prompt_tokens": 1000, "prompt_cache_hit_tokens": 400}, 600, 400),
    ({"prompt_tokens": 1000, "prompt_cache_hit_tokens": 400, "prompt_cache_miss_tokens": 900}, 900, 400),
    ({"prompt_tokens": 100, "prompt_cache_hit_tokens": 400}, 0, 400),  # never a negative cost
    ({"prompt_tokens": 1000}, 1000, 0)])
def test_contradictory_cache_counts_never_lower_the_cost(usage, uncached, cached):
    r = deepseek_api._parse({"choices": [{"message": {"content": "x"}}], "usage": usage})
    assert (r.input_tokens, r.cache_read_tokens) == (uncached, cached)


def test_claude_refuses_in_desktop_mode(cfg, store):
    with pytest.raises(ModeError):
        claude_api.complete(cfg, store, "hi", project_id=store.create_project("P")["id"])
    assert store.recent("api_calls") == []


def test_claude_api_mode(root, monkeypatch):
    monkeypatch.setenv("ORCHESTRA_MODE", "api")
    cfg = config.load()
    store = Store(cfg.db_path)
    fake = FakeAnthropic(_message())
    monkeypatch.setattr(claude_api, "client", lambda c: fake)
    r = claude_api.complete(cfg, store, "hi", system="sys", project_id=store.create_project("P")["id"])
    assert r.text == "Hello" and r.cost_usd == pytest.approx(0.014)  # 1000*$4 + 500*$20 per 1M
    p = fake.params
    assert p["model"] == "claude-opus-5-5" and p["output_config"] == {"effort": "high"}
    assert p["fallbacks"] == "default" and claude_api.FALLBACK_BETA in p["betas"]
    assert not {"temperature", "top_p", "top_k", "thinking"} & set(p)  # removed/400 on this API version
    [row] = store.recent("api_calls")
    assert row["status"] == "ok" and row["mode"] == "api" and row["sent_bytes"] > 0


def test_call_is_in_ledger_before_it_returns(cfg, store, project):
    """A process killed mid-call must still leave a row, so spend is not under-counted."""
    from orchestra.integrations.base import LLMResult, logged_call
    seen = []

    def call():
        seen.extend(store.recent("api_calls"))
        return LLMResult(text="x", model="deepseek-v4-pro", stop_reason="stop", input_tokens=10, output_tokens=5)

    logged_call(cfg, store, provider="deepseek", model="deepseek-v4-pro", purpose="worker",
                payload={"max_tokens": 10}, call=call, project_id=project["id"])
    assert [r["status"] for r in seen] == ["started"]
    [row] = store.recent("api_calls")
    assert row["id"] == seen[0]["id"] and row["status"] == "ok" and row["input_tokens"] == 10


def test_claude_without_any_credential(root, monkeypatch, tmp_path):
    """Real SDK, no key and no sign-in profile: a clear ProviderError, not a TypeError traceback."""
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_CONFIG_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))  # no ~/.config/anthropic sign-in profile
    monkeypatch.setenv("ORCHESTRA_MODE", "api")
    cfg = config.load()
    store = Store(cfg.db_path)
    with pytest.raises(ProviderError, match="No Anthropic credential"):
        claude_api.complete(cfg, store, "hi", project_id=store.create_project("P")["id"])
    assert store.recent("api_calls")[0]["status"] == "error"
    with pytest.raises(ProviderError, match="No Anthropic credential"):
        claude_api.check_online(cfg)


def test_claude_refusal_is_an_error(root, monkeypatch):
    monkeypatch.setenv("ORCHESTRA_MODE", "api")
    cfg = config.load()
    store = Store(cfg.db_path)
    monkeypatch.setattr(claude_api, "client", lambda c: FakeAnthropic(_message("refusal")))
    with pytest.raises(ProviderError, match="cyber"):
        claude_api.complete(cfg, store, "hi", project_id=store.create_project("P")["id"])
    assert store.recent("api_calls")[0]["status"] == "error"


def test_claude_client_pins_base_url(root, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://proxy.invalid")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    c = claude_api.client(config.load())
    assert str(c.base_url).startswith("https://api.anthropic.com")


# --- DeepSeek ---------------------------------------------------------------

def _mock_deepseek(monkeypatch, handler):
    def factory(cfg):
        return httpx.Client(base_url=cfg.provider("deepseek")["base_url"], transport=httpx.MockTransport(handler))
    monkeypatch.setattr(deepseek_api, "_http", factory)


def test_deepseek_success(cfg, store, project, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "id": "req-1", "model": "deepseek-v4-pro",
            "choices": [{"finish_reason": "stop", "message": {"content": "{\"a\": 1}"}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "prompt_cache_hit_tokens": 400,
                      "completion_tokens_details": {"reasoning_tokens": 150}}})

    _mock_deepseek(monkeypatch, handler)
    r = deepseek_api.complete(cfg, store, system="s", prompt="p", json_output=True, project_id=project["id"])
    assert seen["auth"] == "Bearer sk-test"
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert seen["body"]["model"] == "deepseek-v4-pro"
    assert seen["body"]["max_tokens"] == 64_000  # DeepSeek's own default, stated so that the cost has a bound
    assert (r.input_tokens, r.cache_read_tokens, r.output_tokens, r.reasoning_tokens) == (600, 400, 200, 150)
    assert r.cost_usd == pytest.approx((600 * 1.32 + 400 * 0.044 + 200 * 3.96) / 1e6)
    assert store.recent("api_calls")[0]["request_id"] == "req-1"


def test_unknown_served_model_priced_as_requested(cfg, store, project, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    _mock_deepseek(monkeypatch, lambda req: httpx.Response(200, json={
        "id": "r", "model": "DeepSeek-V4-Pro-0813",
        "choices": [{"finish_reason": "stop", "message": {"content": "x"}}],
        "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 0}}))
    r = deepseek_api.complete(cfg, store, system="s", prompt="p", project_id=project["id"])
    assert r.cost_usd == pytest.approx(1.32)
    assert store.recent("api_calls")[0]["cost_usd"] == pytest.approx(1.32)


def test_deepseek_http_error_logged(cfg, store, project, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    _mock_deepseek(monkeypatch, lambda req: httpx.Response(401, json={"error": "bad key"}))
    with pytest.raises(ProviderError, match="401"):
        deepseek_api.complete(cfg, store, system="s", prompt="p", project_id=project["id"])
    row = store.recent("api_calls")[0]
    assert row["status"] == "error" and "sk-test" not in row["error"]


def test_deepseek_missing_key(cfg, store, project):
    with pytest.raises(ProviderError, match="secrets set deepseek"):
        deepseek_api.complete(cfg, store, system="s", prompt="p", project_id=project["id"])
