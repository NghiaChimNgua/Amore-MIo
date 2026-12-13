"""SQLite persistence: the single source of truth for project state.

One connection per operation, so the MCP server (threads), the CLI and the
dashboard (separate processes) can share the database safely. WAL mode lets
readers run while one writer commits.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

STATUSES = ("PENDING", "ASSIGNED", "RUNNING", "REVIEW", "COMPLETED",
            "BLOCKED", "FAILED", "ESCALATED", "CANCELLED")

# Allowed task status changes. COMPLETED and CANCELLED are final.
# An automatic retry goes from ASSIGNED/RUNNING straight back to PENDING, so a task
# resting in FAILED has given up. ESCALATED -> PENDING is the owner's retry. BLOCKED -> PENDING happens when the
# dependencies can complete after all. No result becomes COMPLETED without passing REVIEW (orchestra/quality.py).
TRANSITIONS: dict[str, set[str]] = {
    "PENDING": {"ASSIGNED", "BLOCKED", "CANCELLED"},
    "ASSIGNED": {"RUNNING", "PENDING", "FAILED", "CANCELLED"},
    "RUNNING": {"PENDING", "REVIEW", "FAILED", "BLOCKED", "ESCALATED", "CANCELLED"},
    "REVIEW": {"COMPLETED", "ESCALATED"},
    "BLOCKED": {"PENDING", "CANCELLED"},
    "FAILED": {"PENDING", "CANCELLED"},
    "ESCALATED": {"PENDING", "COMPLETED", "CANCELLED"},
    "COMPLETED": set(),
    "CANCELLED": set(),
}

_NOW = "(strftime('%Y-%m-%dT%H:%M:%fZ','now'))"
_LATER = "strftime('%Y-%m-%dT%H:%M:%fZ','now', ?)"  # bind a modifier such as '+30 seconds'
ACTIVE = ("PENDING", "ASSIGNED", "RUNNING", "REVIEW")  # a plan is settled when none of its tasks is in these
_STATUS_CHECK = ",".join(f"'{s}'" for s in STATUSES)

# Append only: never edit a migration that has shipped, add a new one.
MIGRATIONS = [
    f"""
    CREATE TABLE projects (
        id          TEXT PRIMARY KEY,
        name        TEXT NOT NULL UNIQUE,
        description TEXT NOT NULL DEFAULT '',
        status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','archived')),
        created_at  TEXT NOT NULL DEFAULT {_NOW},
        updated_at  TEXT NOT NULL DEFAULT {_NOW}
    );
    CREATE TABLE tasks (
        id              TEXT PRIMARY KEY,
        project_id      TEXT NOT NULL REFERENCES projects(id),
        parent_id       TEXT REFERENCES tasks(id),
        title           TEXT NOT NULL,
        instructions    TEXT NOT NULL,
        context         TEXT NOT NULL DEFAULT '',
        status          TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ({_STATUS_CHECK})),
        created_by_mode TEXT NOT NULL CHECK (created_by_mode IN ('desktop','api')),
        assigned_to     TEXT,
        attempts        INTEGER NOT NULL DEFAULT 0,
        result          TEXT,
        error           TEXT,
        idempotency_key TEXT UNIQUE,
        created_at      TEXT NOT NULL DEFAULT {_NOW},
        updated_at      TEXT NOT NULL DEFAULT {_NOW}
    );
    CREATE INDEX tasks_project ON tasks(project_id, status);
    CREATE TABLE api_calls (
        id                 INTEGER PRIMARY KEY,
        ts                 TEXT NOT NULL DEFAULT {_NOW},
        provider           TEXT NOT NULL,
        model              TEXT NOT NULL,
        mode               TEXT NOT NULL,
        purpose            TEXT NOT NULL,
        project_id         TEXT,
        task_id            TEXT,
        sent_bytes         INTEGER NOT NULL,
        sent_sha256        TEXT NOT NULL,
        input_tokens       INTEGER NOT NULL DEFAULT 0,
        output_tokens      INTEGER NOT NULL DEFAULT 0,
        cache_read_tokens  INTEGER NOT NULL DEFAULT 0,
        cache_write_tokens INTEGER NOT NULL DEFAULT 0,
        reasoning_tokens   INTEGER NOT NULL DEFAULT 0,
        cost_usd           REAL,
        latency_ms         INTEGER,
        status             TEXT NOT NULL CHECK (status IN ('ok','error')),
        stop_reason        TEXT,
        request_id         TEXT,
        error              TEXT
    );
    CREATE INDEX api_calls_project ON api_calls(project_id);
    CREATE TABLE audit_log (
        id     INTEGER PRIMARY KEY,
        ts     TEXT NOT NULL DEFAULT {_NOW},
        actor  TEXT NOT NULL,
        action TEXT NOT NULL,
        target TEXT,
        detail TEXT
    );
    CREATE TABLE config_versions (
        sha256     TEXT PRIMARY KEY,
        files      TEXT NOT NULL,
        first_seen TEXT NOT NULL DEFAULT {_NOW}
    );
    """,
    # 2: plans, task dependencies, retry backoff, worker leases
    f"""
    CREATE TABLE plans (
        id              TEXT PRIMARY KEY,
        project_id      TEXT NOT NULL REFERENCES projects(id),
        goal            TEXT NOT NULL,
        created_by_mode TEXT NOT NULL CHECK (created_by_mode IN ('desktop','api')),
        request_sha256  TEXT NOT NULL,
        idempotency_key TEXT UNIQUE,
        synthesis       TEXT,
        created_at      TEXT NOT NULL DEFAULT {_NOW},
        updated_at      TEXT NOT NULL DEFAULT {_NOW}
    );
    ALTER TABLE tasks ADD COLUMN plan_id TEXT REFERENCES plans(id);
    ALTER TABLE tasks ADD COLUMN task_key TEXT;
    ALTER TABLE tasks ADD COLUMN not_before TEXT;
    ALTER TABLE tasks ADD COLUMN lease_owner TEXT;
    ALTER TABLE tasks ADD COLUMN lease_until TEXT;
    CREATE UNIQUE INDEX tasks_plan_key ON tasks(plan_id, task_key);
    CREATE TABLE task_deps (
        task_id    TEXT NOT NULL REFERENCES tasks(id),
        depends_on TEXT NOT NULL REFERENCES tasks(id),
        PRIMARY KEY (task_id, depends_on)
    );
    CREATE INDEX task_deps_dep ON task_deps(depends_on);
    """,
    # 3: a cloud call is recorded as 'started' before it is sent, so a crash mid-call leaves a row.
    # SQLite cannot change a CHECK constraint in place, so the table is rebuilt with its rows.
    f"""
    CREATE TABLE api_calls_v3 (
        id                 INTEGER PRIMARY KEY,
        ts                 TEXT NOT NULL DEFAULT {_NOW},
        provider           TEXT NOT NULL,
        model              TEXT NOT NULL,
        mode               TEXT NOT NULL,
        purpose            TEXT NOT NULL,
        project_id         TEXT,
        task_id            TEXT,
        sent_bytes         INTEGER NOT NULL,
        sent_sha256        TEXT NOT NULL,
        input_tokens       INTEGER NOT NULL DEFAULT 0,
        output_tokens      INTEGER NOT NULL DEFAULT 0,
        cache_read_tokens  INTEGER NOT NULL DEFAULT 0,
        cache_write_tokens INTEGER NOT NULL DEFAULT 0,
        reasoning_tokens   INTEGER NOT NULL DEFAULT 0,
        cost_usd           REAL,
        latency_ms         INTEGER,
        status             TEXT NOT NULL CHECK (status IN ('started','ok','error')),
        stop_reason        TEXT,
        request_id         TEXT,
        error              TEXT
    );
    INSERT INTO api_calls_v3 (id, ts, provider, model, mode, purpose, project_id, task_id, sent_bytes, sent_sha256, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, reasoning_tokens, cost_usd, latency_ms, status, stop_reason, request_id, error) SELECT id, ts, provider, model, mode, purpose, project_id, task_id, sent_bytes, sent_sha256, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, reasoning_tokens, cost_usd, latency_ms, status, stop_reason, request_id, error FROM api_calls;
    DROP TABLE api_calls;
    ALTER TABLE api_calls_v3 RENAME TO api_calls;
    CREATE INDEX api_calls_project ON api_calls(project_id);
    """,
    # 4: local document originals and source-addressable extracted units (ids keep reading order).
    f"""
    CREATE TABLE documents (
        id            TEXT PRIMARY KEY,
        project_id    TEXT NOT NULL REFERENCES projects(id),
        original_name TEXT NOT NULL,
        media_type    TEXT NOT NULL,
        byte_size     INTEGER NOT NULL CHECK (byte_size >= 0),
        sha256        TEXT NOT NULL,
        local_path    TEXT NOT NULL,
        metadata      TEXT NOT NULL DEFAULT '{{}}',
        warnings      TEXT NOT NULL DEFAULT '[]',
        ingested_at   TEXT NOT NULL DEFAULT {_NOW},
        UNIQUE(project_id, sha256)
    );
    CREATE INDEX documents_project ON documents(project_id, ingested_at);
    CREATE TABLE document_units (
        id                INTEGER PRIMARY KEY,
        document_id       TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
        unit_type         TEXT NOT NULL,
        locator           TEXT NOT NULL,
        content           TEXT NOT NULL,
        extraction_method TEXT NOT NULL,
        confidence        REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
        warnings          TEXT NOT NULL DEFAULT '[]',
        UNIQUE(document_id, locator, unit_type)
    );
    """,
    # 5: one row per document request the owner is asked to approve (orchestra/gate.py).
    f"""
    CREATE TABLE document_previews (
        id             TEXT PRIMARY KEY,
        project_id     TEXT NOT NULL REFERENCES projects(id),
        document_id    TEXT NOT NULL REFERENCES documents(id),
        destination    TEXT NOT NULL CHECK (destination IN ('deepseek','claude-desktop')),
        parts          TEXT NOT NULL,
        instructions   TEXT NOT NULL,
        max_cost_usd   REAL NOT NULL CHECK (max_cost_usd > 0),
        binding_sha256 TEXT NOT NULL,
        status         TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','declined','used')),
        created_at     TEXT NOT NULL DEFAULT {_NOW}
    );
    """,
    # 6: what a call may cost at most, held until its real cost is known (orchestra/budget.py), and whether it is
    # billed per call at all. Claude Desktop is a subscription, so a release to it is 'non-metered'.
    """
    ALTER TABLE api_calls ADD COLUMN reserved_usd REAL;
    ALTER TABLE api_calls ADD COLUMN billing TEXT NOT NULL DEFAULT 'metered'
        CHECK (billing IN ('metered','non-metered'));
    """,
    # 7: the Evidence Registry (orchestra/quality.py): findings, their evidence, and the source of each piece.
    # claim, source, location and quote are the worker's words; the other columns are what the check found.
    f"""
    CREATE TABLE findings (
        id      INTEGER PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES tasks(id),
        attempt INTEGER NOT NULL,
        number  INTEGER NOT NULL,
        text    TEXT NOT NULL,
        state   TEXT NOT NULL CHECK (state IN ('sourced','unverified','unsupported')),
        UNIQUE(task_id, attempt, number)
    );
    CREATE TABLE evidence (
        id             INTEGER PRIMARY KEY,
        task_id        TEXT NOT NULL REFERENCES tasks(id),
        attempt        INTEGER NOT NULL,
        number         INTEGER NOT NULL,
        claim          TEXT NOT NULL,
        source         TEXT NOT NULL,
        location       TEXT NOT NULL,
        quote          TEXT NOT NULL,
        source_type    TEXT NOT NULL CHECK (source_type IN ('document','task','context','model knowledge','unknown')),
        unit_id        INTEGER REFERENCES document_units(id),
        source_task_id TEXT REFERENCES tasks(id),
        state          TEXT NOT NULL CHECK (state IN ('sourced','unverified','unsupported')),
        problem        TEXT,
        recorded_at    TEXT NOT NULL DEFAULT {_NOW},
        UNIQUE(task_id, attempt, number)
    );
    CREATE TABLE finding_evidence (
        finding_id  INTEGER NOT NULL REFERENCES findings(id),
        evidence_id INTEGER NOT NULL REFERENCES evidence(id),
        PRIMARY KEY (finding_id, evidence_id)
    );
    """,
]


def _enable_wal(conn: sqlite3.Connection, wait_s: float = 30) -> None:
    """Switch the file to WAL mode. On a new file this needs an exclusive lock, and SQLite
    neither waits for it nor always raises: it may return the old mode instead. Retry until
    the file reports 'wal'. An existing WAL file returns 'wal' at once."""
    deadline = time.monotonic() + wait_s
    while True:
        try:
            if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() == "wal":
                return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) and "busy" not in str(e):
                raise
        if time.monotonic() >= deadline:
            raise sqlite3.OperationalError(f"could not switch {conn} to WAL mode within {wait_s} s")
        time.sleep(0.02)


class NotFound(Exception):
    pass


class InvalidTransition(Exception):
    pass


def _row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    if d.get("result"):
        d["result"] = json.loads(d["result"])
    return d


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.migrate()

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = self._open()
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:  # commit on success, roll back on error
                yield conn
        finally:
            conn.close()

    def migrate(self) -> None:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)  # explicit transactions below
        try:
            _enable_wal(conn)
            if conn.execute("PRAGMA user_version").fetchone()[0] >= len(MIGRATIONS):
                return
            # The write lock is taken before the version is read again, so two processes
            # starting together cannot both apply the same migration.
            conn.execute("BEGIN IMMEDIATE")
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                for n, sql in enumerate(MIGRATIONS[version:], start=version + 1):
                    for statement in sql.split(";"):  # migrations hold plain DDL, no ';' inside statements
                        if statement.strip():
                            conn.execute(statement)
                    conn.execute(f"PRAGMA user_version={n}")
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def schema_version(self) -> int:
        with self.connect() as c:
            return c.execute("PRAGMA user_version").fetchone()[0]

    def quick_check(self) -> str:
        with self.connect() as c:
            return c.execute("PRAGMA quick_check").fetchone()[0]

    # --- audit -------------------------------------------------------------

    def audit(self, actor: str, action: str, target: str | None = None,
              detail: dict | None = None, conn: sqlite3.Connection | None = None) -> None:
        sql = "INSERT INTO audit_log (actor, action, target, detail) VALUES (?,?,?,?)"
        args = (actor, action, target, json.dumps(detail, sort_keys=True) if detail else None)
        if conn is not None:
            conn.execute(sql, args)
        else:
            with self.connect() as c:
                c.execute(sql, args)

    def record_config(self, files: dict[str, str]) -> str:
        """Store each distinct configuration once; return its fingerprint."""
        blob = json.dumps(files, sort_keys=True)
        sha = hashlib.sha256(blob.encode()).hexdigest()
        with self.connect() as c:
            cur = c.execute("INSERT OR IGNORE INTO config_versions (sha256, files) VALUES (?,?)", (sha, blob))
            if cur.rowcount:
                self.audit("runtime", "config.new_version", sha[:12], conn=c)
        return sha

    # --- projects ----------------------------------------------------------

    def create_project(self, name: str, description: str = "", actor: str = "user") -> dict:
        name = name.strip()
        if not name:
            raise ValueError("project name is empty")
        pid = f"PRJ-{uuid.uuid4().hex[:8]}"
        with self.connect() as c:
            try:
                c.execute("INSERT INTO projects (id, name, description) VALUES (?,?,?)", (pid, name, description))
            except sqlite3.IntegrityError:
                raise ValueError(f"a project named {name!r} already exists") from None
            self.audit(actor, "project.create", pid, {"name": name}, conn=c)
        return self.get_project(pid)

    def get_project(self, project_id: str) -> dict:
        with self.connect() as c:
            r = c.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if r is None:
            raise NotFound(f"project {project_id} not found")
        return dict(r)

    def list_projects(self) -> list[dict]:
        with self.connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM projects ORDER BY created_at DESC")]

    # --- tasks -------------------------------------------------------------

    def create_task(self, project_id: str, title: str, instructions: str, *, mode: str,
                    context: str = "", parent_id: str | None = None,
                    idempotency_key: str | None = None, actor: str = "conductor") -> dict:
        self.get_project(project_id)
        tid = f"TASK-{uuid.uuid4().hex[:8]}"
        with self.connect() as c:
            c.execute(
                "INSERT INTO tasks (id, project_id, parent_id, title, instructions, context,"
                " created_by_mode, idempotency_key) VALUES (?,?,?,?,?,?,?,?)",
                (tid, project_id, parent_id, title, instructions, context, mode, idempotency_key),
            )
            self.audit(actor, "task.create", tid, {"project": project_id, "title": title}, conn=c)
        return self.get_task(tid)

    def get_task(self, task_id: str) -> dict:
        with self.connect() as c:
            r = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if r is None:
            raise NotFound(f"task {task_id} not found")
        return _row(r)

    def find_task_by_key(self, idempotency_key: str) -> dict | None:
        with self.connect() as c:
            return _row(c.execute("SELECT * FROM tasks WHERE idempotency_key=?", (idempotency_key,)).fetchone())

    def list_tasks(self, project_id: str | None = None, status: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM tasks WHERE 1=1", []
        if project_id:
            sql, args = sql + " AND project_id=?", args + [project_id]
        if status:
            sql, args = sql + " AND status=?", args + [status]
        with self.connect() as c:
            return [_row(r) for r in c.execute(sql + " ORDER BY created_at", args)]

    def transition(self, task_id: str, new: str, *, assigned_to: str | None = None,
                   result: dict | None = None, error: str | None = None,
                   retry_in_s: int | None = None, actor: str = "runtime",
                   also: Callable[[sqlite3.Connection], None] | None = None) -> dict:
        """Change a task's status. `also` runs in the same transaction, so both happen or neither."""
        if new not in STATUSES:
            raise InvalidTransition(f"unknown status {new!r}")
        if new in ("REVIEW", "COMPLETED") and result is None:
            raise InvalidTransition(f"a task cannot be {new} without a result")
        old = self.get_task(task_id)["status"]
        if new not in TRANSITIONS[old]:
            raise InvalidTransition(f"{task_id}: {old} -> {new} is not allowed")
        with self.connect() as c:
            held = new in ("ASSIGNED", "RUNNING")  # the worker lease only lives while a worker holds the task
            cur = c.execute(
                f"UPDATE tasks SET status=?, updated_at={_NOW},"
                " assigned_to=COALESCE(?, assigned_to),"
                " attempts=attempts + (? = 'RUNNING'),"
                " result=COALESCE(?, result), error=?,"
                f" not_before=CASE WHEN ? IS NULL THEN NULL ELSE {_LATER} END,"
                " lease_owner=CASE WHEN ? THEN lease_owner END,"
                " lease_until=CASE WHEN ? THEN lease_until END"
                " WHERE id=? AND status=?",  # status guard: a concurrent change makes this a no-op
                (new, assigned_to, new, json.dumps(result) if result is not None else None, error,
                 retry_in_s, f"+{retry_in_s or 0} seconds", held, held, task_id, old),
            )
            if cur.rowcount != 1:
                raise InvalidTransition(f"{task_id}: status changed concurrently, expected {old}")
            self.audit(actor, "task.status", task_id,
                       {"from": old, "to": new, "error": error, "retry_in_s": retry_in_s}, conn=c)
            if also:
                also(c)
        return self.get_task(task_id)

    # --- plans -------------------------------------------------------------

    def create_plan(self, project_id: str, goal: str, tasks: list[dict], *, mode: str,
                    request_sha256: str, idempotency_key: str | None = None,
                    actor: str = "conductor") -> str:
        """Store a validated plan, its tasks and their dependencies in one transaction."""
        self.get_project(project_id)
        plan_id = f"PLAN-{uuid.uuid4().hex[:8]}"
        ids = {t["key"]: f"TASK-{uuid.uuid4().hex[:8]}" for t in tasks}
        with self.connect() as c:
            c.execute("INSERT INTO plans (id, project_id, goal, created_by_mode, request_sha256, idempotency_key)"
                      " VALUES (?,?,?,?,?,?)", (plan_id, project_id, goal, mode, request_sha256, idempotency_key))
            for t in tasks:
                c.execute("INSERT INTO tasks (id, project_id, plan_id, task_key, title, instructions, context,"
                          " created_by_mode) VALUES (?,?,?,?,?,?,?,?)",
                          (ids[t["key"]], project_id, plan_id, t["key"], t["title"], t["instructions"],
                           t["context"], mode))
            c.executemany("INSERT INTO task_deps (task_id, depends_on) VALUES (?,?)",
                          [(ids[t["key"]], ids[d]) for t in tasks for d in t["depends_on"]])
            self.audit(actor, "plan.create", plan_id, {"project": project_id, "tasks": len(tasks)}, conn=c)
        return plan_id

    def get_plan(self, plan_id: str) -> dict:
        with self.connect() as c:
            plan = c.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
            if plan is None:
                raise NotFound(f"plan {plan_id} not found")
            tasks = [_row(r) for r in c.execute("SELECT * FROM tasks WHERE plan_id=? ORDER BY created_at, task_key",
                                                (plan_id,))]
            deps = c.execute("SELECT d.task_id, p.task_key FROM task_deps d JOIN tasks p ON p.id=d.depends_on"
                             " JOIN tasks t ON t.id=d.task_id WHERE t.plan_id=?", (plan_id,)).fetchall()
            states = c.execute("SELECT f.task_id, f.state FROM findings f JOIN tasks t ON t.id=f.task_id"
                               " AND t.attempts=f.attempt WHERE t.plan_id=? ORDER BY f.number", (plan_id,)).fetchall()
        for t in tasks:
            t["finding_states"] = [state for tid, state in states if tid == t["id"]]  # in the order of its findings
            t["depends_on"] = sorted(k for tid, k in deps if tid == t["id"])
        return dict(plan) | {"tasks": tasks}

    def find_plan_by_key(self, idempotency_key: str) -> dict | None:
        with self.connect() as c:
            r = c.execute("SELECT id FROM plans WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        return self.get_plan(r["id"]) if r else None

    def list_plans(self, project_id: str) -> list[dict]:
        with self.connect() as c:
            return [dict(r) for r in c.execute(
                "SELECT p.id, p.goal, p.created_at, COUNT(t.id) AS tasks,"
                " SUM(t.status='COMPLETED') AS completed,"
                " SUM(t.status IN ('PENDING','ASSIGNED','RUNNING','REVIEW')) AS active"
                " FROM plans p LEFT JOIN tasks t ON t.plan_id=p.id WHERE p.project_id=?"
                " GROUP BY p.id ORDER BY p.created_at DESC", (project_id,))]

    def set_synthesis(self, plan_id: str, text: str) -> None:
        with self.connect() as c:
            c.execute(f"UPDATE plans SET synthesis=?, updated_at={_NOW} WHERE id=?", (text, plan_id))
            self.audit("conductor:api", "plan.synthesis", plan_id, conn=c)

    def dependency_results(self, task_id: str) -> list[dict]:
        with self.connect() as c:
            return [_row(r) for r in c.execute(
                "SELECT p.* FROM task_deps d JOIN tasks p ON p.id=d.depends_on WHERE d.task_id=? ORDER BY p.task_key",
                (task_id,))]

    # --- worker pool -------------------------------------------------------

    def claim_next(self, owner: str, lease_s: int, limit: int, assigned_to: str) -> str | None:
        """Atomically take the oldest ready task: PENDING, past its retry delay, every
        dependency COMPLETED, and fewer than `limit` tasks held across all processes."""
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")  # count and claim under one write lock
            busy = c.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('ASSIGNED','RUNNING')").fetchone()[0]
            if busy >= limit:
                return None
            row = c.execute(
                "SELECT t.id FROM tasks t WHERE t.status='PENDING'"
                f" AND (t.not_before IS NULL OR t.not_before <= {_NOW})"
                " AND NOT EXISTS (SELECT 1 FROM task_deps d JOIN tasks p ON p.id=d.depends_on"
                "                 WHERE d.task_id=t.id AND p.status != 'COMPLETED')"
                " ORDER BY t.created_at, t.task_key LIMIT 1").fetchone()
            if row is None:
                return None
            c.execute(f"UPDATE tasks SET status='ASSIGNED', assigned_to=?, lease_owner=?, lease_until={_LATER},"
                      f" updated_at={_NOW} WHERE id=?", (assigned_to, owner, f"+{lease_s} seconds", row["id"]))
            self.audit("runtime", "task.status", row["id"], {"from": "PENDING", "to": "ASSIGNED", "owner": owner},
                       conn=c)
            return row["id"]

    def held_tasks(self) -> list[dict]:
        """Tasks a worker holds, with `expired` set when the lease has run out."""
        with self.connect() as c:
            return [dict(r) for r in c.execute(
                "SELECT id, status, lease_owner, COALESCE(lease_until < " + _NOW + ", 1) AS expired"
                " FROM tasks WHERE status IN ('ASSIGNED','RUNNING')")]

    def stranded_tasks(self) -> list[dict]:
        """PENDING tasks that cannot run: a dependency gave up, was cancelled, is blocked or is held."""
        with self.connect() as c:
            return [dict(r) for r in c.execute(
                "SELECT t.id, p.id AS dep_id, p.status AS dep_status FROM tasks t"
                " JOIN task_deps d ON d.task_id=t.id JOIN tasks p ON p.id=d.depends_on"
                " WHERE t.status='PENDING' AND p.status IN ('FAILED','CANCELLED','BLOCKED','ESCALATED')")]

    def released_tasks(self) -> list[str]:
        """BLOCKED tasks that never ran and whose dependencies can all complete again, because the owner accepted
        or repeated a held result. A task that ran and reported 'blocked' is not one of them."""
        with self.connect() as c:
            return [r["id"] for r in c.execute(
                "SELECT t.id FROM tasks t WHERE t.status='BLOCKED' AND t.attempts=0"
                " AND EXISTS (SELECT 1 FROM task_deps d WHERE d.task_id=t.id)"
                " AND NOT EXISTS (SELECT 1 FROM task_deps d JOIN tasks p ON p.id=d.depends_on WHERE d.task_id=t.id"
                "                 AND p.status IN ('FAILED','CANCELLED','BLOCKED','ESCALATED'))")]

    def active_count(self, plan_id: str | None = None) -> int:
        marks = ",".join("?" * len(ACTIVE))
        sql, args = f"SELECT COUNT(*) FROM tasks WHERE status IN ({marks})", list(ACTIVE)
        if plan_id:
            sql, args = sql + " AND plan_id=?", args + [plan_id]
        with self.connect() as c:
            return c.execute(sql, args).fetchone()[0]

    # --- cloud calls -------------------------------------------------------

    def log_call(self, check: Callable[[sqlite3.Connection, dict], None] | None = None, **fields) -> int:
        """Record a call. `check` runs first, under the write lock, and refuses the call by raising."""
        cols = ", ".join(fields)
        marks = ", ".join("?" * len(fields))
        with self.connect() as c:
            if check:
                c.execute("BEGIN IMMEDIATE")  # two calls at once cannot both use the last of a limit
                check(c, fields)
            return c.execute(f"INSERT INTO api_calls ({cols}) VALUES ({marks})", tuple(fields.values())).lastrowid

    def finish_call(self, call_id: int, **fields) -> None:
        sets = ", ".join(f"{k}=?" for k in fields)
        with self.connect() as c:
            c.execute(f"UPDATE api_calls SET {sets} WHERE id=?", (*fields.values(), call_id))

    def recent(self, table: str, n: int = 20) -> list[dict]:
        if table not in ("api_calls", "audit_log"):
            raise ValueError(table)
        with self.connect() as c:
            return [dict(r) for r in c.execute(f"SELECT * FROM {table} ORDER BY id DESC LIMIT ?", (n,))]

    def usage_summary(self, project_id: str | None = None) -> list[dict]:
        where, args = ("WHERE project_id=?", (project_id,)) if project_id else ("", ())
        with self.connect() as c:
            return [dict(r) for r in c.execute(
                "SELECT provider, model, billing, COUNT(*) AS calls, SUM(status='error') AS errors,"
                " SUM(status='started') AS unfinished,"
                " SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,"
                " SUM(cache_read_tokens) AS cache_read_tokens, ROUND(SUM(cost_usd), 4) AS cost_usd,"
                " ROUND(TOTAL(reserved_usd) FILTER (WHERE cost_usd IS NULL), 4) AS reserved_usd"
                f" FROM api_calls {where} GROUP BY provider, model, billing ORDER BY cost_usd DESC", args)]


class ReadOnlyStore(Store):
    """The same queries on connections that cannot write. It never creates or upgrades a database."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.migrate()

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)

    def migrate(self) -> None:
        """Refuse a database that does not fit this version, instead of changing it."""
        if not self.path.is_file():
            raise ValueError("there is no database yet. Run `orchestra init` first.")
        if (version := self.schema_version()) != len(MIGRATIONS):
            raise ValueError(f"the database has schema v{version}, and this program needs v{len(MIGRATIONS)}."
                             " Nothing was changed.")
