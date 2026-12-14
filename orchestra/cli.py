"""`orchestra` command line: setup, health, mode switching, inspection."""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from orchestra import budget, config, dashboard, gate, health, quality, secrets
from orchestra.budget import BudgetError
from orchestra.database import InvalidTransition, NotFound, Store
from orchestra.gate import GateError
from orchestra.integrations.base import ModeError, ProviderError


def _store(cfg: config.Config) -> Store:
    return Store(cfg.db_path)


def _setup_logging(cfg: config.Config) -> None:
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=cfg.data_dir / "orchestra.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def _table(rows: list[dict], cols: list[str]) -> None:
    if not rows:
        print("(none)")
        return
    # Titles, goals and errors are untrusted: they must not run escape codes or add lines that look like rows.
    rows = [{c: _plain(r.get(c, "")).replace("\n", " ") for c in cols} for r in rows]
    widths = {c: min(60, max(len(c), *(len(r[c]) for r in rows))) for c in cols}
    print("  ".join(c.ljust(widths[c]) for c in cols))
    for r in rows:
        print("  ".join(r[c][:60].ljust(widths[c]) for c in cols))


def cmd_init(cfg, args):
    store = _store(cfg)
    sha = store.record_config(cfg.raw_files())
    store.audit("user", "init")
    print(f"data dir: {cfg.data_dir}\ndatabase: {cfg.db_path} (schema v{store.schema_version()})\n"
          f"config:   {sha[:12]}\nmode:     {cfg.mode}")
    print("\nNext: `orchestra secrets set deepseek`, then `orchestra health --online`.")


def cmd_health(cfg, args):
    checks = health.run(cfg, online=args.online)
    if args.json:
        print(json.dumps(checks, indent=2))
    else:
        for c in checks:
            print(f"[{c['status'].upper():4}] {c['check']:20} {c['detail']}")
    return 0 if health.healthy(checks) else 1


def cmd_mode(cfg, args):
    if not args.mode:
        print(cfg.mode)
        return
    config.set_mode(args.mode, cfg.root)
    _store(cfg).audit("user", "mode.set", detail={"from": cfg.mode, "to": args.mode})
    print(f"mode: {cfg.mode} -> {args.mode}")
    if args.mode == "api":
        print("Claude API calls are now billed per token. Check `orchestra secrets status`.")


def cmd_secrets(cfg, args):
    if args.action == "status":
        for p in secrets.ENV_VARS:
            print(f"{p:10} {secrets.lookup(p)[1] or 'missing'}")
        return
    print(f"Paste your {args.provider} API key at the prompt (input is hidden). It is saved to the macOS Keychain.")
    rc = secrets.store_interactive(args.provider)
    if rc == 0:
        _store(cfg).audit("user", "secret.set", args.provider)  # the key itself is never logged
        print("saved.")
    return rc


def cmd_mcp(cfg, args):
    from orchestra.integrations import claude_desktop_mcp
    claude_desktop_mcp.serve()


def cmd_mcp_config(cfg, args):
    entry = {"command": str(Path(sys.prefix) / "bin" / "orchestra"), "args": ["mcp"]}
    if not args.install:
        print(json.dumps({"mcpServers": {health.MCP_NAME: entry}}, indent=2))
        print(f"\nAdd this to {health.CLAUDE_DESKTOP_CONFIG}, or run `orchestra mcp-config --install`.",
              file=sys.stderr)
        return
    path = health.CLAUDE_DESKTOP_CONFIG
    data = json.loads(path.read_text()) if path.exists() else {}
    if path.exists():
        backup = path.with_name(f"{path.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(path, backup)
        print(f"backup: {backup}")
    data.setdefault("mcpServers", {})[health.MCP_NAME] = entry
    path.write_text(json.dumps(data, indent=2) + "\n")
    _store(cfg).audit("user", "mcp.install", str(path), entry)
    print(f"registered `{health.MCP_NAME}` in {path}. Quit and reopen Claude Desktop to load it.")


def cmd_ask(cfg, args):
    store = _store(cfg)
    if args.provider == "claude":
        from orchestra.integrations import claude_api
        r = claude_api.complete(cfg, store, args.prompt, purpose="ask", project_id=args.project)
    else:
        from orchestra.integrations import deepseek_api
        r = deepseek_api.complete(cfg, store, system="You are a precise, concise assistant.",
                                  prompt=args.prompt, purpose="ask", project_id=args.project)
    print(r.text)
    print(f"\n[{r.model} | stop={r.stop_reason} | in={r.input_tokens} cached={r.cache_read_tokens} "
          f"out={r.output_tokens} | est. ${r.cost_usd}]", file=sys.stderr)


def cmd_work(cfg, args):
    from orchestra.orchestrator import Orchestrator
    store = _store(cfg)
    print(f"{store.active_count()} tasks waiting or running; working until none are left (Ctrl-C to stop)...")
    Orchestrator().run_until_idle()
    print("idle.")


def cmd_run(cfg, args):
    from orchestra import conductor
    result = conductor.run(cfg, _store(cfg), args.project, args.goal, progress=lambda m: print(m, file=sys.stderr))
    print(f"{result['plan_id']}: {result['status_counts']}\nreport: {result['report_path']}")


def cmd_plan(cfg, args):
    from orchestra import planner
    store = _store(cfg)
    if args.id.startswith("PRJ-"):
        _table(store.list_plans(args.id), ["id", "goal", "tasks", "completed", "active", "created_at"])
        return
    view = planner.view(store.get_plan(args.id), results=False)
    print(f"{view['plan_id']}  settled={view['settled']}  {view['status_counts']}\ngoal: {view['goal']}\n")
    _table(view["tasks"], ["task_key", "id", "status", "attempts", "depends_on", "error"])


def cmd_cancel(cfg, args):
    from orchestra import planner
    print(json.dumps(planner.cancel(_store(cfg), args.plan_id, actor="user"), indent=2))


def cmd_projects(cfg, args):
    _table(_store(cfg).list_projects(), ["id", "name", "status", "created_at"])


def cmd_tasks(cfg, args):
    _table(_store(cfg).list_tasks(args.project, args.status),
           ["id", "title", "status", "attempts", "assigned_to", "error"])


def cmd_logs(cfg, args):
    store = _store(cfg)
    print("== audit log ==")
    _table(store.recent("audit_log", args.n), ["ts", "actor", "action", "target", "detail"])
    print("\n== cloud calls ==")
    _table(store.recent("api_calls", args.n),
           ["ts", "provider", "model", "purpose", "status", "sent_bytes", "input_tokens",
            "output_tokens", "cost_usd", "latency_ms", "error"])


def _plain(text: object) -> str:
    # Document text and file names are untrusted: escape codes and hidden characters are shown by number, never run.
    return "".join(ch if ch.isprintable() or ch == "\n" else f"<U+{ord(ch):04X}>" for ch in str(text))


def cmd_approve(cfg, args):
    # Both ends: with the output redirected, the owner would approve text that was never on the screen.
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ValueError("approval needs a person reading and typing in Terminal")
    store = _store(cfg)
    facts, text, code = gate.owner_view(cfg, store, args.preview_id)
    size = shutil.get_terminal_size()
    width, height = max(size.columns - 2, 20), max(size.lines - 2, 5)
    # Every row is marked, also the rest of a long line, so document text cannot pass for the preview below.
    rows = [("| " if i == 0 else ": ") + line[i:i + width]
            for line in _plain(text).split("\n") for i in range(0, max(len(line), 1), width)]
    print(f"== exact text to send, {len(rows)} rows ==\n"
          "| starts a line, : continues it, <U+....> is a hidden character")
    for start in range(0, len(rows), height):  # one screen at a time; the code comes only after the last row
        reply = input(f"-- {start} of {len(rows)} rows. Enter: go on, no: decline --").strip() if start else ""
        if reply.lower() == "no":
            print(gate.decide(cfg, store, args.preview_id, "no"))
            return
        if reply:
            raise ValueError("stopped before the end of the text. Nothing changed.")
        print("\n".join(rows[start:start + height]))
    if picture := facts.get("picture_file"):
        if subprocess.run(["/usr/bin/open", picture]).returncode:
            raise ValueError("the picture could not be opened, so it cannot be approved. Nothing changed.")
        reply = input("-- The exact picture to send is open in its own window. Enter: go on, no: decline --").strip()
        if reply.lower() == "no":
            print(gate.decide(cfg, store, args.preview_id, "no"))
            return
        if reply:
            raise ValueError("stopped at the picture. Nothing changed.")
    print("\n== preview ==")
    for name, value in facts.items():
        value = ", ".join(f"{k} {v}" for k, v in value.items()) if isinstance(value, dict) else value
        print(f"{name:20} " + _plain(", ".join(value) if isinstance(value, list) else value).replace("\n", " "))
    print(f"\nType {code} to approve exactly this request, or no to decline. Anything else changes nothing.")
    print(gate.decide(cfg, store, args.preview_id, input("> ")))


def cmd_review(cfg, args):
    store = _store(cfg)
    if not args.task_id:
        _table(store.list_tasks(status="ESCALATED"), ["id", "title", "error"])
        return
    r = quality.registry(store, args.task_id)
    result = store.get_task(args.task_id)["result"] or {}
    rows = [f"{r['task_id']}  {r['status']}  attempt {r['attempt']}", f"title: {r['title']}",
            f"error: {r['error'] or '-'}", f"summary: {result.get('summary', '-')}", ""]
    for f in r["findings"]:
        rows += [f"finding {f['number']} [{f['state']}] {f['text']}",
                 f"  evidence: {', '.join(map(str, f['evidence'])) or 'none'}"]
    for e in r["evidence"]:
        d = e["document"]
        origin = (f"{d['original_name']}, {d['locator']} ({d['id']}, SHA-256 {d['sha256'][:12]})" if d
                  else e["source_task_id"] or e["source"])
        rows += [f"evidence {e['number']} [{e['state']}] {e['source_type']}: {origin}", f"  claim: {e['claim']}",
                 f"  quote: {e['quote'] or '-'}", *([f"  problem: {e['problem']}"] if e["problem"] else []),
                 *(f"  warning: {w}" for w in (d["warnings"] if d else []))]
    for row in rows:  # a line break in an answer must not add a line that looks like the ones above
        print(_plain(row).replace("\n", " "))
    if r["status"] != "ESCALATED" or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return  # only a person in Terminal decides
    print("\nType accept (use it as it is; the states above stay), retry (a new paid DeepSeek call with the same"
          " request)\nor cancel (reject it). Anything else changes nothing.")
    typed = input("> ").strip().lower()
    if typed not in quality.DECISIONS:
        raise ValueError("no decision. Nothing changed.")
    print(quality.decide(store, args.task_id, typed)["status"])


def cmd_usage(cfg, args):
    store = _store(cfg)
    _table(store.usage_summary(args.project),
           ["provider", "model", "calls", "errors", "unfinished", "input_tokens", "output_tokens",
            "cache_read_tokens", "cost_usd", "reserved_usd", "billing"])
    print("\nCosts are estimates at the prices in config/models.yaml. 'unfinished' calls are in flight\n"
          "or were cut off by a crash. A call without a known cost is not in cost_usd: its maximum is in\n"
          "reserved_usd. 'non-metered' is text released to Claude Desktop, a subscription.")
    for provider, rule in (cfg.models.get("off_peak") or {}).items():
        hours, now = ", ".join(f"{a:02}:00-{b:02}:00" for a, b in rule["peak_hours_utc"]), budget.now()
        print(f"Peak hours of {provider}: {hours} UTC, Monday to Friday; outside them {rule['share']:.0%} of the listed\n"
              f"price. Now: {budget.share(cfg, provider, now, now):.0%}. Every call reserves its maximum at the full price.")
    print("\n== daily caps per project, today ==")
    caps = budget.overview(cfg, store, args.project)
    _table(caps, ["project", "provider", "currency", "cap", "spent", "reserved", "remaining"])
    for problem in dict.fromkeys(r["error"] for r in caps if "error" in r):
        print(f"error: {problem}")


def _port(text: str) -> int:
    port = int(text)
    if port and not 1024 <= port <= 65535:
        raise argparse.ArgumentTypeError("use 1024 to 65535, or 0 for any free port")
    return port


def cmd_dashboard(cfg, args):
    keyboard, to_quit = sys.stdin.isatty(), "To stop the dashboard, type q and press Return."
    with dashboard.server(cfg, args.port) as server:
        url = f"http://{dashboard.HOST}:{server.server_port}/"
        print(f"Read-only dashboard: {url}\nOnly this Mac can open it. Keep this window open.\n"
              + (f"{to_quit} Control-C also works." if keyboard else "Control-C stops the dashboard."), flush=True)
        if sys.stdout.isatty():  # a person, not a test or a script
            subprocess.run(["/usr/bin/open", url])  # if this fails, the address is still on the screen
        if not keyboard:
            server.serve_forever()
            return
        # shutdown() blocks forever in the thread that runs serve_forever(), so the server gets its own.
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            while input().strip().lower() != "q":
                print(to_quit, flush=True)
        finally:  # also after Control-C
            server.shutdown()
    print("The dashboard has stopped.")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="orchestra", description="AI Orchestra runtime")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create the data directory and database").set_defaults(fn=cmd_init)

    s = sub.add_parser("health", help="check the runtime")
    s.add_argument("--online", action="store_true", help="also ping providers (free endpoints)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_health)

    s = sub.add_parser("mode", help="show or set the conductor mode")
    s.add_argument("mode", nargs="?", choices=config.MODES)
    s.set_defaults(fn=cmd_mode)

    s = sub.add_parser("secrets", help="manage API keys in the macOS Keychain")
    s.add_argument("action", choices=["set", "status"])
    s.add_argument("provider", nargs="?", choices=list(secrets.ENV_VARS))
    s.set_defaults(fn=cmd_secrets)

    sub.add_parser("mcp", help="run the MCP server on stdio (Claude Desktop starts this)").set_defaults(fn=cmd_mcp)

    s = sub.add_parser("mcp-config", help="print or install the Claude Desktop MCP entry")
    s.add_argument("--install", action="store_true", help="add the entry to Claude Desktop's config (makes a backup)")
    s.set_defaults(fn=cmd_mcp_config)

    s = sub.add_parser("ask", help="send one prompt to a provider (billed; logged)")
    s.add_argument("prompt")
    s.add_argument("--provider", choices=["deepseek", "claude"], default="deepseek")
    s.add_argument("--project", help="project id that pays for the call; needed, because the daily caps are per project")
    s.set_defaults(fn=cmd_ask)

    sub.add_parser("work", help="run queued tasks until none are left").set_defaults(fn=cmd_work)

    s = sub.add_parser("run", help="api mode: Claude plans, workers run, Claude writes the report (billed)")
    s.add_argument("goal")
    s.add_argument("--project", required=True, help="project id (see `orchestra projects`)")
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("plan", help="show a plan (PLAN-...) or list a project's plans (PRJ-...)")
    s.add_argument("id")
    s.set_defaults(fn=cmd_plan)

    s = sub.add_parser("approve", help="read the exact text of one document preview (PRV-...), then approve or decline")
    s.add_argument("preview_id")
    s.set_defaults(fn=cmd_approve)

    s = sub.add_parser("review", help="list the results that the quality gate holds, or show one task and decide")
    s.add_argument("task_id", nargs="?")
    s.set_defaults(fn=cmd_review)

    s = sub.add_parser("cancel", help="cancel a plan's tasks that have not started")
    s.add_argument("plan_id")
    s.set_defaults(fn=cmd_cancel)

    sub.add_parser("projects", help="list projects").set_defaults(fn=cmd_projects)
    s = sub.add_parser("tasks", help="list tasks")
    s.add_argument("project", nargs="?")
    s.add_argument("--status")
    s.set_defaults(fn=cmd_tasks)

    s = sub.add_parser("logs", help="recent audit entries and cloud calls")
    s.add_argument("-n", type=int, default=20)
    s.set_defaults(fn=cmd_logs)

    s = sub.add_parser("usage", help="token and cost totals per model, and today's spend caps")
    s.add_argument("--project")
    s.set_defaults(fn=cmd_usage)

    s = sub.add_parser("dashboard", help="open a read-only status page in the browser, on this Mac only, until you type q")
    s.add_argument("--port", type=_port, default=dashboard.PORT, help="default: %(default)s")
    s.set_defaults(fn=cmd_dashboard)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "secrets" and args.action == "set" and not args.provider:
        print("error: name a provider: orchestra secrets set deepseek|anthropic", file=sys.stderr)
        return 2
    try:
        cfg = config.load()
        if args.cmd != "dashboard":  # it changes no file; its errors go to Terminal
            _setup_logging(cfg)
        return args.fn(cfg, args) or 0
    except (BudgetError, config.ConfigError, GateError, ModeError, ProviderError, ValueError, NotFound, InvalidTransition) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):  # Ctrl-C or Ctrl-D at a prompt
        return 130


if __name__ == "__main__":
    sys.exit(main())
