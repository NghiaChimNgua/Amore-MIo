"""DeepSeek chat completions: the worker pool's model provider.

Plain HTTPS (POST /chat/completions). Works in both modes.
"""

from __future__ import annotations

import httpx

from orchestra import secrets
from orchestra.config import Config
from orchestra.database import Store
from orchestra.integrations.base import LLMResult, ProviderError, logged_call


RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


def _http(cfg: Config) -> httpx.Client:
    # transport retries cover connection failures only; HTTP 429/5xx retries belong to the retry engine (Phase 2).
    return httpx.Client(base_url=cfg.provider("deepseek")["base_url"],
                        timeout=float(cfg.settings.get("request_timeout_s", 600)),
                        transport=httpx.HTTPTransport(retries=int(cfg.settings.get("max_retries", 2))))


def _key() -> str:
    key = secrets.get("deepseek")
    if not key:
        raise ProviderError("DeepSeek API key not set. Run `orchestra secrets set deepseek`.")
    return key


def _parse(data: dict) -> LLMResult:
    try:
        choice = data["choices"][0]
        u = data.get("usage") or {}
    except (KeyError, IndexError, TypeError) as e:
        raise ProviderError(f"unexpected DeepSeek response shape: {str(data)[:300]}") from e
    details = u.get("prompt_tokens_details") or {}
    hit = u.get("prompt_cache_hit_tokens", details.get("prompt_cache_hit_tokens", details.get("cached_tokens", 0))) or 0
    prompt = u.get("prompt_tokens", 0) or 0
    return LLMResult(
        text=choice["message"].get("content") or "",
        model=data.get("model", ""),
        stop_reason=choice.get("finish_reason") or "",
        input_tokens=prompt - hit,
        output_tokens=u.get("completion_tokens", 0) or 0,
        cache_read_tokens=hit,
        reasoning_tokens=(u.get("completion_tokens_details") or {}).get("reasoning_tokens", 0) or 0,
        request_id=data.get("id"),
    )


def complete(cfg: Config, store: Store, *, system: str, prompt: str, json_output: bool = False,
             purpose: str = "worker", project_id: str | None = None, task_id: str | None = None,
             model: str | None = None) -> LLMResult:
    role = cfg.role("worker")
    body = {
        "model": model or role["model"],
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "reasoning_effort": role.get("reasoning_effort", "high"),
        "stream": False,
    }
    if "max_tokens" in role:  # unset: DeepSeek's default (64K with thinking, 128K at max effort)
        body["max_tokens"] = int(role["max_tokens"])
    if json_output:
        body["response_format"] = {"type": "json_object"}  # the prompt must also ask for JSON

    def call() -> LLMResult:
        headers = {"Authorization": f"Bearer {_key()}"}
        try:
            with _http(cfg) as http:
                r = http.post("/chat/completions", json=body, headers=headers)
        except httpx.HTTPError as e:
            raise ProviderError(f"Cannot reach DeepSeek: {type(e).__name__}: {e}", retryable=True) from e
        if r.status_code != 200:
            raise ProviderError(f"DeepSeek API error {r.status_code}: {r.text[:500]}",
                                retryable=r.status_code in RETRYABLE_STATUS)
        return _parse(r.json())

    return logged_call(cfg, store, provider="deepseek", model=body["model"], purpose=purpose,
                       payload={"messages": body["messages"]}, call=call,
                       project_id=project_id, task_id=task_id)


def check_online(cfg: Config) -> str:
    """Free connectivity and credential check (GET /models, no tokens billed)."""
    try:
        with _http(cfg) as http:
            r = http.get("/models", headers={"Authorization": f"Bearer {_key()}"})
    except httpx.HTTPError as e:
        raise ProviderError(f"Cannot reach DeepSeek: {e}") from e
    if r.status_code != 200:
        raise ProviderError(f"DeepSeek API error {r.status_code}: {r.text[:200]}")
    ids = [m.get("id") for m in r.json().get("data", [])]
    want = cfg.role("worker")["model"]
    if want not in ids:
        raise ProviderError(f"worker model {want!r} not offered; available: {ids}")
    return f"{want} available"
