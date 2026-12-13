"""Evidence Registry and quality gate. Documents are synthetic and DeepSeek is a mock: nothing leaves this machine."""

import json
import re
import sqlite3
import unicodedata

import httpx
import pytest
from mcp.client.client import Client

from orchestra import cli, database, gate, planner, quality
from orchestra.database import InvalidTransition, Store
from orchestra.integrations import claude_desktop_mcp, deepseek_api
from orchestra.orchestrator import Orchestrator

CONTEXT = "context from the conductor"
MODEL = "model knowledge"
UNITS = [
    ("page_text", "page:1", "Payment is due within\n45 days. Late payment costs 1.5% per month.", "pypdf", None, "[]"),
    ("page_text", "page:2", "CANARY annex: the penalty is 9,999 USD.", "pypdf", None, "[]"),
    ("ocr_region", "page:3/region:1", json.dumps({"text": "Total 1,234", "bounding_box": [0.1, 0.2, 0.3, 0.4]}),
     "vision", 0.5, '["Low OCR confidence; check this text against the original."]'),
]


def ev(source, quote="", location="", supports=(1,)):
    return {"supports": list(supports), "claim": "CANARY claim", "source": source, "location": location, "quote": quote}


def answer(findings, evidence, **other):
    return {"status": "completed", "summary": "s", "findings": findings, "evidence": evidence, "methodology": [],
            "assumptions": [], "limitations": [], "risk_signals": [], "confidence": 0.5,
            "recommended_next_steps": []} | other


@pytest.fixture
def deepseek(root, monkeypatch):  # after root, which clears the API keys
    """A mock DeepSeek. `answers` maps a task title to its answer, or to a list of answers for its attempts."""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-dummy")

    class Provider:
        requests, answers = [], {}

        def handle(self, request):
            prompt = json.loads(request.content)["messages"][1]["content"]
            self.requests.append(prompt)
            reply = self.answers[re.search(r"Title: (.*)", prompt).group(1)]
            reply = reply.pop(0) if isinstance(reply, list) else reply
            return httpx.Response(200, json={
                "id": "r", "model": "deepseek-v4-pro", "usage": {"prompt_tokens": 10, "completion_tokens": 20},
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(reply)}}]})
    p = Provider()
    p.requests, p.answers = [], {}
    monkeypatch.setattr(deepseek_api, "_http", lambda c: httpx.Client(
        base_url=c.provider("deepseek")["base_url"], transport=httpx.MockTransport(p.handle)))
    return p


def work(cfg, passes=1):
    for _ in range(passes):  # each pass waits for its workers, so this ends even if a plan never settles
        o = Orchestrator(lambda: cfg)
        o.tick()
        o._pool.shutdown(wait=True)


@pytest.fixture
def run(cfg, store, project, deepseek):
    """Run a plan. Each task is key=(context, depends_on, answer). Returns its tasks by key."""
    def go(**tasks):
        deepseek.answers = {key: reply for key, (_, _, reply) in tasks.items()}
        plan = planner.submit(cfg, store, project["id"], "goal", [
            {"key": key, "title": key, "instructions": "x", "context": context, "depends_on": deps}
            for key, (context, deps, _) in tasks.items()])
        work(cfg, passes=len(tasks) + 1)
        return {t["task_key"]: t for t in store.get_plan(plan["plan_id"])["tasks"]}
    return go


@pytest.fixture
def run_document(cfg, store, project, deepseek):
    """Run an approved document task on pages 1 and 3."""
    with store.connect() as c:
        c.execute("INSERT INTO documents (id, project_id, original_name, media_type, byte_size, sha256, local_path)"
                  " VALUES ('DOC-1',?,'synthetic.pdf','application/pdf',1,?,'x')", (project["id"], "a" * 64))
        c.executemany("INSERT INTO document_units (document_id, unit_type, locator, content, extraction_method,"
                      " confidence, warnings) VALUES ('DOC-1',?,?,?,?,?,?)", UNITS)

    def go(reply):
        deepseek.answers = {"Document DOC-1": reply}
        p = gate.preview(cfg, store, "DOC-1", "deepseek", ["page:1", "page:3"], "Summarise")
        gate.decide(cfg, store, p["preview_id"], gate.owner_view(cfg, store, p["preview_id"])[2])
        plan = gate.queue(cfg, store, p["preview_id"])
        work(cfg)
        return store.get_plan(plan["plan_id"])["tasks"][0]
    return go


def states(store, task):
    r = quality.registry(store, task["id"])
    return [f["state"] for f in r["findings"]], [e["state"] for e in r["evidence"]]


# --- where a finding comes from --------------------------------------------------

def test_a_document_finding_leads_to_the_file_and_the_exact_part(store, run_document, deepseek):
    task = run_document(answer(["Payment term: 45 days", "The total is 1,234"], [
        ev(CONTEXT, "Payment is due within 45 days.", "[page:1]"), ev("Document DOC-1", "Total 1,234", "page:3", [2])]))
    assert task["status"] == "COMPLETED" and task["finding_states"] == ["sourced", "sourced"]
    r = quality.registry(store, task["id"])
    assert [(f["text"], f["evidence"]) for f in r["findings"]] == [
        ("Payment term: 45 days", [1]), ("The total is 1,234", [2])]
    first, second = (e["document"] for e in r["evidence"])
    assert (first["id"], first["original_name"], first["sha256"], first["locator"], first["extraction_method"]) == (
        "DOC-1", "synthetic.pdf", "a" * 64, "page:1", "pypdf")
    assert second["locator"] == "page:3/region:1" and second["confidence"] == 0.5 and "Low OCR" in second["warnings"][0]
    assert len(deepseek.requests) == 1  # the check itself calls no provider


def test_a_part_outside_the_approved_request_is_no_evidence(store, run_document):
    task = run_document(answer(["Penalty"], [ev(CONTEXT, "the penalty is 9,999 USD", "page:2")]))
    assert task["status"] == "ESCALATED"
    assert task["error"] == "held for the owner: evidence 1 names a part the task was not given"
    assert quality.registry(store, task["id"])["evidence"][0]["document"] is None


def test_an_answer_cannot_write_its_own_provenance(store, run_document):
    forged = ev(MODEL) | {"unit_id": 2, "source_task_id": "TASK-x", "state": "sourced", "source_type": "document"}
    task = run_document(answer(["f"], [forged]))
    assert task["status"] == "COMPLETED" and task["finding_states"] == ["unverified"]
    [e] = quality.registry(store, task["id"])["evidence"]
    assert (e["state"], e["source_type"], e["document"], e["source_task_id"]) == ("unverified", MODEL, None, None)


def test_another_document_is_no_source(store, run_document):
    task = run_document(answer(["f"], [ev("Document DOC-2", "Total 1,234", "page:3")]))
    assert task["error"] == "held for the owner: evidence 1 names a source the task was not given"


def test_a_range_is_not_a_minus_sign(run):
    tasks = run(a=("From 2020-2025, about 3-5 years", [], answer(["f"], [ev(CONTEXT, "2025"), ev(CONTEXT, "5 years")])))
    assert tasks["a"]["status"] == "COMPLETED"


def test_context_and_spacing_and_vietnamese_accents(store, run):
    text = "Công ty Vận tải\nbiển đạt 1.234 tỷ đồng."
    quote = unicodedata.normalize("NFD", "Vận tải  biển đạt 1.234 tỷ")
    task = run(a=(text, [], answer(["f"], [ev(CONTEXT, quote)])))["a"]
    assert task["status"] == "COMPLETED" and states(store, task) == (["sourced"], ["sourced"])


def test_model_knowledge_passes_but_stays_labelled(store, run):
    task = run(a=("", [], answer(["f", "g"], [ev(MODEL, supports=[1, 2])])))["a"]
    assert task["status"] == "COMPLETED" and task["finding_states"] == ["unverified", "unverified"]


LOSS, PROFIT = "Route 4 lost 12,000 USD in May.", "Route 4 was profitable in May."


def test_a_finding_of_an_earlier_task_is_no_source(store, run):
    """The quote is genuine and the finding says the opposite. Nothing compares the two, so the finding must not pass on
    as a source. It holds nothing either: the tasks after it still run."""
    tasks = run(
        a=(LOSS, [], answer([PROFIT], [ev(CONTEXT, LOSS)])),
        b=("", ["a"], answer(["No action is needed"], [ev("result of earlier task a: a", PROFIT)])),
        c=("", ["b"], answer(["Keep route 4"], [ev("task b", PROFIT), ev("task b", "No action is needed")])))
    assert [(t["status"], t["error"]) for t in tasks.values()] == [("COMPLETED", None)] * 3
    assert states(store, tasks["a"]) == (["sourced"], ["sourced"])
    assert states(store, tasks["b"]) == (["unverified"], ["unverified"])
    assert states(store, tasks["c"]) == (["unverified"], ["unverified", "unverified"])
    assert quality.registry(store, tasks["b"]["id"])["evidence"][0]["source_task_id"] == tasks["a"]["id"]


def test_a_verified_quote_stays_sourced_through_later_tasks(store, run):
    tasks = run(
        a=(LOSS, [], answer([PROFIT, "Demand: 60 t"], [ev(CONTEXT, LOSS), ev(MODEL, supports=[2])])),
        b=("", ["a"], answer(["A loss", "From the memory of a"], [
            ev("task a", LOSS), ev("task a", "Demand: 60 t", supports=[2])])),
        c=("", ["b"], answer(["Still a loss"], [ev("task b", "lost 12,000 USD")])))
    assert states(store, tasks["b"]) == (["sourced", "unverified"], ["sourced", "unverified"])
    assert states(store, tasks["c"]) == (["sourced"], ["sourced"])


def test_a_quote_that_is_not_in_an_earlier_result_is_held(run):
    tasks = run(a=(LOSS, [], answer([PROFIT], [ev(CONTEXT, LOSS)])), b=("", ["a"], answer(["f"], [ev("task a", "Route 5")])))
    assert tasks["b"]["error"] == "held for the owner: evidence 1 has a quote that is not in its source"


def test_records_from_before_phase_4_1_stay_readable_but_do_not_pass_on(store, run, capsys):
    """Then a quote of an earlier finding was recorded as sourced. The record stays as it is, and is no proof now."""
    tasks = run(
        a=(LOSS, [], answer([PROFIT], [ev(CONTEXT, LOSS)])),
        b=("", ["a"], answer(["No action is needed"], [ev("task a", PROFIT)])),
        c=("", ["b"], answer(["Keep route 4"], [ev("task b", PROFIT)])))
    b = tasks["b"]["id"]
    with store.connect() as c:
        for table in ("findings", "evidence"):
            c.execute(f"UPDATE {table} SET state='sourced' WHERE task_id=?", (b,))
    old = quality.registry(store, b)
    assert states(store, tasks["b"]) == (["sourced"], ["sourced"])
    assert (old["findings"][0]["text"], old["evidence"][0]["quote"]) == ("No action is needed", PROFIT)
    assert store.get_plan(tasks["b"]["plan_id"])["tasks"][1]["finding_states"] == ["sourced"]
    assert cli.main(["review", b]) == 0 and f"quote: {PROFIT}" in capsys.readouterr().out
    findings, evidence, problems = quality.check(store, store.get_task(tasks["c"]["id"]))
    assert (findings[0]["state"], evidence[0]["state"], problems) == ("unverified", "unverified", [])


# --- what is held ----------------------------------------------------------------

@pytest.mark.parametrize("findings,evidence,problem", [
    ([], [ev(MODEL, supports=[])], "the result has no findings"),
    (["f", "g"], [ev(MODEL)], "finding 2 has no evidence"),
    (["f"], [ev("IEA World Energy Outlook", "x")], "evidence 1 names a source the task was not given"),
    (["f"], [ev("task b", "x")], "evidence 1 names a source the task was not given"),
    (["f"], [ev(CONTEXT, " ")], "evidence 1 has no quote"),
    (["f"], [ev(CONTEXT, "Output was 54 t.")], "evidence 1 has a quote that is not in its source"),
    (["f"], [ev(CONTEXT, "234")], "evidence 1 has a quote that is not in its source"),
    (["f"], [ev(CONTEXT, "1,23")], "evidence 1 has a quote that is not in its source"),
    (["f"], [ev(CONTEXT, "6% on the year")], "evidence 1 has a quote that is not in its source"),
    (["f"], [ev(CONTEXT, "Output was 45 t."), ev(CONTEXT, "CANARY")], "evidence 2 has a quote that is not in its source"),
])
def test_unsupported_results_are_held(store, run, deepseek, findings, evidence, problem):
    task = run(a=("Output was 45 t. Cost 1,234 USD. Profit: -6% on the year.", [], answer(findings, evidence)))["a"]
    assert task["status"] == "ESCALATED" and task["error"] == f"held for the owner: {problem}"
    assert task["result"]["findings"] == findings  # kept for the owner
    assert len(deepseek.requests) == 1  # held, not repeated: a new attempt costs money
    assert "CANARY" not in json.dumps([r["detail"] for r in store.recent("audit_log", 100)])


def test_a_held_result_does_not_reach_dependents_and_the_plan_settles(store, run, deepseek):
    tasks = run(a=("", [], answer(["f"], [])), b=("", ["a"], {}), c=("", ["b"], {}))
    assert {k: t["status"] for k, t in tasks.items()} == {"a": "ESCALATED", "b": "BLOCKED", "c": "BLOCKED"}
    assert len(deepseek.requests) == 1
    assert planner.view(store.get_plan(tasks["a"]["plan_id"]))["settled"]


# --- the owner decides -----------------------------------------------------------

def test_accept_releases_dependents_and_does_not_change_the_states(cfg, store, run, deepseek):
    ok = answer(["g"], [ev("task a", "No termination clause")])
    tasks = run(a=("", [], answer(["No termination clause"], [])), b=("", ["a"], ok),
                c=("", ["b"], answer(["h"], [ev(MODEL)])))
    quality.decide(store, tasks["a"]["id"], "accept")
    work(cfg, passes=4)
    done = {t["task_key"]: t for t in store.get_plan(tasks["a"]["plan_id"])["tasks"]}
    assert [done[k]["status"] for k in "abc"] == ["COMPLETED"] * 3
    assert done["a"]["finding_states"] == ["unsupported"] and done["a"]["error"] is None
    assert done["b"]["finding_states"] == ["unverified"]  # accepted is not the same as sourced
    assert [r["actor"] for r in store.recent("audit_log", 100)
            if r["target"] == done["a"]["id"]].count("owner") == 1


def test_retry_runs_again_and_keeps_both_attempts(cfg, store, run, deepseek):
    tasks = run(a=("", [], [answer(["f"], []), answer(["f2"], [ev(MODEL)])]), b=("", ["a"], answer(["g"], [ev(MODEL)])))
    quality.decide(store, tasks["a"]["id"], "retry")
    waiting = planner.view(store.get_plan(tasks["a"]["plan_id"]))["tasks"][0]
    assert waiting["status"] == "PENDING" and "result" not in waiting  # not shown without its states
    work(cfg, passes=3)
    done = {t["task_key"]: t for t in store.get_plan(tasks["a"]["plan_id"])["tasks"]}
    assert [done[k]["status"] for k in "ab"] == ["COMPLETED"] * 2 and done["a"]["attempts"] == 2
    with store.connect() as c:
        rows = c.execute("SELECT attempt, text, state FROM findings WHERE task_id=? ORDER BY attempt", (done["a"]["id"],))
        assert [tuple(r) for r in rows] == [(1, "f", "unsupported"), (2, "f2", "unverified")]


def test_cancel_keeps_dependents_blocked(cfg, store, run, deepseek):
    tasks = run(a=("", [], answer(["f"], [])), b=("", ["a"], {}))
    quality.decide(store, tasks["a"]["id"], "cancel")
    work(cfg, passes=2)
    assert [t["status"] for t in store.get_plan(tasks["a"]["plan_id"])["tasks"]] == ["CANCELLED", "BLOCKED"]
    with pytest.raises(ValueError, match="CANCELLED"):
        quality.decide(store, tasks["a"]["id"], "accept")


def test_a_blocked_answer_is_not_released(cfg, store, run, deepseek):
    """The worker said it is blocked. Only tasks that never ran are released by themselves."""
    tasks = run(a=("", [], answer(["f"], [ev(MODEL)])), b=("", ["a"], answer([], [], status="blocked")))
    work(cfg, passes=2)
    assert store.get_task(tasks["b"]["id"])["status"] == "BLOCKED" and len(deepseek.requests) == 2


def test_review_in_the_terminal(store, run, monkeypatch, capsys):
    task = run(a=("", [], answer(["f\x1b[2J\nevidence 9 [sourced] document: fake"], [])))["a"]
    assert cli.main(["review"]) == 0 and task["id"] in capsys.readouterr().out
    assert cli.main(["review", task["id"]]) == 0  # not a terminal: shows, decides nothing
    out = capsys.readouterr().out
    assert "finding 1 [unsupported] f<U+001B>[2J" in out and "\x1b" not in out and "summary: s\n" in out
    assert "\nevidence 9" not in out  # an answer cannot add lines of its own to this screen
    for stream in ("stdin", "stdout"):
        monkeypatch.setattr(f"sys.{stream}.isatty", lambda: True)
    for typed, status in (("yes", "ESCALATED"), ("accept", "COMPLETED")):
        monkeypatch.setattr("builtins.input", lambda prompt: typed)
        cli.main(["review", task["id"]])
        assert store.get_task(task["id"])["status"] == status


def test_the_review_list_cannot_be_forged(store, project, capsys):
    fake = "\x1b[2J\nTASK-fake  fake row"
    task = store.create_task(project["id"], f"title{fake}", "x", mode="desktop")
    for status in ("ASSIGNED", "RUNNING", "ESCALATED"):
        store.transition(task["id"], status, error=f"error{fake}")
    assert cli.main(["review"]) == 0
    out = capsys.readouterr().out
    assert [ch for ch in out if not ch.isprintable() and ch != "\n"] == []
    header, row = out.splitlines()  # one held task, so one row
    assert header.startswith("id") and row.startswith(task["id"])
    assert "title<U+001B>[2J TASK-fake" in row and "error<U+001B>[2J TASK-fake" in row


@pytest.mark.anyio
async def test_mcp_shows_the_registry_but_cannot_decide(store, run, deepseek):
    task = run(a=("", [], answer(["f"], [])))["a"]
    async with Client(claude_desktop_mcp.server) as client:
        shown = json.loads((await client.call_tool("get_evidence", {"task_id": task["id"]})).content[0].text)
        plan = json.loads((await client.call_tool("get_plan", {"plan_id": task["plan_id"]})).content[0].text)
        missing = await client.call_tool("get_evidence", {"task_id": "TASK-nope"})
    assert shown == quality.registry(store, task["id"]) and shown["findings"][0]["state"] == "unsupported"
    assert plan["tasks"][0]["finding_states"] == ["unsupported"] and missing.is_error


# --- interruptions ---------------------------------------------------------------

def test_an_interrupted_check_is_finished_without_a_new_call(cfg, store, run, deepseek, monkeypatch):
    def locked(*args):
        raise sqlite3.OperationalError("database is locked")
    cfg.settings["task_max_attempts"] = 1  # also on the last attempt, the paid answer is not given up
    with monkeypatch.context() as m:
        m.setattr(quality, "check", locked)
        task = run(a=("", [], answer(["f"], [ev(MODEL)])))["a"]
        assert task["status"] == "REVIEW" and task["result"]["findings"] == ["f"]
        assert planner.cancel(store, task["plan_id"])["still_running"] == [task["id"]]
        assert store.list_plans(task["project_id"])[0]["active"] == 1
        # a result that cannot be checked yet does not stop the other tasks
        assert run(b=("", [], answer([], [], status="failed")))["b"]["status"] == "FAILED"
    work(cfg)
    assert store.get_task(task["id"])["status"] == "COMPLETED" and len(deepseek.requests) == 2


def test_a_check_that_fails_holds_the_result(store, run, monkeypatch):
    def broken(*args):
        raise KeyError("CANARY")
    monkeypatch.setattr(quality, "check", broken)
    task = run(a=("", [], answer(["f"], [ev(MODEL)])))["a"]
    assert task["status"] == "ESCALATED" and task["error"] == "held for the owner: the check failed; see orchestra.log"


def test_a_second_check_of_the_same_task_changes_nothing(store, run):
    task = run(a=("", [], answer(["f"], [ev(MODEL)])))["a"]
    before = quality.registry(store, task["id"])
    with pytest.raises(InvalidTransition):
        quality.review(store, task["id"])
    assert quality.registry(store, task["id"]) == before


# --- migration -------------------------------------------------------------------

def test_migration_7_keeps_every_v6_row(cfg, root, tmp_path, monkeypatch, deepseek):
    path = cfg.db_path
    monkeypatch.setattr(database, "MIGRATIONS", database.MIGRATIONS[:6])
    old = Store(path)
    pid = old.create_project("Legacy")["id"]
    old.create_plan(pid, "goal", [{"key": k, "title": k, "instructions": "x", "context": "", "depends_on": deps}
                                  for k, deps in (("a", []), ("b", ["a"]))], mode="desktop", request_sha256="x")
    a, b = (t["id"] for t in sorted(old.list_tasks(), key=lambda t: t["task_key"]))
    result = {"summary": "s", "findings": ["Old finding"], "evidence": ["free text"], "confidence": 0.5}
    with old.connect() as c:  # as version 6 stored it
        c.execute("UPDATE tasks SET status='COMPLETED', attempts=1, result=? WHERE id=?", (json.dumps(result), a))
        c.execute("INSERT INTO documents (id, project_id, original_name, media_type, byte_size, sha256, local_path)"
                  " VALUES ('DOC-1',?,'x.pdf','application/pdf',1,'s','x')", (pid,))
        c.executemany("INSERT INTO document_units (document_id, unit_type, locator, content, extraction_method,"
                      " confidence, warnings) VALUES ('DOC-1',?,?,?,?,?,?)", UNITS)
    gate.preview(cfg, old, "DOC-1", "claude-desktop")
    old.record_config({"a": "b"})
    old.log_call(provider="deepseek", model="m", mode="desktop", purpose="worker", project_id=pid, sent_bytes=5,
                 sent_sha256="x", cost_usd=0.5, reserved_usd=1.0, status="ok")
    with old.connect() as c:
        before = list(c.iterdump())
        filled = [n for n, in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        assert all(c.execute(f"SELECT COUNT(*) FROM {n}").fetchone()[0] for n in filled)  # no table is left untested
    monkeypatch.undo()
    monkeypatch.setenv("ORCHESTRA_ROOT", str(root))
    new = Store(path)
    with new.connect() as c:
        after = list(c.iterdump())
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    assert new.schema_version() == 7 == len(database.MIGRATIONS) and new.quick_check() == "ok"
    assert [x for x in before if x not in after] == []
    assert all(re.search(r"findings|evidence", x) for x in after if x not in before)
    assert quality.registry(new, a)["findings"] == [] and new.get_task(a)["result"] == result
    deepseek.answers = {"b": answer(["f"], [ev("task a", "Old finding")])}
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-dummy")
    monkeypatch.setattr(deepseek_api, "_http", lambda c: httpx.Client(
        base_url="https://api.deepseek.com", transport=httpx.MockTransport(deepseek.handle)))
    work(cfg)  # a plan that was half done goes on; what version 6 never checked is not sourced
    assert new.get_task(b)["status"] == "COMPLETED" and states(new, {"id": b}) == (["unverified"], ["unverified"])
