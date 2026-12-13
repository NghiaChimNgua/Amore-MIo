"""The local dashboard: what it shows, what it must not show, and that it can neither write nor be reached from
outside this Mac. All data is made up, in a temporary folder, and every request has a time limit."""

import base64
import hashlib
import http.client
import ipaddress
import os
import pty
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from orchestra import cli, config, dashboard, database, secrets
from orchestra.database import ReadOnlyStore, Store
from orchestra.integrations import claude_api, deepseek_api

CANARY = "CANARY<b>/Users/someone/secret.pdf"  # private, and HTML: it must not reach the page in any form
ORCHESTRA = str(Path(sys.prefix) / "bin" / "orchestra")


def content(store):
    """Every row and the schema. Not the bytes of the file, because SQLite may move rows without a change."""
    with store.connect() as c:
        return list(c.iterdump()) + [c.execute("PRAGMA user_version").fetchone()[0]]


def files(root):
    """Every file except SQLite's own helper files, which hold no change."""
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and not p.name.endswith(("-wal", "-shm"))}


@pytest.fixture
def filled(store):
    """One project with a completed, a held, a failed and a waiting task. Every free-text field holds the canary."""
    p = store.create_project(CANARY, CANARY)["id"]
    plan = store.create_plan(p, CANARY, [
        {"key": f"{CANARY}{n}", "title": CANARY, "instructions": CANARY, "context": CANARY, "depends_on": []}
        for n in range(4)], mode="desktop", request_sha256="feed" * 16, idempotency_key=CANARY)
    store.set_synthesis(plan, CANARY)
    tasks = [t["id"] for t in store.get_plan(plan)["tasks"]]
    for task, end in zip(tasks, ("COMPLETED", "ESCALATED", "FAILED")):
        for status in ("ASSIGNED", "RUNNING", *(("REVIEW",) if end != "FAILED" else ()), end):
            store.transition(task, status, assigned_to=CANARY, result={"summary": CANARY}, error=CANARY)
    with store.connect() as c:
        c.execute("UPDATE tasks SET lease_owner=?", (CANARY,))
        for number, state in enumerate(("sourced", "sourced", "unverified", "unsupported"), 1):
            c.execute("INSERT INTO findings (task_id, attempt, number, text, state) VALUES (?,1,?,?,?)",
                      (tasks[1], number, CANARY, state))
        c.execute("INSERT INTO evidence (task_id, attempt, number, claim, source, location, quote, source_type, state,"
                  " problem) VALUES (?,1,1,?,?,?,?,'unknown','unsupported',?)", (tasks[1], *[CANARY] * 5))
        c.execute("INSERT INTO documents (id, project_id, original_name, media_type, byte_size, sha256, local_path,"
                  " metadata, warnings) VALUES ('DOC-1',?,?,?,1,'feed',?,?,?)", (p, *[CANARY] * 5))
        c.execute("INSERT INTO document_units (document_id, unit_type, locator, content, extraction_method)"
                  " VALUES ('DOC-1',?,?,?,?)", [CANARY] * 4)
        for status in ("pending", "approved", "declined", "used"):
            c.execute("INSERT INTO document_previews (id, project_id, document_id, destination, parts, instructions,"
                      " max_cost_usd, binding_sha256, status) VALUES (?,?,'DOC-1','deepseek',?,?,0.25,'feed',?)",
                      (f"PRV-{status}", p, CANARY, CANARY, status))
    common = {"provider": "deepseek", "model": "deepseek-v4-pro", "mode": "desktop", "project_id": p,
              "task_id": tasks[0], "sent_bytes": 9, "sent_sha256": "feed" * 16, "reserved_usd": 0.5}
    store.log_call(**common, purpose="worker", status="ok", input_tokens=1234, output_tokens=56, cost_usd=0.0021,
                   latency_ms=9100, stop_reason="stop", request_id=CANARY)
    store.log_call(**common, purpose="worker", status="error", error=CANARY)
    store.audit("owner", "x", CANARY, {"path": CANARY})
    return {"project": p, "plan": plan, "completed": tasks[0], "held": tasks[1], "failed": tasks[2], "waiting": tasks[3]}


@pytest.fixture
def serve(cfg):
    """A running server. Returns a function that sends one request to it."""
    started = []

    def start():
        server = dashboard.server(cfg, 0)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        started.append((server, thread))

        def request(path="/", method="GET", host=None):
            c = http.client.HTTPConnection(*server.server_address, timeout=5)
            try:
                c.request(method, path, headers={"Host": host} if host else {})
                r = c.getresponse()
                return r.status, dict(r.getheaders()), r.read().decode()
            finally:
                c.close()
        request.port = server.server_address[1]
        request.address = server.server_address[0]
        return request
    yield start
    for server, thread in started:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def rows(html, title):
    """The cells of the table under a heading, as text."""
    section = re.search(rf"<h2[^>]*>{title}.*?</section>", html, re.S).group(0)
    return [re.findall(r"<td[^>]*>(.*?)</td>", r, re.S) for r in re.findall(r"<tr>(.*?)</tr>", section, re.S)[1:]]


# --- the store cannot write ------------------------------------------------------

def test_a_read_only_store_reads_the_same_rows_and_refuses_every_write(cfg, store, filled):
    before, ro = content(store), ReadOnlyStore(cfg.db_path)
    assert ro.list_projects() == store.list_projects() and ro.usage_summary() == store.usage_summary()
    for write in (lambda: ro.create_project("x"), lambda: ro.audit("user", "x"), lambda: ro.record_config({"a": "b"}),
                  lambda: ro.transition(filled["held"], "COMPLETED", result={}),
                  lambda: ro.claim_next("h:1", 60, 10, "w"), lambda: ro.finish_call(1, cost_usd=0)):
        with pytest.raises(database.sqlite3.OperationalError, match="readonly"):
            write()
    assert content(store) == before


def test_a_read_only_store_creates_nothing(tmp_path):
    with pytest.raises(ValueError, match="orchestra init"):
        ReadOnlyStore(tmp_path / "new" / "orchestra.db")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("version", [len(database.MIGRATIONS) - 1, len(database.MIGRATIONS) + 1])
def test_a_read_only_store_refuses_another_schema_and_does_not_upgrade_it(cfg, store, version):
    with store.connect() as c:
        c.execute(f"PRAGMA user_version={version}")
    with pytest.raises(ValueError, match=f"v{version}"):
        ReadOnlyStore(cfg.db_path)
    with database.sqlite3.connect(cfg.db_path) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == version


def test_a_read_only_store_opens_a_path_with_special_characters(tmp_path):
    path = tmp_path / "a b?mode=rwc#%41" / "orchestra.db"
    pid = Store(path).create_project("P")["id"]
    assert [p["id"] for p in ReadOnlyStore(path).list_projects()] == [pid]


# --- what the page shows ---------------------------------------------------------

def test_the_page_shows_what_waits_for_the_owner(cfg, filled):
    waiting = rows(dashboard.page(cfg), "Waiting for you")
    assert [(r[0], r[1], r[-1]) for r in waiting] == [
        ("Held result", filled["held"], f"<code>uv run orchestra review {filled['held']}</code>"),
        ("Document preview", "PRV-pending", "<code>uv run orchestra approve PRV-pending</code>")]


def test_the_page_shows_caps_tasks_projects_calls_and_usage(cfg, filled):
    html = dashboard.page(cfg)
    caps = {r[1]: r[2:] for r in rows(html, "Daily spend caps")}
    assert caps["deepseek"] == ["CNY", "20.00", "0.0143", "3.41", "16.58"]  # 0.0021 spent and 0.5 reserved, times 6.82
    assert caps["anthropic"] == ["USD", "10.00", "0.00", "0.00", "10.00"]
    assert rows(html, "Tasks by status") == [
        ["PENDING", "1"], ["COMPLETED", "1"], ["FAILED", "1"], ["ESCALATED", "1"]]
    [project] = rows(html, "Projects")
    assert project[:2] == [filled["project"], "active"] and project[3:] == ["1", "1", "4", "1", "1", "1", "1"]
    tasks = {r[0]: r for r in rows(html, "Latest tasks")}
    assert set(tasks) == {filled[k] for k in ("completed", "held", "failed", "waiting")}
    assert tasks[filled["held"]][1:5] == [filled["project"], filled["plan"], "ESCALATED", "1"]
    assert tasks[filled["held"]][-3:] == ["2", "1", "1"]
    assert tasks[filled["completed"]][-3:] == ["–"] * 3  # from before Phase 4: not checked, which is not "none found"
    failed_call, call = rows(html, "Latest cloud calls")
    assert call[1:] == ["deepseek", "deepseek-v4-pro", "worker", "ok", filled["completed"],
                        "1,234", "0", "56", "0.0021", "9.1 s"]
    assert failed_call[4] == "error" and failed_call[-2:] == ["unknown, at most 0.5000", "–"]
    [usage] = rows(html, "Usage since the start")
    assert usage[:5] == ["deepseek", "deepseek-v4-pro", "metered", "2", "1"]


def test_an_empty_database_gives_a_page(cfg, store):
    html = dashboard.page(cfg)
    assert "Nothing waits for you." in html and "<td" not in html


def test_each_list_has_a_limit(cfg, store, project):
    for _ in range(6):
        store.create_plan(project["id"], "g", [{"key": str(n), "title": "t", "instructions": "x", "context": "",
                                                "depends_on": []} for n in range(12)], mode="desktop", request_sha256="x")
    html = dashboard.page(cfg)
    assert len(rows(html, "Latest tasks")) == 50 and rows(html, "Tasks by status") == [["PENDING", "72"]]


def test_a_bad_cap_is_shown_in_its_row(cfg, root, filled):
    settings = root / "config/settings.yaml"
    settings.write_text(settings.read_text().replace("deepseek_project_day_limit_cny: 20.00",
                                                     "deepseek_project_day_limit_cny: none"))
    assert "deepseek_project_day_limit_cny in config/settings.yaml must be" in dashboard.page(config.load(root))


# --- what the page must not show -------------------------------------------------

def test_no_free_text_reaches_the_page(cfg, store, filled):
    html = dashboard.page(cfg)
    assert filled["held"] in html
    for word in ("CANARY", "someone", "secret.pdf", "feed", str(cfg.data_dir), "PRV-approved", "PRV-used"):
        assert word not in html


def test_stored_values_are_escaped(cfg, store, project):
    store.log_call(provider="<script>alert(1)</script>", model='"><img src=x>', mode="desktop", purpose="a&b",
                   sent_bytes=1, sent_sha256="x", status="ok")
    html = dashboard.page(cfg)
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html and "a&amp;b" in html
    assert "<script" not in html and "<img" not in html


def test_the_page_uses_no_key_no_provider_and_no_other_address(cfg, filled, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the dashboard must not do this")
    monkeypatch.setattr(secrets, "lookup", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    for adapter in (deepseek_api, claude_api):
        monkeypatch.setattr(adapter, "logged_call", forbidden)
    html = dashboard.page(cfg)
    assert not re.search(r"https?://|<script|<form|<button|<input|<link|<iframe|\son\w+=|src=|url\(|@import", html)


# --- the server ------------------------------------------------------------------

def test_the_server_listens_on_loopback_only_and_no_option_changes_it(cfg, store, serve, capsys):
    assert dashboard.HOST == "127.0.0.1" and ipaddress.ip_address(serve().address).is_loopback
    with pytest.raises(SystemExit):
        cli.main(["dashboard", "--host", "0.0.0.0"])
    assert "unrecognized arguments" in capsys.readouterr().err


def test_the_page_is_served_with_strict_headers(store, filled, serve):
    status, headers, html = serve()()
    assert status == 200 and filled["held"] in html
    assert headers["Content-Type"] == "text/html; charset=utf-8" and headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff" and headers["Referrer-Policy"] == "no-referrer"
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin" and "Access-Control-Allow-Origin" not in headers
    assert "Python" not in headers.get("Server", "")
    policy = headers["Content-Security-Policy"]
    style = re.search(r"<style>(.*?)</style>", html, re.S).group(1)
    assert base64.b64encode(hashlib.sha256(style.encode()).digest()).decode() in policy  # or no browser applies it
    for rule in ("default-src 'none'", "frame-ancestors 'none'", "form-action 'none'", "base-uri 'none'"):
        assert rule in policy
    assert "unsafe" not in policy and "script-src" not in policy


@pytest.mark.parametrize("host", ["evil.example", "evil.example:{port}", "127.0.0.1", "127.0.0.1:1", "0.0.0.0:{port}",
                                  "localhost.evil.example:{port}", "192.168.1.5:{port}"])
def test_a_request_under_another_name_gets_no_data(filled, serve, host):
    request = serve()
    status, _, body = request(host=host.format(port=request.port))
    assert status == 403 and not re.search(r"PRJ-|TASK-|PRV-", body)


def test_both_names_of_this_mac_work(filled, serve):
    request = serve()
    assert [request(host=f"{name}:{request.port}")[0] for name in ("127.0.0.1", "localhost")] == [200, 200]


@pytest.mark.parametrize("path", ["/index.html", "/?project=PRJ-1", "/storage/orchestra.db", "/../config/settings.yaml",
                                  "/%2e%2e/config/settings.yaml", "//evil.example/", "/favicon.ico", "*"])
def test_only_one_address_exists(filled, serve, path):
    status, _, body = serve()(path)
    assert status == 404 and not re.search(r"PRJ-|TASK-|mode:", body)


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
def test_only_reading_is_possible(store, filled, serve, method):
    before = content(store)
    status, _, body = serve()(method=method)
    assert status in (405, 501) and not re.search(r"PRJ-|TASK-", body)
    assert content(store) == before


def test_a_reload_shows_what_another_process_wrote(store, filled, serve):
    request = serve()
    assert filled["held"] in str(rows(request()[2], "Waiting for you"))
    store.transition(filled["held"], "CANCELLED", actor="owner")
    assert filled["held"] not in str(rows(request()[2], "Waiting for you"))


@pytest.mark.parametrize("damage", ["config", "database", "schema"])
def test_an_error_is_reported_without_details(cfg, root, store, filled, serve, caplog, damage):
    request = serve()
    if damage == "config":
        (root / "config/settings.yaml").write_text(f"mode: {CANARY}")
    elif damage == "database":
        cfg.db_path.write_bytes(CANARY.encode() * 1000)
    else:
        with store.connect() as c:
            c.execute("ALTER TABLE findings RENAME TO CANARY")
    status, headers, body = request()
    assert status == 503 and "Terminal" in body and headers["Cache-Control"] == "no-store"
    assert not re.search(rf"CANARY|Traceback|Error|{re.escape(str(root))}|findings", body)
    assert caplog.records  # the owner finds the reason in the Terminal window


# --- the command -----------------------------------------------------------------

def test_the_command_changes_no_file(root, store, filled, monkeypatch, capsys):
    before = files(root)

    def one_request(server):
        with pytest.MonkeyPatch.context() as m:
            m.setattr(dashboard.Handler, "timeout", 5)
            thread = threading.Thread(target=server.handle_request, daemon=True)
            thread.start()
            c = http.client.HTTPConnection(*server.server_address, timeout=5)
            c.request("GET", "/")
            assert c.getresponse().status == 200
            c.close()
            thread.join(timeout=5)
        raise KeyboardInterrupt  # what Ctrl-C does
    monkeypatch.setattr(dashboard.ThreadingHTTPServer, "serve_forever", one_request)
    assert cli.main(["dashboard", "--port", "0"]) == 130
    assert re.search(r"http://127\.0\.0\.1:\d+/", capsys.readouterr().out)
    assert files(root) == before  # no log file either


@pytest.mark.parametrize("terminal", [True, False])
def test_the_command_opens_the_browser_only_for_a_person_in_terminal(store, monkeypatch, capsys, terminal):
    opened = []

    def run(command, **kwargs):
        host, port = re.fullmatch(r"http://(.*):(\d+)/", command[1]).groups()
        http.client.HTTPConnection(host, int(port), timeout=5).connect()  # it already listens, so no error page
        opened.append(command)

    def stop(server):
        raise KeyboardInterrupt
    monkeypatch.setattr(cli.subprocess, "run", run)
    monkeypatch.setattr(dashboard.ThreadingHTTPServer, "serve_forever", stop)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: terminal)
    assert cli.main(["dashboard", "--port", "0"]) == 130
    url = re.search(r"http://\S+", capsys.readouterr().out).group(0)
    assert opened == ([["/usr/bin/open", url]] if terminal else [])


def test_the_command_stops_when_there_is_no_database(root, capsys):
    before = files(root)
    assert cli.main(["dashboard"]) == 1
    assert "orchestra init" in capsys.readouterr().err
    assert files(root) == before and not (root / "storage").exists()


def test_the_command_stops_when_the_port_is_in_use(store, serve, capsys):
    port = serve().port
    assert cli.main(["dashboard", "--port", str(port)]) == 1
    error = capsys.readouterr().err
    assert f"already running? Then open http://127.0.0.1:{port}/" in error and "--port" in error


@pytest.mark.parametrize("port", ["-1", "80", "65536", "x"])
def test_the_command_refuses_a_bad_port(store, port, capsys):
    with pytest.raises(SystemExit):
        cli.main(["dashboard", "--port", port])
    assert "--port" in capsys.readouterr().err


def test_the_real_command_in_its_own_process(root, store, filled):
    before = files(root)
    env = {"ORCHESTRA_ROOT": str(root), "PATH": os.environ["PATH"], "HOME": str(root)}
    process = subprocess.Popen([ORCHESTRA, "dashboard", "--port", "0"], env=env, text=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    watchdog = threading.Timer(30, process.kill)  # so that a command that hangs cannot hold the suite
    watchdog.start()
    try:
        port = int(re.search(r"http://127\.0\.0\.1:(\d+)/", process.stdout.readline()).group(1))
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("GET", "/")
        assert filled["held"] in c.getresponse().read().decode()
        c.close()
    finally:
        process.terminate()
        _, errors = process.communicate(timeout=10)
        watchdog.cancel()
    assert errors == "" and files(root) == before


# --- stopping it -----------------------------------------------------------------

QUIT = "To stop the dashboard, type q and press Return."


@pytest.mark.parametrize("typed, code", [(["q"], 0), ([" Q "], 0), (["", "quit", "q"], 0),
                                         ([KeyboardInterrupt], 130), ([EOFError], 130)])  # Control-C, Control-D
def test_q_stops_the_server_and_control_c_still_does(root, store, filled, monkeypatch, capsys, typed, code):
    before, rows_before, keys, address, limits = files(root), content(store), iter(typed), [], []
    create = dashboard.server

    def server(cfg, port):
        s = create(cfg, port)
        address.append(s.server_address)
        limits.append(threading.Timer(10, s.shutdown))  # so that a command that does not stop cannot hold the suite
        limits[0].start()
        return s

    def line():
        c = http.client.HTTPConnection(*address[0], timeout=5)
        c.request("GET", "/")
        assert c.getresponse().status == 200  # it serves until q, also after anything else that is typed
        c.close()
        key = next(keys)
        if isinstance(key, str):
            return key
        raise key
    monkeypatch.setattr(dashboard, "server", server)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", line)
    result = cli.main(["dashboard", "--port", "0"])
    limits[0].cancel()
    out = capsys.readouterr().out
    assert result == code and out.count(QUIT) == len(typed) and "Control-C also works" in out  # once at the start, and after a wrong line
    with pytest.raises(ConnectionRefusedError):
        http.client.HTTPConnection(*address[0], timeout=5).connect()
    assert next(keys, None) is None and files(root) == before and content(store) == rows_before


def test_typing_q_and_return_ends_the_real_command(root, store, filled):
    before, rows_before = files(root), content(store)
    env = {"ORCHESTRA_ROOT": str(root), "PATH": os.environ["PATH"], "HOME": str(root)}
    keyboard, terminal = pty.openpty()
    process = subprocess.Popen([ORCHESTRA, "dashboard", "--port", "0"], env=env, text=True, stdin=terminal,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)  # no terminal, so no browser opens
    watchdog = threading.Timer(30, process.kill)  # so that a command that hangs cannot hold the suite
    watchdog.start()
    try:
        start = [process.stdout.readline() for _ in range(3)]
        port = int(re.search(r"http://127\.0\.0\.1:(\d+)/", start[0]).group(1))
        assert QUIT in start[2]
        os.write(keyboard, b"x\r")  # the Return key sends \r
        assert QUIT in process.stdout.readline()
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("GET", "/")
        assert filled["held"] in c.getresponse().read().decode()
        c.close()
        os.write(keyboard, b"q\r")
        _, errors = process.communicate(timeout=10)
    finally:
        watchdog.cancel()
        process.kill()
        process.wait(timeout=10)
        os.close(keyboard)
        os.close(terminal)
    assert process.returncode == 0 and errors == ""
    with pytest.raises(ConnectionRefusedError):
        http.client.HTTPConnection("127.0.0.1", port, timeout=5).connect()
    assert files(root) == before and content(store) == rows_before


def test_without_a_keyboard_the_command_does_not_wait_for_q(store, monkeypatch, capsys):
    def stop(server):
        raise KeyboardInterrupt

    def no_input():
        raise AssertionError("there is no keyboard to read")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr("builtins.input", no_input)
    monkeypatch.setattr(dashboard.ThreadingHTTPServer, "serve_forever", stop)
    assert cli.main(["dashboard", "--port", "0"]) == 130
    out = capsys.readouterr().out
    assert QUIT not in out and "Control-C stops the dashboard." in out
