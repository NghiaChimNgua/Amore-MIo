"""Hard daily spend caps: per project and provider, for every billable call.

logged_call runs check() in the transaction that records the call, so calls at the same time cannot share
the last of a cap. A call reserves the most it can cost; the real cost replaces that once it is known. A call
that is running, was cut off or failed without a known cost stays at its maximum. The day is this Mac's
calendar day on which the call started. Claude Desktop is a subscription: it is not billed per call and no
cap here limits it.
"""

from __future__ import annotations

import math
import sqlite3

from orchestra.config import Config
from orchestra.database import Store

CAPS = {"deepseek": ("CNY", "deepseek_project_day_limit_cny"),
        "anthropic": ("USD", "anthropic_project_day_limit_usd")}
RATE = "usd_to_cny_rate"
RATE_RANGE = (5, 10)        # outside it the rate is a typing error, for example USD per CNY
SETTINGS = (*(key for _, key in CAPS.values()), RATE)
OVERHEAD_TOKENS = 1_000     # chat template and output-format tokens that a provider adds
OLD_CALL_TOKENS = 64_000    # the answer limit of calls recorded before schema v6, which kept no reservation


class BudgetError(Exception):
    """A billable call that was refused. Nothing was sent."""


def positive(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def cost(cfg: Config, model: str, input_tokens: float, output_tokens: float) -> float:
    price = cfg.price(model) or {}
    if not positive(price.get("input")) or not positive(price.get("output")):
        raise BudgetError(f"No valid price for {model} in config/models.yaml, so its cost cannot be limited.")
    return (input_tokens * price["input"] + output_tokens * price["output"]) / 1_000_000


def maximum(cfg: Config, provider: str, model: str, sent_bytes: int, max_tokens: int) -> float:
    """The most one call can cost, in USD: every byte sent is a token, and the answer has its full length."""
    tokens = sent_bytes + OVERHEAD_TOKENS
    most = cost(cfg, model, tokens, max_tokens)
    if provider == "anthropic":
        # A request that Claude declines runs once more on a model that Anthropic picks (fallbacks="default"),
        # which also reads what the first model had written. Count the dearest one in the price list.
        others = [m for m in cfg.models["pricing"] if m.startswith("claude-") and m != model] or [model]
        most += max(cost(cfg, m, tokens + max_tokens, max_tokens) for m in others)
    return most


def cap(cfg: Config, provider: str) -> tuple[str, float, float]:
    """Currency and amount of a provider's daily cap, and the rate from the ledger's USD to that currency."""
    currency, key = CAPS[provider]
    limit, rate = cfg.settings.get(key), cfg.settings.get(RATE) if currency == "CNY" else 1.0
    if not positive(limit):
        raise BudgetError(f"Calls to {provider} are off: {key} in config/settings.yaml must be a positive"
                          f" number ({currency}).")
    if currency == "CNY" and not (positive(rate) and RATE_RANGE[0] <= rate <= RATE_RANGE[1]):
        raise BudgetError(f"Calls to {provider} are off: {RATE} in config/settings.yaml must be the number of CNY"
                          f" per USD, from {RATE_RANGE[0]} to {RATE_RANGE[1]}.")
    return currency, limit, rate


def today(cfg: Config, c: sqlite3.Connection, project_id: str, provider: str) -> dict:
    """The cap and what this project has used of it today, in the currency of the cap."""
    currency, limit, rate = cap(cfg, provider)
    spent = reserved = 0.0
    for r in c.execute("SELECT model, sent_bytes, cost_usd, reserved_usd FROM api_calls WHERE project_id=? AND"
                       " provider=? AND date(ts,'localtime')=date('now','localtime')", (project_id, provider)):
        if r["cost_usd"] is not None:
            spent += r["cost_usd"] * rate
        elif r["reserved_usd"] is not None:
            reserved += r["reserved_usd"] * rate
        else:
            reserved += maximum(cfg, provider, r["model"], r["sent_bytes"], OLD_CALL_TOKENS) * rate
    return {"project": project_id, "provider": provider, "currency": currency, "cap": limit,
            "spent": spent, "reserved": reserved, "remaining": limit - spent - reserved}


def check(cfg: Config, c: sqlite3.Connection, project_id: str | None, provider: str, max_usd: float) -> None:
    """Raise BudgetError unless a call that costs at most max_usd fits. Final only under the write lock."""
    if not c.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
        raise BudgetError("A billable call needs an existing project, because the daily caps are per project."
                          " Name one, for example with --project PRJ-xxxxxxxx.")
    t, need = today(cfg, c, project_id, provider), max_usd * cap(cfg, provider)[2]
    if not t["spent"] + t["reserved"] + need <= t["cap"]:
        raise BudgetError(f"Over the daily {provider} cap of this project: {t['currency']} {t['spent']:.2f} spent and"
                          f" {t['reserved']:.2f} reserved of {t['cap']:.2f}, and this call can cost up to {need:.2f}."
                          " The cap resets at local midnight.")


def overview(cfg: Config, store: Store, project_id: str | None = None) -> list[dict]:
    """Today's caps of one project, or of every project with a billable call today."""
    rows = []
    with store.connect() as c:
        ids = [project_id] if project_id else [r["project_id"] for r in c.execute(
            "SELECT DISTINCT project_id FROM api_calls WHERE project_id IS NOT NULL AND billing='metered'"
            " AND date(ts,'localtime')=date('now','localtime') ORDER BY project_id")]
        for pid in ids:
            for provider in CAPS:
                try:
                    rows.append({k: round(v, 4) if isinstance(v, float) else v
                                 for k, v in today(cfg, c, pid, provider).items()})
                except BudgetError as e:
                    rows.append({"project": pid, "provider": provider, "error": str(e)})
    return rows
