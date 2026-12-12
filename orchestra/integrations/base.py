"""Provider-neutral result type, cost estimate and the call ledger."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import Callable

from orchestra.config import Config
from orchestra.database import Store


class ProviderError(Exception):
    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable  # True when the same request may succeed later (network, rate limit, 5xx)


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


def logged_call(cfg: Config, store: Store, *, provider: str, model: str, purpose: str,
                payload: dict, call: Callable[[], LLMResult],
                project_id: str | None = None, task_id: str | None = None) -> LLMResult:
    """Run one cloud call and record it: what left the machine (size and fingerprint,
    not content), tokens, cost, latency and outcome. The row is written as 'started'
    before the request is sent, so a call cut off by a crash still shows in the ledger
    (its cost stays unknown). Failed calls are recorded too."""
    sent = json.dumps(payload, sort_keys=True, default=str).encode()
    row = dict(provider=provider, model=model, mode=cfg.mode, purpose=purpose,
               project_id=project_id, task_id=task_id,
               sent_bytes=len(sent), sent_sha256=hashlib.sha256(sent).hexdigest())
    call_id = store.log_call(**row, status="started")
    start = time.monotonic()
    try:
        result = call()
    except Exception as e:
        store.finish_call(call_id, status="error", error=f"{type(e).__name__}: {e}"[:2000],
                          latency_ms=int((time.monotonic() - start) * 1000))
        raise
    # A fallback or versioned model name missing from the price list is priced as the requested model.
    result.cost_usd = estimate_cost(cfg.price(result.model) or cfg.price(model), result)
    store.finish_call(call_id, status="ok", latency_ms=int((time.monotonic() - start) * 1000),
                      input_tokens=result.input_tokens, output_tokens=result.output_tokens,
                      cache_read_tokens=result.cache_read_tokens, cache_write_tokens=result.cache_write_tokens,
                      reasoning_tokens=result.reasoning_tokens, cost_usd=result.cost_usd,
                      stop_reason=result.stop_reason, request_id=result.request_id)
    return result
