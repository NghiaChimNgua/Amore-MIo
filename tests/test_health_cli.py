import json

from orchestra import cli, health


def test_health_offline(cfg, monkeypatch):
    checks = {c["check"]: c for c in health.run(cfg)}
    assert checks["database"]["status"] == "ok"
    assert checks["deepseek key"]["status"] == "fail"
    assert checks["anthropic key"]["status"] == "ok"  # not needed in desktop mode
    assert not health.healthy(list(checks.values()))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    assert health.healthy(health.run(cfg))


def test_cli_mode_switch(root, capsys):
    assert cli.main(["mode", "api"]) == 0
    assert cli.main(["mode"]) == 0
    assert capsys.readouterr().out.strip().endswith("api")


def test_cli_claude_blocked_in_desktop_mode(root, capsys):
    assert cli.main(["ask", "hi", "--provider", "claude"]) == 1
    assert "desktop mode" in capsys.readouterr().err


def test_mcp_install_merges_and_backs_up(root, capsys):
    path = health.CLAUDE_DESKTOP_CONFIG
    path.write_text(json.dumps({"preferences": {"x": 1}, "mcpServers": {"other": {"command": "y"}}}))
    assert cli.main(["mcp-config", "--install"]) == 0
    data = json.loads(path.read_text())
    assert data["preferences"] == {"x": 1} and "other" in data["mcpServers"]
    assert data["mcpServers"]["ai-orchestra"]["args"] == ["mcp"]
    assert len(list(path.parent.glob("claude_desktop_config.json.bak-*"))) == 1
