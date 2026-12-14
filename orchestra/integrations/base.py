"""Provider-neutral result type, cost estimate and the call ledger."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import Callable

from orchestra import budget
from orchestra.config import Config
from orchestra.database import Store


class ProviderError(Exception):
    def __init__(self, message: str, retryable: bool = False, cost_usd: float | None = None):
        super().__init__(message)
        self.retryable = retryable  # True when the same request may succeed later (network, rate limit, 5xx)
        # What the failed call cost, only when that is certain: 0 if nothing was sent or the key was rejected.
        # Other errors stay unknown: DeepSeek, for one, bills input that its safety review answers with a 400.
        self.cost_usd = cost_usd


class ModeError(Exception):
    """A call that the current mode does not allow."""


@dataclass
class LLMResult:
    text: str
    model: str
    stop_reason: str
    input_tokens: int = 0          # uncached input
    output_tokens: int = 0         # includes reasoning tokens
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    request_id: str | None = None
    cost_usd: float | None = None


def estimate_cost(price: dict | None, r: LLMResult) -> float | None:
    if not price:
        return None
    per_m = (r.input_tokens * price["input"] + r.output_tokens * price["output"]
             + r.cache_read_tokens * price.get("cache_read", price["input"])
             + r.cache_write_tokens * price.get("cache_write", price["input"]))
    return per_m / 1_000_000


def fingerprint(payload: dict | str) -> tuple[int, str]:
    """Size in bytes and SHA-256 of what is sent, as UTF-8 text or UTF-8 JSON with sorted keys."""
    text = payload if isinstance(payload, str) else json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False)
    sent = text.encode("utf-8", "surrogatepass")
    return len(sent), hashlib.sha256(sent).hexdigest()


def logged_call(cfg: Config, store: Store, *, provider: str, model: str, purpose: str,
                payload: dict, call: Callable[[], LLMResult],
                project_id: str | None = None, task_id: str | None = None, check: Callable | None = None) -> LLMResult:
    """Run one cloud call and record it: what left the machine (size and fingerprint,
    not content), tokens, cost, latency and outcome. The row is written as 'started'
    before the request is sent, so a call cut off by a crash still shows in the ledger
    (its cost stays unknown, and its maximum stays reserved). Failed calls are recorded too.
    The daily cap of the project and provider, and then `check`, can refuse the call before
    anything is recorded or sent (see budget.py and Store.log_call)."""
    sent_bytes, sent_sha256 = fingerprint(payload)

    def allowed(c, row: dict) -> None:
        budget.check(cfg, c, project_id, provider, row["reserved_usd"])
        if check:
            check(c, row)
    try:
        call_id = store.log_call(allowed, provider=provider, model=model, mode=cfg.mode, purpose=purpose,
                                 project_id=project_id, task_id=task_id, sent_bytes=sent_bytes,
                                 sent_sha256=sent_sha256, status="started",
                                 reserved_usd=budget.maximum(cfg, provider, model, budget.input_bytes(payload, sent_bytes),
                                                             payload["max_tokens"]))
    except budget.BudgetError as e:
        store.audit("runtime", "budget.refused", project_id,
                    {"provider": provider, "purpose": purpose, "task": task_id, "reason": str(e)})
        raise
    start, began = time.monotonic(), budget.now()
    try:
        result = call()
    except Exception as e:
        store.finish_call(call_id, status="error", error=f"{type(e).__name__}: {e}"[:2000],
                          cost_usd=getattr(e, "cost_usd", None),
                          latency_ms=int((time.monotonic() - start) * 1000))
        raise
    # If another model answered, the dearer of the two counts; a name missing from the price list counts as the requested one.
    if result.cost_usd is None and result.input_tokens + result.cache_read_tokens + result.output_tokens:
        # without token counts the cost stays unknown, not zero
        dearest = max(estimate_cost(cfg.price(m) or cfg.price(model), result) for m in (model, result.model))
        result.cost_usd = dearest * budget.share(cfg, provider, began, budget.now())
    store.finish_call(call_id, status="ok", latency_ms=int((time.monotonic() - start) * 1000),
                      input_tokens=result.input_tokens, output_tokens=result.output_tokens,
                      cache_read_tokens=result.cache_read_tokens, cache_write_tokens=result.cache_write_tokens,
                      reasoning_tokens=result.reasoning_tokens, cost_usd=result.cost_usd,
                      stop_reason=result.stop_reason, request_id=result.request_id)
    return result
