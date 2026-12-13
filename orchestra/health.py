"""Health checks. Offline checks cost nothing; --online adds free provider pings."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

from orchestra import budget, secrets
from orchestra.config import Config
from orchestra.database import MIGRATIONS, Store

CLAUDE_DESKTOP_CONFIG = Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
MCP_NAME = "ai-orchestra"


def _check(name: str, fn) -> dict:
    try:
        status, detail = fn()
    except Exception as e:
        status, detail = "fail", f"{type(e).__name__}: {e}"
    return {"check": name, "status": status, "detail": detail}


def _python():
    ok = sys.version_info >= (3, 12)
    return ("ok" if ok else "fail"), sys.version.split()[0]


def _database(cfg: Config):
    store = Store(cfg.db_path)
    v, integrity = store.schema_version(), store.quick_check()
    if integrity != "ok":
        return "fail", f"integrity: {integrity}"
    if v != len(MIGRATIONS):
        return "fail", f"schema v{v}, expected v{len(MIGRATIONS)}"
    return "ok", f"{cfg.db_path} (schema v{v})"


def _disk(cfg: Config):
    free_gb = shutil.disk_usage(cfg.data_dir).free / 1e9
    need = float(cfg.settings.get("min_free_disk_gb", 20))
    return ("ok" if free_gb >= need else "fail"), f"{free_gb:.0f} GB free (minimum {need:.0f})"


def _memory():
    # macOS: percentage of memory available before the system is under pressure.
    level = int(subprocess.run(["/usr/sbin/sysctl", "-n", "kern.memorystatus_level"],
                               capture_output=True, text=True, timeout=5).stdout.strip())
    return ("ok" if level >= 20 else "warn"), f"{level}% available"


def _key(provider: str, required: bool):
    def fn():
        _, source = secrets.lookup(provider)
        if source:
            return "ok", f"found in {source}"
        if provider == "anthropic":
            return ("warn" if required else "ok"), (
                "not in Keychain/env; the SDK will try an `ant auth login` profile" if required
                else "not needed in desktop mode")
        return ("fail" if required else "warn"), f"missing: run `orchestra secrets set {provider}`"
    return fn


def _caps(cfg: Config):
    return "ok", "; ".join(f"{p} {c} {limit:.2f} per project and day" for p in budget.CAPS
                           for c, limit, _ in [budget.cap(cfg, p)])


def _mcp_registered(cfg: Config):
    if not CLAUDE_DESKTOP_CONFIG.exists():
        return "warn", "Claude Desktop config not found"
    servers = json.loads(CLAUDE_DESKTOP_CONFIG.read_text()).get("mcpServers", {})
    if MCP_NAME not in servers:
        level = "warn" if cfg.mode == "desktop" else "ok"
        return level, "not registered: run `orchestra mcp-config --install`"
    return "ok", "registered in Claude Desktop"


def _online(provider: str, cfg: Config):
    def fn():
        if provider == "anthropic":
            from orchestra.integrations import claude_api
            return "ok", claude_api.check_online(cfg)
        from orchestra.integrations import deepseek_api
        return "ok", deepseek_api.check_online(cfg)
    return fn


def run(cfg: Config, online: bool = False) -> list[dict]:
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    checks = [
        _check("python", _python),
        _check("mode", lambda: ("ok", cfg.mode)),
        _check("database", lambda: _database(cfg)),
        _check("disk", lambda: _disk(cfg)),
        _check("spend caps", lambda: _caps(cfg)),
        _check("memory", _memory),
        _check("deepseek key", _key("deepseek", required=True)),
        _check("anthropic key", _key("anthropic", required=cfg.mode == "api")),
        _check("claude desktop mcp", lambda: _mcp_registered(cfg)),
    ]
    if online:
        checks.append(_check("deepseek online", _online("deepseek", cfg)))
        if cfg.mode == "api":
            checks.append(_check("anthropic online", _online("anthropic", cfg)))
    return checks


def healthy(checks: list[dict]) -> bool:
    return all(c["status"] != "fail" for c in checks)
