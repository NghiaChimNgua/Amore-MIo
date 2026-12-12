"""Claude through the Anthropic API: the conductor in `api` mode (pay-as-you-go).

In `desktop` mode Claude Desktop is the conductor, so this adapter refuses to
send requests: no surprise API bills and never two conductors at once.
"""

from __future__ import annotations

import anthropic

from orchestra import secrets
from orchestra.config import Config
from orchestra.database import Store
from orchestra.integrations.base import LLMResult, ModeError, ProviderError, logged_call

FALLBACK_BETA = "server-side-fallback-2026-07-01"
NO_CREDENTIAL = ("No Anthropic credential found. Run `orchestra secrets set anthropic`, "
                 "or sign in with `ant auth login`.")


def _no_credential(e: TypeError) -> bool:
    # With no credential at all the SDK raises TypeError while building headers, before any request.
    return "Could not resolve authentication method" in str(e)


def client(cfg: Config) -> anthropic.Anthropic:
    # base_url is always explicit so an ANTHROPIC_BASE_URL set by another tool is never inherited.
    kwargs = dict(base_url=cfg.provider("anthropic")["base_url"],
                  timeout=float(cfg.settings.get("request_timeout_s", 600)),
                  max_retries=int(cfg.settings.get("max_retries", 2)))
    if key := secrets.get("anthropic"):
        kwargs["api_key"] = key
    # With no key, the SDK uses its own credential chain (e.g. an `ant auth login` profile).
    return anthropic.Anthropic(**kwargs)


def complete(cfg: Config, store: Store, prompt: str, *, system: str | None = None,
             json_schema: dict | None = None, purpose: str = "conductor",
             project_id: str | None = None, task_id: str | None = None) -> LLMResult:
    """One Claude request. With `json_schema`, the reply text is JSON matching it (structured outputs)."""
    if cfg.mode != "api":
        raise ModeError("Claude API calls are off in desktop mode: Claude Desktop is the conductor. "
                        "Switch with `orchestra mode api`.")
    role = cfg.role("conductor")
    params = dict(
        model=role["model"],
        max_tokens=int(role.get("max_tokens", 64000)),
        output_config={"effort": role.get("effort", "high")},
        messages=[{"role": "user", "content": prompt}],
        # On a safety refusal the API re-runs the request on a fallback model it picks.
        betas=[FALLBACK_BETA],
        fallbacks="default",
    )
    if system:
        params["system"] = system
    if json_schema:
        params["output_config"]["format"] = {"type": "json_schema", "schema": json_schema}

    def call() -> LLMResult:
        try:
            with client(cfg).beta.messages.stream(**params) as stream:
                msg = stream.get_final_message()
        except anthropic.AuthenticationError as e:
            raise ProviderError("Anthropic rejected the credential. Run `orchestra secrets set anthropic`.") from e
        except anthropic.RateLimitError as e:
            raise ProviderError("Anthropic rate limit still hit after retries.", retryable=True) from e
        except anthropic.APIStatusError as e:
            raise ProviderError(f"Anthropic API error {e.status_code}: {e.message}",
                                retryable=e.status_code >= 500) from e
        except anthropic.APIConnectionError as e:
            raise ProviderError(f"Cannot reach the Anthropic API: {e}", retryable=True) from e
        except anthropic.AnthropicError as e:
            raise ProviderError(f"Anthropic client error: {e}") from e
        except TypeError as e:
            if not _no_credential(e):
                raise
            raise ProviderError(NO_CREDENTIAL) from e
        if msg.stop_reason == "refusal":
            details = getattr(msg, "stop_details", None)
            raise ProviderError(f"Claude declined (category: {getattr(details, 'category', None)}).")
        u = msg.usage
        return LLMResult(
            text="".join(b.text for b in msg.content if b.type == "text"),
            model=msg.model,
            stop_reason=msg.stop_reason or "",
            input_tokens=u.input_tokens or 0,
            output_tokens=u.output_tokens or 0,
            cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_write_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
            request_id=getattr(msg, "_request_id", None),
        )

    return logged_call(cfg, store, provider="anthropic", model=role["model"], purpose=purpose,
                       payload={k: v for k, v in params.items() if k in ("system", "messages")},
                       call=call, project_id=project_id, task_id=task_id)


def check_online(cfg: Config) -> str:
    """Free connectivity and credential check (Models API, no tokens billed)."""
    model = cfg.role("conductor")["model"]
    try:
        info = client(cfg).models.retrieve(model)
    except anthropic.AnthropicError as e:
        raise ProviderError(f"{type(e).__name__}: {e}") from e
    except TypeError as e:
        if not _no_credential(e):
            raise
        raise ProviderError(NO_CREDENTIAL) from e
    return f"{info.id} reachable"
