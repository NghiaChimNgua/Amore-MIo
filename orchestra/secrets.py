"""API keys: environment variable first, then the macOS Keychain.

Keys are never written to config files, the database or logs.
"""

from __future__ import annotations

import os
import subprocess

SERVICE = "ai-orchestra"
SECURITY = "/usr/bin/security"
ENV_VARS = {"anthropic": "ANTHROPIC_API_KEY", "deepseek": "DEEPSEEK_API_KEY"}


def _keychain(provider: str) -> str | None:
    try:
        r = subprocess.run(
            [SECURITY, "find-generic-password", "-s", SERVICE, "-a", provider, "-w"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (r.stdout.strip() or None) if r.returncode == 0 else None


def lookup(provider: str) -> tuple[str | None, str | None]:
    """Return (key, source) where source is 'env', 'keychain' or None."""
    if provider not in ENV_VARS:
        raise KeyError(f"unknown provider {provider!r}")
    if key := os.environ.get(ENV_VARS[provider], "").strip():
        return key, "env"
    if key := _keychain(provider):
        return key, "keychain"
    return None, None


def get(provider: str) -> str | None:
    return lookup(provider)[0]


def store_interactive(provider: str) -> int:
    """Save a key to the Keychain. `security` prompts for it on the terminal,
    so the key never appears in argv, shell history or this process."""
    if provider not in ENV_VARS:
        raise KeyError(f"unknown provider {provider!r}")
    return subprocess.call([SECURITY, "add-generic-password", "-U", "-s", SERVICE, "-a", provider, "-w"])

