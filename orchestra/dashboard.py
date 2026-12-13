"""Local dashboard: one read-only page on this Mac's loopback address (PHASE6_PLAN.md).

The page shows ids, states, counts, times, models and costs. Names, titles, goals, answers, error texts and document
text are not loaded for it: every query here names its columns. Decisions stay in Terminal.
"""

from __future__ import annotations

import base64
import hashlib
import logging
from datetime import datetime
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from orchestra import budget, config
from orchestra.database import ACTIVE, STATUSES, ReadOnlyStore

log = logging.getLogger(__name__)
HOST = "127.0.0.1"  # not a setting: the page has no login, so it must never listen on a network address
PORT = 8765
ROWS, CALLS = 50, 20

STYLE = """
:root { color-scheme: light dark }
body { font: 15px/1.5 system-ui, sans-serif; max-width: 92rem; margin: 0 auto; padding: 1.5rem }
h1 { font-size: 1.5rem; margin: 0 }
h2 { font-size: 1.15rem; margin: 2rem 0 0 }
p { margin: .25rem 0 }
div { overflow-x: auto }
table { border-collapse: collapse; margin: .5rem 0 }
th, td { padding: .3rem 1.25rem .3rem 0; text-align: left; white-space: nowrap; border-bottom: 1px solid #8886 }
.n { text-align: right; font-variant-numeric: tabular-nums }
code { font: .9em ui-monospace, monospace }
"""
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
                               f"style-src 'sha256-{base64.b64encode(hashlib.sha256(STYLE.encode()).digest()).decode()}'",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


# --- the page --------------------------------------------------------------------

class _Command(str):
    """Text to type in Terminal."""


def _number(value: int | float) -> str:
    return f"{value:,}" if isinstance(value, int) else f"{value:,.2f}" if abs(value) >= 1 or not value else f"{value:.4f}"


def _cell(value: object) -> str:
    if isinstance(value, (int, float)):
        return f'<td class="n">{_number(value)}</td>'
    text = escape("–" if value is None else str(value))
    return f"<td><code>{text}</code></td>" if isinstance(value, _Command) else f"<td>{text}</td>"


def _section(title: str, note: str, columns: list[str], rows: list[list], empty: str = "None.") -> str:
    if not rows:
        return f"<section><h2>{title}</h2><p>{empty}</p></section>"
    head = "".join(f'<th scope="col"{' class="n"' if any(isinstance(r[i], (int, float)) for r in rows) else ""}>{c}</th>'
                   for i, c in enumerate(columns))
    body = "".join(f"<tr>{''.join(map(_cell, r))}</tr>\n" for r in rows)
    return (f'<section><h2>{title}</h2><p>{note}</p><div role="region" aria-label="{title}" tabindex="0"><table>\n'
            f"<tr>{head}</tr>\n{body}</table></div></section>")


def _local(ts: str) -> str:
    return datetime.fromisoformat(ts).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _cost(call: dict) -> float | str:
    if call["billing"] == "non-metered":
        return "not billed per call"
    if call["cost_usd"] is not None:
        return call["cost_usd"]
    return "unknown" if call["reserved_usd"] is None else f"unknown, at most {_number(call['reserved_usd'])}"


def page(cfg: config.Config) -> str:
    store = ReadOnlyStore(cfg.db_path)
    with store.connect() as c:
        def read(sql: str, *args) -> list[dict]:
            return [dict(r) for r in c.execute(sql, args)]

        held = read("SELECT id, project_id, updated_at AS since FROM tasks WHERE status='ESCALATED'"
                    " ORDER BY updated_at DESC, id LIMIT ?", ROWS)
        previews = read("SELECT id, project_id, created_at AS since FROM document_previews WHERE status='pending'"
                        " ORDER BY created_at DESC, id LIMIT ?", ROWS)
        counts = {r["status"]: r["n"] for r in read("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")}
        projects = read(
            "SELECT p.id, p.status, p.created_at,"
            " (SELECT COUNT(*) FROM plans WHERE project_id=p.id) AS plans,"
            " (SELECT COUNT(*) FROM documents WHERE project_id=p.id) AS documents, COUNT(t.id) AS tasks,"
            " COUNT(*) FILTER (WHERE t.status='COMPLETED') AS completed,"
            f" COUNT(*) FILTER (WHERE t.status IN ({','.join('?' * len(ACTIVE))})) AS active,"
            " COUNT(*) FILTER (WHERE t.status='ESCALATED') AS held, COUNT(*) FILTER (WHERE t.status='FAILED') AS failed"
            " FROM projects p LEFT JOIN tasks t ON t.project_id=p.id GROUP BY p.id ORDER BY p.created_at DESC, p.id"
            " LIMIT ?", *ACTIVE, ROWS)
        tasks = read(
            "SELECT t.id, t.project_id, t.plan_id, t.status, t.attempts, t.updated_at,"
            " SUM(f.state='sourced') AS sourced, SUM(f.state='unverified') AS unverified,"  # NULL without findings
            " SUM(f.state='unsupported') AS unsupported"
            " FROM tasks t LEFT JOIN findings f ON f.task_id=t.id AND f.attempt=t.attempts"
            " GROUP BY t.id ORDER BY t.updated_at DESC, t.id LIMIT ?", ROWS)
        calls = read("SELECT ts, provider, model, purpose, status, task_id, input_tokens, cache_read_tokens,"
                     " output_tokens, cost_usd, reserved_usd, billing, latency_ms FROM api_calls ORDER BY id DESC LIMIT ?",
                     CALLS)

    sections = [
        _section("Waiting for you", f"Decide in Terminal. The newest {ROWS} of each kind. A preview can be out of date;"
                 " the command says so.", ["What", "Id", "Project", "Since", "In Terminal"],
                 [[what, r["id"], r["project_id"], _local(r["since"]), _Command(f"uv run orchestra {command} {r['id']}")]
                  for what, command, found in (("Held result", "review", held), ("Document preview", "approve", previews))
                  for r in found], empty="Nothing waits for you."),
        _section("Daily spend caps", "Projects with a billable call today. Estimates at list prices, not the provider's"
                 " bill.", ["Project", "Provider", "Currency", "Cap", "Spent", "Reserved", "Left"],
                 [[r["project"], r["provider"], *([r["error"], *[None] * 4] if "error" in r else
                                                  (r[k] for k in ("currency", "cap", "spent", "reserved", "remaining")))]
                  for r in budget.overview(cfg, store)], empty="No billable call today."),
        _section("Tasks by status", "All projects.", ["Status", "Tasks"],
                 [[s, counts[s]] for s in STATUSES if s in counts]),
        _section("Projects", f"The newest {ROWS}.", ["Id", "Status", "Created", "Plans", "Documents", "Tasks",
                                                     "Completed", "Waiting or running", "Held", "Failed"],
                 [[r["id"], r["status"], _local(r["created_at"]),
                   *(r[k] for k in ("plans", "documents", "tasks", "completed", "active", "held", "failed"))]
                  for r in projects]),
        _section("Latest tasks", f"The {ROWS} that changed last, with the findings of their last attempt. Sourced means"
                 " that the quote exists, not that the finding is true. A dash: no finding was checked.",
                 ["Id", "Project", "Plan", "Status", "Attempts", "Changed", "Sourced", "Unverified", "Unsupported"],
                 [[r["id"], r["project_id"], r["plan_id"], r["status"], r["attempts"], _local(r["updated_at"]),
                   r["sourced"], r["unverified"], r["unsupported"]] for r in tasks]),
        _section("Latest cloud calls", f"The last {CALLS}. Costs in USD, estimated at list prices.",
                 ["Started", "Provider", "Model", "Purpose", "Status", "Task", "Input tokens", "Cached", "Output",
                  "Cost", "Duration"],
                 [[_local(r["ts"]), r["provider"], r["model"], r["purpose"], r["status"], r["task_id"],
                   r["input_tokens"], r["cache_read_tokens"], r["output_tokens"], _cost(r),
                   None if r["latency_ms"] is None else f"{r['latency_ms'] / 1000:.1f} s"] for r in calls]),
        _section("Usage since the start", "Costs in USD, estimated at list prices. Reserved: the most that calls without"
                 " a known cost can have cost.",
                 ["Provider", "Model", "Billing", "Calls", "Errors", "Unfinished", "Input tokens", "Cached", "Output",
                  "Cost", "Reserved"],
                 [[r[k] for k in ("provider", "model", "billing", "calls", "errors", "unfinished", "input_tokens",
                                  "cache_read_tokens", "output_tokens", "cost_usd", "reserved_usd")]
                  for r in store.usage_summary()]),
    ]
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI Orchestra</title><style>{STYLE}</style></head><body><main>
<h1>AI Orchestra</h1>
<p>Read only. Mode {escape(cfg.mode)}, schema v{store.schema_version()}. Read at {datetime.now():%Y-%m-%d %H:%M:%S}, \
this Mac's time. Reload the page to update it.</p>
<p>Names, titles, answers and document text are not shown. <code>uv run orchestra projects</code> lists the names.</p>
{"\n".join(sections)}
</main></body></html>
"""


# --- the server ------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    timeout = 10  # seconds, so that a silent connection does not hold its thread
    server_version, sys_version = "orchestra", ""

    def do_GET(self) -> None:
        # A website can point its own name to 127.0.0.1 and then read the answer. Its name is in the Host header.
        if self.headers.get("Host") not in self.server.hosts:
            return self._reply(403, "Open the address that the orchestra dashboard command printed.")
        if self.path != "/":
            return self._reply(404, "Not found. The dashboard has one page: /")
        try:
            html = page(config.load(self.server.root))  # read again each time, like the MCP server does
        except Exception:
            log.exception("the dashboard page failed")  # can hold a path or a stored value, so not for the page
            return self._reply(503, "The page could not be read. The reason is in the Terminal window that runs the"
                                    " dashboard. Reload the page to try again.")
        self._reply(200, html, "text/html")

    def _reply(self, status: int, text: str, kind: str = "text/plain") -> None:
        body = text.encode()
        self.send_response(status)
        for name, value in {"Content-Type": f"{kind}; charset=utf-8", "Content-Length": str(len(body)), **HEADERS}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass  # no line per request


def server(cfg: config.Config, port: int) -> ThreadingHTTPServer:
    """A server on the loopback address that is ready to serve. Port 0 takes any free port."""
    ReadOnlyStore(cfg.db_path)  # a missing or different database stops the command now
    try:
        s = ThreadingHTTPServer((HOST, port), Handler)
    except OSError as e:
        raise ValueError(f"cannot listen on {HOST}:{port}: {e.strerror}. Is the dashboard already running? Then open"
                         f" http://{HOST}:{port}/ in a browser. If not, choose another port with --port.") from None
    s.root, s.hosts = cfg.root, {f"{name}:{s.server_port}" for name in (HOST, "localhost")}
    return s
