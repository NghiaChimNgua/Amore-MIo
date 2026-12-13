"""Worker pool: runs ready tasks in parallel, blocks tasks whose dependencies gave up,
takes back tasks from workers that died, and finishes checks that were interrupted.

Any number of processes may run an Orchestrator on the same database (the MCP
server, `orchestra work`, `orchestra run`). Claiming is atomic and the worker
limit is counted in the database, so the limit holds across all of them.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from orchestra import config, quality
from orchestra.agents import deepseek_worker
from orchestra.database import InvalidTransition, Store

log = logging.getLogger(__name__)
LEASE_MARGIN_S = 120  # beyond the request timeout before a silent worker counts as lost


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Orchestrator:
    def __init__(self, load_config: Callable[[], config.Config] = config.load):
        self._load = load_config
        self.host, self.pid = socket.gethostname(), os.getpid()
        self.owner = f"{self.host}:{self.pid}"
        self.slots = int(load_config().settings.get("cloud_workers", 3))
        self._pool = ThreadPoolExecutor(max_workers=self.slots, thread_name_prefix="orchestra-worker")
        self._inflight: set[str] = set()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()

    # --- one scheduling pass -----------------------------------------------

    def tick(self) -> None:
        cfg = self._load()
        store = Store(cfg.db_path)
        self._recover(cfg, store)
        self._finish_reviews(store)
        self._block_stranded(store)
        lease_s = int(cfg.settings.get("request_timeout_s", 1800)) + LEASE_MARGIN_S
        limit = int(cfg.settings.get("cloud_workers", 3))
        worker = f"deepseek:{cfg.role('worker')['model']}"
        while self.inflight() < self.slots:
            task_id = store.claim_next(self.owner, lease_s, limit, worker)
            if task_id is None:
                break
            with self._lock:
                self._inflight.add(task_id)
            self._pool.submit(self._run, cfg, store, task_id)

    def _run(self, cfg: config.Config, store: Store, task_id: str) -> None:
        try:
            deepseek_worker.run_task(cfg, store, task_id)
        except InvalidTransition as e:  # e.g. recovery or cancel changed the task meanwhile
            log.warning("task %s: %s", task_id, e)
        except Exception:
            log.exception("task %s crashed", task_id)
            try:
                deepseek_worker.retry_or_fail(cfg, store, task_id, "worker crashed; see orchestra.log",
                                              retryable=True)
            except InvalidTransition:
                pass
        finally:
            with self._lock:
                self._inflight.discard(task_id)
            self._wake.set()

    def _recover(self, cfg: config.Config, store: Store) -> None:
        """Take back tasks held by a process that exited, or whose lease ran out."""
        for t in store.held_tasks():
            host, _, pid = (t["lease_owner"] or "").rpartition(":")
            if t["lease_owner"] == self.owner and not t["expired"]:
                continue  # ours and still running
            dead = not t["lease_owner"] or (host == self.host and pid.isdigit() and not _pid_alive(int(pid)))
            if dead or t["expired"]:
                reason = "lease expired" if t["expired"] else f"worker process {t['lease_owner']} exited"
                try:
                    # the provider did not fail, our process did: re-queue without waiting
                    deepseek_worker.retry_or_fail(cfg, store, t["id"], f"worker lost: {reason}",
                                                  retryable=True, backoff=False)
                    log.warning("recovered %s (%s)", t["id"], reason)
                except InvalidTransition:
                    pass  # it finished in the meantime

    def _finish_reviews(self, store: Store) -> None:
        """Check results whose worker stopped after storing them. This needs no new call."""
        for t in store.list_tasks(status="REVIEW"):
            with self._lock:
                if t["id"] in self._inflight:
                    continue  # its worker is checking it now
            try:
                quality.review(store, t["id"])
            except InvalidTransition:
                pass  # another process finished it
            except Exception:  # for example a locked database: try again in the next pass, and let other tasks run
                log.exception("the review of %s did not finish", t["id"])

    def _block_stranded(self, store: Store) -> None:
        for t in store.stranded_tasks():
            outlook = "it waits for the owner's decision" if t["dep_status"] == "ESCALATED" else "it will not run"
            try:
                store.transition(t["id"], "BLOCKED", error=f"dependency {t['dep_id']} is {t['dep_status']}; {outlook}")
            except InvalidTransition:
                pass  # already handled through another dependency
        for task_id in store.released_tasks():
            try:
                store.transition(task_id, "PENDING")
            except InvalidTransition:
                pass  # cancelled, or released by another process

    # --- loops ---------------------------------------------------------------

    def inflight(self) -> int:
        with self._lock:
            return len(self._inflight)

    def wake(self) -> None:
        self._wake.set()

    def run_until_idle(self, plan_id: str | None = None, poll_s: float = 1.0) -> None:
        """Run until no task (of the plan, if given) is waiting or running. Used by the CLI."""
        store = Store(self._load().db_path)
        while True:
            self.tick()
            if self.inflight() == 0 and store.active_count(plan_id) == 0:
                return
            self._wake.wait(poll_s)
            self._wake.clear()

    def start_background(self, poll_s: float = 1.0) -> threading.Thread:
        """Keep scheduling until stop(). Used by the MCP server, so delegated work runs
        while Claude Desktop is open and resumes when it reopens."""
        def loop() -> None:
            while not self._stop.is_set():
                try:
                    self.tick()
                except Exception:
                    log.exception("scheduler pass failed")
                self._wake.wait(poll_s)
                self._wake.clear()
        thread = threading.Thread(target=loop, name="orchestra-scheduler", daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._pool.shutdown(wait=False, cancel_futures=True)
