import subprocess

import pytest

from orchestra import secrets


def test_env_wins_over_keychain(root, monkeypatch):
    monkeypatch.setattr(secrets, "_keychain", lambda p: "from-keychain")
    assert secrets.lookup("deepseek") == ("from-keychain", "keychain")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "from-env")
    assert secrets.lookup("deepseek") == ("from-env", "env")


def test_missing_and_unknown(root):
    assert secrets.lookup("anthropic") == (None, None)
    with pytest.raises(KeyError):
        secrets.lookup("openai")


def test_keychain_query(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0 if cmd[-2] == "deepseek" else 44, stdout="sk-123\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert secrets._keychain("deepseek") == "sk-123"
    assert secrets._keychain("anthropic") is None
    assert calls[0] == ["/usr/bin/security", "find-generic-password", "-s", "ai-orchestra", "-a", "deepseek", "-w"]


def test_store_never_passes_key_on_argv(monkeypatch):
    seen = []
    monkeypatch.setattr(subprocess, "call", lambda cmd: seen.append(cmd) or 0)
    secrets.store_interactive("deepseek")
    assert seen[0][-1] == "-w"  # trailing -w makes `security` prompt for the value
