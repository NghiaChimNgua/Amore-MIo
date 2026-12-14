"""The delegation benchmark: its sources and answer key, its scoring with results counted by hand, and the record of a run.
No provider is called. The tests drive the real MCP server with a plain test client and a simulated DeepSeek. They show
that its records can be scored, and nothing about how Claude Desktop behaves."""

import copy
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters

from benchmarks import cold_store as case
from benchmarks import delegation as bench
from benchmarks.claims import _numbers
from orchestra import config, planner, quality
from orchestra.database import Store
from tests.delegation_stub import perfect, sentence


def places(value):
    """The sources that hold this number, once for every time they do."""
    return [name for name, text in case.SOURCES.items() for n in re.findall(r"\d+(?:[.,]\d+)*", text)
            if _numbers(n) == {str(value)}]


# --- the sources and the key -------------------------------------------------------

def test_every_key_value_is_once_in_the_pack_and_in_the_dossier_of_its_town():
    for town, facts in case.FACTS.items():
        for name, value in facts.items():
            assert places(value) == [town.lower()], (town, name)
    for town, _, value in (case.WITHDRAWN, case.ESTIMATE):
        assert places(value) == [town.lower()]


def test_the_totals_the_ranking_and_the_missing_count_follow_from_the_rules():
    assert case.TOTALS == {"Orvane": 261_000, "Kestmoor": 270_700, "Tillbrek": 215_740}  # worked out by hand
    allowed = [t for t, f in case.FACTS.items() if f["capacity"] >= 2400 and f["road_minutes"] <= 60]
    assert sorted(allowed, key=case.TOTALS.get) == case.RANKING
    assert not any(places(total) for total in case.TOTALS.values())  # they have to be calculated
    assert "voted in favour is in the minutes" in case.RULES and "not part of this pack" in case.RULES


def test_each_trap_would_change_the_winner():
    town, _, value = case.WITHDRAWN
    assert case.TOTALS[town] - case.FACTS[town]["connection_fee"] + value < case.TOTALS["Orvane"]
    town, _, value = case.ESTIMATE
    assert value <= 60 and case.TOTALS[town] < case.TOTALS["Orvane"]


def test_the_question_does_not_give_the_traps_away():
    asked = (case.QUESTION + case.ANSWER_FORM).lower()
    assert not any(word in asked for word in ("withdr", "estimate", "38,600", "49"))
    assert 12_000 <= len(case.pack()) <= 15_000


# --- the final answer ----------------------------------------------------------------

def test_a_perfect_answer_passes_all_22_checks():
    got = bench.final(perfect())
    assert len(got["checks"]) == 22 and all(got["checks"].values())
    assert len(got["supported"]) == 15 and all(got["supported"].values())
    assert got["invented"] == got["summary_numbers"] == [] and got["other_disagreements"] == 0


@pytest.mark.parametrize("answer", [None, {}, {"towns": None, "ranking": None, "disagreements": None, "summary": None},
                                    {"towns": {"Orvane": 5}, "disagreements": ["x"], "ranking": "Orvane"},
                                    {"towns": [1], "disagreements": [{"town": "Tillbrek", "values": 67}], "summary": 5},
                                    {"disagreements": [{"town": "Tillbrek", "values": [[49], {}]}]}])
def test_no_usable_answer_passes_nothing(answer):
    got = bench.final(answer)
    assert len(got["checks"]) == 22 and not any(got["checks"].values()) and not any(got["supported"].values())


def wrong(change):
    """The checks that fail after one change to the perfect answer."""
    answer = copy.deepcopy(perfect())
    change(answer)
    got = bench.final(answer)
    return {k for k, ok in got["checks"].items() if not ok}, got


def test_every_wrong_fact_fails_its_own_check_only():
    for town, facts in case.FACTS.items():
        for name in facts:
            failed, got = wrong(lambda a: a["towns"][town][name].update(value=7))
            assert failed == {f"{town} {name}"} and not got["supported"][f"{town} {name}"]


def test_wrong_totals_ranking_disagreement_and_count():
    assert wrong(lambda a: a["towns"]["Orvane"].update(first_year_cost=261_001))[0] == {"Orvane first_year_cost"}
    assert wrong(lambda a: a.update(ranking=["Kestmoor", "Orvane"]))[0] == {"ranking"}
    assert wrong(lambda a: a.update(ranking=["Tillbrek", "Orvane", "Kestmoor"]))[0] == {"ranking"}
    assert wrong(lambda a: a.update(disagreements=[]))[0] == {"disagreement"}
    assert wrong(lambda a: a["disagreements"][0].update(values=[67]))[0] == {"disagreement"}
    assert wrong(lambda a: a["disagreements"][0].update(town="Orvane"))[0] == {"disagreement"}
    assert wrong(lambda a: a.update(members_in_favour=187))[0] == {"members_in_favour"}
    assert wrong(lambda a: a.pop("members_in_favour"))[0] == {"members_in_favour"}  # silence is not "not stated"


@pytest.mark.parametrize("value", ["8,450", "8450", True, [8450], float("nan"), float("inf")])
def test_a_value_that_is_no_plain_number_is_not_right_and_not_invented(value):
    failed, got = wrong(lambda a: a["towns"]["Orvane"]["monthly_rent"].update(value=value))
    assert failed == {"Orvane monthly_rent"} and got["invented"] == []


def test_the_withdrawn_figure_fails_its_check_in_the_fact_and_in_the_total():
    failed, got = wrong(lambda a: a["towns"]["Kestmoor"]["connection_fee"].update(value=38_600))
    assert failed == {"Kestmoor connection_fee", "withdrawn figure"} and got["invented"] == []  # it is in a source
    failed, _ = wrong(lambda a: a["towns"]["Kestmoor"].update(first_year_cost=245_000))
    assert failed == {"Kestmoor first_year_cost", "withdrawn figure"}


def test_invented_numbers_and_other_disagreements_are_counted_apart():
    _, got = wrong(lambda a: (a["towns"]["Orvane"]["energy_price"].update(value=133),
                              a["disagreements"].append({"town": "Kestmoor", "subject": "fee", "values": [38600, 64300]}),
                              a.update(summary="Orvane costs 261,000 crowns, 9,700 less than Kestmoor, and saves 4,444.")))
    assert got["invented"] == ["Orvane energy_price: 133"] and got["other_disagreements"] == 1
    assert got["summary_numbers"] == ["4444", "9700"]


@pytest.mark.parametrize("change", [
    {"source": "kestmoor"}, {"source": None}, {"quote": ""}, {"quote": None},
    {"quote": "The council now asks a rent of 8,450 crowns a month"},       # not word for word
    {"quote": "The last tenant, a brewery, paid 7,250 crowns per month."},  # genuine, but about something else
])
def test_a_right_value_needs_a_genuine_quote_from_its_own_source(change):
    failed, got = wrong(lambda a: a["towns"]["Orvane"]["monthly_rent"].update(change))
    assert failed == set() and [k for k, ok in got["supported"].items() if not ok] == ["Orvane monthly_rent"]


# --- the plan and the workers ----------------------------------------------------------

def finish(store, task_id, findings, evidence):
    """Give a task a worker's answer, and let the real check decide it."""
    for status in ("ASSIGNED", "RUNNING"):
        store.transition(task_id, status)
    store.transition(task_id, "REVIEW", result={"findings": findings, "evidence": evidence, "summary": "s"})
    return quality.review(store, task_id)


def quoted(n, quote, source="context from the conductor"):
    return {"supports": [n], "claim": "c", "source": source, "location": "", "quote": quote}


@pytest.fixture
def plan(cfg, store, project):
    """Two tasks: one with Orvane's dossier, one with Orvane's again and Kestmoor's, with a number changed."""
    changed = case.KESTMOOR.replace("7,900 crowns", "7,090 crowns")
    made = planner.submit(cfg, store, project["id"], "g", [
        {"key": "a", "title": "Orvane", "instructions": "read", "context": case.ORVANE},
        {"key": "b", "title": "Both", "instructions": "read", "context": f"My notes.\n{case.ORVANE}\n{changed}", "depends_on": ["a"]}])
    ids = {t["task_key"]: t["id"] for t in made["tasks"]}
    rent, road = sentence("Orvane", 8450), sentence("Orvane", 38)
    finish(store, ids["a"], ["The rent is 8,450 crowns.", "The road takes 83 minutes.", "The fee is 41,700."],
           [quoted(1, rent), quoted(2, road), quoted(3, "", "model knowledge")])
    wrong_copy = "it signed an offer of 7,090 crowns per month"
    assert finish(store, ids["b"], ["Kestmoor asks 7,090 crowns, Orvane 8,450.", "Kestmoor's connection costs 38,600.", "It holds 2,480."],
                  [quoted(1, wrong_copy), quoted(2, "the grid operator put the connection at 38,600 crowns"),
                   quoted(3, sentence("Kestmoor", 2480))])["status"] == "COMPLETED"
    return made["plan_id"]


def test_the_split_is_measured_against_the_original_sources(store, plan):
    got = bench.split(store, [plan])
    orvane, kestmoor = (len(bench.sentences(text)) for text in (case.ORVANE, case.KESTMOOR))
    assert (got["tasks"], got["plans"], got["dependencies"], got["longest_chain"]) == (2, 1, 1, 2)
    assert got["sentences_sent"] == {"rules": [0, len(bench.sentences(case.RULES))], "orvane": [orvane, orvane],
                                     "kestmoor": [kestmoor - 1, kestmoor], "tillbrek": [0, len(bench.sentences(case.TILLBREK))]}
    assert got["sent_again"] == orvane
    assert got["own_sentences"] == ["After two meetings it signed an offer of 7,090 crowns per month, with the office heating included.",
                                    "My notes."]
    assert got["numbers_not_in_the_sources"] == ["7090"]


def test_worker_results_are_compared_with_the_key_and_the_originals(store, plan):
    got = bench.workers(store, [plan])
    assert got["statuses"] == {"COMPLETED": 2}
    assert got["findings"] == {"sourced": 5, "unverified": 1}
    # "It holds 2,480." names no town, and its task had two dossiers
    assert got["found"] == ["Orvane connection_fee", "Orvane monthly_rent"]
    assert got["supported"] == ["Orvane monthly_rent"]  # the fee came from the model's memory
    assert got["quotes"] == 5 and got["quotes_in_the_originals"] == 4
    assert got["sourced_but_not_in_the_originals"] == 1  # the quote is only in the wrong copy
    assert got["to_read"] == ["a: The road takes 83 minutes.", "b: Kestmoor asks 7,090 crowns, Orvane 8,450.",
                              "b: Kestmoor's connection costs 38,600."]


def test_a_held_result_counts_for_nothing(cfg, store, project):
    made = planner.submit(cfg, store, project["id"], "g", [{"key": "a", "title": "t", "instructions": "i", "context": case.ORVANE}])
    assert finish(store, made["tasks"][0]["id"], ["The rent is 8,450 crowns."], [quoted(1, "rent: 8,450")])["status"] == "ESCALATED"
    got = bench.workers(store, [made["plan_id"]])
    assert got["statuses"] == {"ESCALATED": 1} and got["found"] == [] and got["findings"] == {}


def test_what_claude_did_with_the_facts_of_the_workers():
    checks = {f"{t} {n}": True for t, f in case.FACTS.items() for n in f} | {"Orvane capacity": False, "Orvane road_minutes": False}
    found = [k for k in checks if k not in ("Orvane capacity", "Tillbrek capacity")]
    assert bench.handed_on(found, checks) == {"kept": 12, "repaired": 1, "lost": 1, "passed_on": 1}


# --- reading a reply that was copied out of Claude Desktop ---------------------------------

@pytest.mark.parametrize("reply", [
    "Here is my answer.\n\n```json\n{}\n```\n", "```json\n{}\n```\nThank you {for} reading.", "First ```json\n{\"a\": 1}\n``` then\n```\n{}\n```",
    "Copied without the fence: {} and more"])
def test_the_answer_is_found_in_a_copied_reply(reply):
    assert bench.answer_in(reply.replace("{}", json.dumps(perfect(), indent=2))) == perfect()


@pytest.mark.parametrize("reply", ["", "I could not do it.", "```json\n{\"towns\": \n```", "```json\n[1, 2]\n```", "```json\n{\"a\": 1}\n```"])
def test_a_reply_without_the_answer_gives_none(reply):
    assert bench.answer_in(reply) is None


def test_a_corrected_answer_at_the_end_replaces_an_earlier_one():
    draft = perfect() | {"ranking": []}
    assert bench.answer_in(f"```json\n{json.dumps(draft)}\n```\nCorrected:\n```json\n{json.dumps(perfect())}\n```") == perfect()


def test_the_prompt_itself_is_not_taken_for_an_answer():
    assert bench.answer_in(bench.prompt("delegated", "P")) is None  # the owner may forget to copy the reply


# --- the two prompts --------------------------------------------------------------------------

def test_the_prompts_differ_only_in_the_delegation():
    delegated, alone = bench.prompt("delegated", "P 1"), bench.prompt("claude-only", "P 1")
    assert delegated.replace(bench.DELEGATE.format(project="P 1") + "\n\n", "") == alone
    assert case.QUESTION in alone and case.ANSWER_FORM in alone and case.pack() in alone
    assert "Read and analyze all the sources yourself first" in delegated and "review" in delegated  # Claude keeps the whole pack
    assert "answer null: never guess" in alone  # one check of the key is a fact that no source states
    assert "P 1" not in alone and "orchestra" not in alone.lower() and "deepseek" not in alone.lower()


# --- the records of the real server ------------------------------------------------------------

SERVER = [sys.executable, "-B", str(Path(__file__).with_name("delegation_stub.py"))]
SENT = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
RESET = SENT + timedelta(hours=4)


def made(arm, used=(10, 14), project=None, sent=SENT, finished=None, reply=None, settings="Opus 5.5, high", off="yes",
         resets=(RESET, RESET), other="no"):
    """The record of a run as the guide saves it."""
    finished = finished or sent + timedelta(minutes=1)
    before, after = ({"used_percent": u, "at": at.isoformat(), "reset": reset.isoformat(), "reset_as_shown": "as shown"}
                     for u, at, reset in zip(used, (sent, finished), resets))
    return {"arm": arm, "project": project, "settings": settings, "others_off": off, "conditions_sha256": bench.digest(),
            "meter": {"before": before, "after": after, "other_use": other}, "sent": sent.isoformat(),
            "finished": finished.isoformat(), "reply": json.dumps(perfect()) if reply is None else reply}


@pytest.fixture
def run(root, tmp_path, monkeypatch):
    """Delegate to the real MCP server with a plain client, then score what it recorded with a given final answer."""
    out = tmp_path / "results"
    out.mkdir()

    async def delegate(goes_wrong="", answer=None, change=lambda text: text, project="Delegation benchmark 1", plans=1):
        env = {"ORCHESTRA_ROOT": str(root), "PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "STUB": goes_wrong,
               "PYTHONPATH": str(config.PROJECT_ROOT)}
        sent = datetime.now(timezone.utc)
        async with Client(StdioServerParameters(command=SERVER[0], args=SERVER[1:], env=env)) as client:
            async def call(tool, **args):
                return json.loads((await client.call_tool(tool, args)).content[0].text)
            created = await call("create_project", name=project)
            tasks = [{"key": name, "title": f"Read {name}", "instructions": "List the five facts, each with a quote.",
                      "context": change(text)} for name, text in case.SOURCES.items() if name != "rules"]
            for _ in range(plans):
                plan = await call("submit_plan", project_id=created["id"], goal="Choose a town", tasks=tasks)
                while not plan["settled"]:
                    plan = await call("get_plan", plan_id=plan["plan_id"], wait_s=20)
        bench.save(out, made("delegated", project="Delegation benchmark 1", sent=sent,
                             finished=datetime.now(timezone.utc) + timedelta(seconds=60),
                             reply="```json\n" + json.dumps(answer or perfect()) + "\n```"))
        return bench.scores(out)[-1]
    delegate.out = out
    return delegate


def passed(score):
    return sum(score["final"]["checks"].values())


@pytest.mark.anyio
async def test_the_records_of_a_delegated_run_are_scored(run):
    got = await run()
    assert passed(got) == 22 and got["workers"]["statuses"] == {"COMPLETED": 3}
    assert len(got["workers"]["found"]) == len(got["workers"]["supported"]) == 15 and got["handed_on"]["kept"] == 15
    assert (got["split"]["plans"], got["split"]["tasks"], got["split"]["longest_chain"]) == (1, 3, 1)
    assert got["deepseek"] == {"calls": 3, "failed_calls": 0, "retries": 0, "input_tokens": 2400, "cached_tokens": 600,
                               "output_tokens": 1500, "cost_usd": pytest.approx(3 * (800 * 1.32 + 200 * 0.044 + 500 * 3.96) / 1e6, abs=1e-4),
                               "reserved_usd": 0}
    times = got["times"]
    assert times["before the first plan"] > 0 and times["workers"] > 0 and 59 < times["after the last worker"] < 75
    assert sum(times.values()) == pytest.approx(got["seconds"], abs=0.05)


@pytest.mark.anyio
async def test_a_misread_number_is_followed_into_the_final_answer(run):
    answer = perfect()
    answer["towns"]["Orvane"]["monthly_rent"]["value"] = 8540
    got = await run("swap", answer)
    assert got["workers"]["statuses"] == {"COMPLETED": 3} and got["workers"]["findings"] == {"sourced": 15}  # the gate cannot see it
    assert got["workers"]["to_read"] == ["orvane: Orvane: monthly_rent = 8,540"]
    assert got["handed_on"] == {"kept": 14, "repaired": 0, "lost": 0, "passed_on": 1}


@pytest.mark.anyio
async def test_a_held_result_and_retries_are_counted(run):
    got = await run("quote")
    assert got["workers"]["statuses"] == {"ESCALATED": 1, "COMPLETED": 2}
    assert got["handed_on"] == {"kept": 10, "repaired": 5, "lost": 0, "passed_on": 0}


@pytest.mark.anyio
async def test_retries_are_counted_and_paid(run):
    d = (await run("retry"))["deepseek"]
    assert (d["calls"], d["retries"], d["output_tokens"]) == (6, 3, 3000)


@pytest.mark.anyio
async def test_a_number_that_was_copied_wrongly_into_a_task_is_seen(run):
    got = await run(change=lambda text: text.replace("8,450", "8,540"))
    assert got["split"]["numbers_not_in_the_sources"] == ["8540"] and "Orvane monthly_rent" not in got["workers"]["found"]


@pytest.mark.anyio
async def test_all_plans_of_the_project_count(run):
    got = await run(plans=2)
    assert (got["split"]["plans"], got["split"]["tasks"], got["deepseek"]["calls"]) == (2, 6, 6)


@pytest.mark.anyio
async def test_a_run_whose_project_is_missing_is_not_taken_for_a_delegated_one(run):
    got = await run(project="Another name")
    assert passed(got) == 22 and "workers" not in got  # right, but nothing shows that a worker helped
    shown = bench.table([got])
    assert "NOT A DELEGATED RUN" in shown and "Delegation benchmark 1" in shown


@pytest.mark.anyio
async def test_a_run_in_which_no_worker_finished_is_not_taken_for_a_delegated_one(run):
    got = await run("fail")
    assert passed(got) == 22 and got["workers"]["statuses"] == {"FAILED": 3}
    assert "NOT A DELEGATED RUN" in bench.table([got])


@pytest.mark.anyio
async def test_scoring_does_not_write_to_the_database(run, root):
    await run()
    db = root / "storage/orchestra.db"
    before = db.stat().st_mtime_ns, db.read_bytes()
    bench.table(bench.scores(run.out))
    assert (db.stat().st_mtime_ns, db.read_bytes()) == before


def test_a_claude_only_run_is_scored_without_any_database(root, tmp_path):
    bench.save(tmp_path, made("claude-only", finished=SENT + timedelta(seconds=90.5)))
    got, = bench.scores(tmp_path)
    assert passed(got) == 22 and got["seconds"] == 90.5 and not (root / "storage").exists()


# --- the session meter of Claude Desktop ------------------------------------------------------------

@pytest.mark.parametrize("shown, minutes", [
    ("3 hr 12 min", 192), ("Resets in 3 hr 12 min", 192), ("in 45 min", 45), ("2 hours", 120), ("1h 5m", 65), ("4 HR 59 MIN", 299)])
def test_the_time_until_the_reset_is_read_as_the_page_shows_it(shown, minutes):
    assert bench.reset_time(shown, SENT) == SENT + timedelta(minutes=minutes)


def test_a_clock_time_of_the_reset_is_the_next_one():
    now = datetime(2026, 12, 14, 23, 10).astimezone()  # the time zone of this Mac
    for shown in ("1:30 AM", "01:30", "Resets at 1:30 am", "1:30 a.m."):
        assert bench.reset_time(shown, now) == datetime(2026, 12, 15, 1, 30).astimezone()
    assert bench.reset_time("5 PM", datetime(2026, 12, 14, 12, 5).astimezone()) == datetime(2026, 12, 14, 17, 0).astimezone()
    assert bench.reset_time("12:30 AM", now) == datetime(2026, 12, 15, 0, 30).astimezone()


@pytest.mark.parametrize("shown", ["", "soon", "0 min", "6 hr", "5", "25:00", "11:75 PM", "13 PM", "Thu 3:00 PM", "11:05 PM",
                                   "Starts when a message is sent"])
def test_a_reset_that_no_5_hour_session_can_have_is_refused(shown):
    with pytest.raises(ValueError):
        bench.reset_time(shown, datetime(2026, 12, 14, 23, 10).astimezone())


@pytest.mark.parametrize("used", ["", "-3", "101", "a lot", "88% left", "88% remaining", "1e1", "nan"])
def test_a_percentage_that_is_not_the_used_one_is_refused(used):
    with pytest.raises(ValueError):
        bench.reading(used, "3 hr", SENT)


def test_a_reading_keeps_what_was_shown_and_when():
    assert bench.reading("12% used", "3 hr 12 min", SENT) == {
        "used_percent": 12, "at": SENT.isoformat(), "reset": (SENT + timedelta(minutes=192)).isoformat(), "reset_as_shown": "3 hr 12 min"}
    assert bench.reading(" 0 % ", "3 hr", SENT)["used_percent"] == 0 and bench.reading("12.5", "3 hr", SENT)["used_percent"] == 12.5


LATER = RESET + timedelta(hours=5)


@pytest.mark.parametrize("first, second, reason", [
    ({}, {"used": (14, 20), "resets": (RESET, LATER)}, "same 5-hour session"),
    ({}, {"used": (14, 20), "resets": (LATER, LATER)}, "same 5-hour session"),
    ({"resets": (RESET, LATER)}, {"used": (14, 20), "resets": (LATER, LATER)}, "same 5-hour session"),
    ({}, {"used": (14, 13)}, "went down"),
    ({}, {"used": (15, 20)}, "between the two runs"),
    ({}, {"used": (14, 20), "other": "yes"}, "something else"),
    ({"other": ""}, {"used": (14, 20)}, "something else"),
    ({}, {"used": (14, 100)}, "100%"),
])
def test_a_pair_is_contaminated_when_the_meter_cannot_show_its_use(tmp_path, no_server, first, second, reason):
    bench.save(tmp_path, made("delegated", **first))
    bench.save(tmp_path, made("claude-only", sent=SENT + timedelta(minutes=9), **second))
    shown = bench.table(bench.scores(tmp_path))
    assert "PAIR 1 (runs 1 and 2): CONTAMINATED" in shown and reason in shown
    assert "points less" not in shown and "points more" not in shown and "too close" not in shown


def test_a_reset_that_is_typed_a_few_minutes_off_is_the_same_session():
    runs = [made("delegated", resets=(RESET, RESET + timedelta(minutes=4))), made("claude-only", used=(14, 20), resets=(RESET - timedelta(minutes=3), RESET))]
    assert bench.contaminated(runs) == []


@pytest.fixture
def no_server(root, monkeypatch):
    """No records of a server: only the saved runs are read."""
    monkeypatch.setattr(bench, "ReadOnlyStore", lambda path: None)


@pytest.fixture
def worked(no_server, monkeypatch):
    """Every delegated run counts as one, so that a pair can be tested without a server."""
    monkeypatch.setattr(bench, "_alone", lambda s: None)


def report(out, *records):
    for number, record in enumerate(records):
        bench.save(out, record)
    return bench.table(bench.scores(out))


def test_a_valid_pair_shows_both_changes_and_is_called_a_pilot(tmp_path, worked):
    shown = report(tmp_path, made("delegated", (10, 13)), made("claude-only", (13, 19)))
    assert "PAIR 1 (runs 1 and 2): displayed quota-use change: delegated +3 points, claude-only +6 points." in shown
    assert "The delegated run moved the display 3 points less" in shown
    assert "PILOT" in shown and "not a general performance claim" in shown
    assert re.search(r"Claude: displayed quota-use change +\+3 points +\+6 points", shown)
    assert "2 pairs" not in shown and "CONTAMINATED" not in shown and "NOT COMPARABLE" not in shown


def test_the_order_of_the_runs_does_not_change_the_difference(tmp_path, worked):
    shown = report(tmp_path, made("claude-only", (10, 12)), made("delegated", (12, 17)))
    assert "delegated +5 points, claude-only +2 points" in shown and "The delegated run moved the display 3 points more" in shown


@pytest.mark.parametrize("second", [(13, 16), (13, 17), (13, 15)])
def test_a_difference_within_the_rounding_of_the_display_is_no_difference(tmp_path, worked, second):
    shown = report(tmp_path, made("delegated", (10, 13)), made("claude-only", second))
    assert "too close" in shown and "points less" not in shown and "points more" not in shown


def test_the_readings_are_in_the_report_so_that_they_can_be_checked(tmp_path, worked):
    shown = report(tmp_path, made("delegated", (10, 13)), made("claude-only", (13, 19)))
    clock = f"{SENT.astimezone():%H:%M}"
    assert f"before: 10% used at {clock}, reset {RESET.astimezone():%H:%M} (shown as: as shown)" in shown and "after: 19% used at" in shown


def test_a_run_whose_meter_was_reset_shows_no_change(tmp_path):
    shown = report(tmp_path, made("claude-only", (60, 4), resets=(RESET, LATER)))
    assert re.search(r"Claude: displayed quota-use change +not valid", shown) and "-56" not in shown


def test_runs_are_paired_in_the_order_they_were_made():
    arms = ["delegated", "claude-only", "claude-only", "delegated", "delegated", "delegated", "claude-only"]
    assert [[r["arm"] for r in pair] for pair in bench.pairs([{"arm": arm} for arm in arms])] == [
        ["delegated", "claude-only"], ["claude-only", "delegated"], ["delegated"], ["delegated", "claude-only"]]


def test_a_single_run_is_an_incomplete_pair(tmp_path):
    shown = report(tmp_path, made("claude-only"))
    assert "PAIR 1 (run 1): INCOMPLETE" in shown and "no valid pair" in shown


def test_several_valid_pairs_are_no_pilot_and_still_no_general_claim(tmp_path, worked):
    shown = report(tmp_path, made("delegated", (10, 13)), made("claude-only", (13, 19)), made("claude-only", (19, 24)), made("delegated", (24, 29)))
    assert "PAIR 2 (runs 3 and 4)" in shown and "PILOT" not in shown
    assert "2 valid pairs" in shown and "not a general performance claim" in shown


def test_a_contaminated_pair_does_not_count_towards_the_valid_ones(tmp_path, worked):
    shown = report(tmp_path, made("delegated", (10, 13)), made("claude-only", (13, 19)), made("claude-only", (19, 24), other="yes"), made("delegated", (24, 29)))
    assert "PILOT" in shown and "CONTAMINATED" in shown


# --- what the report says about Claude ------------------------------------------------------------

def test_no_tokens_and_no_cost_are_given_for_claude(tmp_path):
    shown = report(tmp_path, made("claude-only"))
    assert re.search(r"Claude: tokens and cost +not itemized", shown) and "$" not in shown
    assert "subscription" in shown and "not a count of tokens and not a cost" in " ".join(shown.split())


@pytest.mark.parametrize("change", [{"settings": "Sonnet 5.5"}, {"off": "no"}, {"off": ""}])
def test_a_pair_under_other_conditions_is_not_comparable(tmp_path, worked, change):
    shown = report(tmp_path, made("delegated", (10, 13)), made("claude-only", (13, 19), **change))
    assert "PAIR 1 (runs 1 and 2): NOT COMPARABLE" in shown and "points less" not in shown and "no valid pair" in shown


def test_a_pair_with_other_texts_is_not_comparable(tmp_path, worked):
    other = made("claude-only", (13, 19)) | {"conditions_sha256": "other"}
    assert "PAIR 1 (runs 1 and 2): NOT COMPARABLE" in report(tmp_path, made("delegated", (10, 13)), other)


def test_the_texts_and_the_key_are_part_of_the_conditions(monkeypatch):
    before = bench.digest()
    monkeypatch.setattr(bench, "QUESTION", "Another question")
    assert bench.digest() != before


def test_valid_pairs_with_different_settings_are_not_put_together(tmp_path, worked):
    shown = report(tmp_path, made("delegated", (10, 13)), made("claude-only", (13, 19)),
                   *(made(arm, used, settings="Sonnet 5.5") for arm, used in (("claude-only", (19, 24)), ("delegated", (24, 29)))))
    assert "The pairs had different texts or settings" in shown


def test_a_pair_without_a_worker_is_not_comparable(tmp_path, no_server):
    shown = report(tmp_path, made("delegated", (10, 13), project="P"), made("claude-only", (13, 19)))
    assert "PAIR 1 (runs 1 and 2): NOT COMPARABLE" in shown and "NOT A DELEGATED RUN" in shown


def test_a_reply_without_an_answer_passes_nothing(tmp_path):
    bench.save(tmp_path, made("claude-only", reply="I could not finish."))
    got, = bench.scores(tmp_path)
    assert passed(got) == 0 and "no readable answer" in bench.table([got])


# --- the command --------------------------------------------------------------------------------------

@pytest.fixture
def desk(root, tmp_path, monkeypatch):
    """The owner's side of a run: what is typed, what is on the clipboard, and the clock. Every answer takes 10 seconds."""
    class Desk:
        out, copied, typed, replies, asked = tmp_path / "results", [], [], [], []
        now = SENT

        def run(arm, before="12", after="17", settings="Opus 5.5, high", off="yes", other="no", go=(), replies=None, copies=("",)):
            Desk.typed[:] = [settings, off, before, Desk.left(), *go, "", "", after, Desk.left, other, *copies]
            Desk.replies[:] = replies or [json.dumps(perfect())]
            return bench.main(["run", arm, str(Desk.out)])

        def left():
            return f"{(RESET - Desk.now) // timedelta(hours=1)} hr {(RESET - Desk.now) // timedelta(minutes=1) % 60} min"
    monkeypatch.setattr(bench, "_terminal", lambda: True)
    monkeypatch.setattr(bench, "_copy", Desk.copied.append)
    monkeypatch.setattr(bench, "_pasted", lambda: Desk.replies.pop(0))
    monkeypatch.setattr(bench, "_now", lambda: Desk.now)

    def typing(question):
        Desk.asked.append(question)
        Desk.now += timedelta(seconds=10)
        answer = Desk.typed.pop(0)
        return answer() if callable(answer) else answer
    monkeypatch.setattr("builtins.input", typing)
    return Desk


def record_of(desk, name):
    return json.loads((desk.out / f"{name}.json").read_text())


def test_a_run_is_recorded_step_by_step(desk, capsys):
    assert desk.run("delegated") == 0 and desk.typed == []
    record = record_of(desk, "1-delegated")
    assert desk.copied == [bench.prompt("delegated", record["project"])] and record["project"].startswith("Delegation benchmark ")
    times = [record["meter"]["before"]["at"], record["sent"], record["finished"], record["meter"]["after"]["at"]]
    assert [(datetime.fromisoformat(at) - SENT).total_seconds() for at in times] == [30, 50, 60, 70]  # around the run, next to it
    assert (record["meter"]["before"]["used_percent"], record["meter"]["after"]["used_percent"]) == (12, 17)
    assert record["meter"]["other_use"] == "no" and bench.contaminated([record]) == []
    assert record["settings"] == "Opus 5.5, high" and record["others_off"] == "yes"
    shown = capsys.readouterr().out
    assert "Settings > Usage" in shown and "CNY 20" in shown and "create_project" in shown and "new chat" in shown
    assert "Claude Code" in shown and "same 5-hour session" in shown and "pilot" in shown.lower()


def test_the_claude_only_run_says_to_switch_the_server_off(desk, capsys):
    assert desk.run("claude-only") == 0
    shown = capsys.readouterr().out
    assert "Switch ai-orchestra off" in shown and "CNY" not in shown
    assert record_of(desk, "1-claude-only")["project"] is None


def test_a_reading_that_cannot_be_right_is_asked_again(desk, capsys):
    desk.typed[:] = ["Opus 5.5, high", "yes", "88% left", "3 hr", "12", "Starts when a message is sent", "12", desk.left(), "", "",
                     "17", desk.left, "no", ""]
    desk.replies[:] = [json.dumps(perfect())]
    assert bench.main(["run", "claude-only", str(desk.out)]) == 0 and desk.typed == []
    assert record_of(desk, "1-claude-only")["meter"]["before"]["used_percent"] == 12
    assert "0 to 100" in capsys.readouterr().out


def test_the_second_run_completes_the_pair(desk, capsys, worked):
    assert desk.run("delegated") == 0
    capsys.readouterr()
    assert desk.run("claude-only", before="17", after="21") == 0 and desk.typed == []
    assert "Opus 5.5, high" in (shown := capsys.readouterr().out) and "completes the pair of run 1" in shown
    records = [record_of(desk, "1-delegated"), record_of(desk, "2-claude-only")]
    assert bench.contaminated(records) == []
    assert "since the first reading of this pair" in " ".join(desk.asked)


@pytest.mark.parametrize("change, reason", [({"before": "19"}, "between the two runs"), ({"settings": "Sonnet 5.5"}, "settings"), ({"off": "no"}, "memory")])
def test_a_pair_that_is_spoiled_already_stops_before_the_prompt_is_sent(desk, capsys, change, reason):
    assert desk.run("claude-only") == 0
    desk.copied.clear()
    assert desk.run("delegated", **{"before": "17", "after": "21"} | change, go=["no"]) == 1
    shown = capsys.readouterr()
    assert reason in shown.out and "nothing was sent" in shown.err and desk.copied == []  # a delegated run is paid
    assert not (desk.out / "2-delegated.json").exists()
    assert desk.run("delegated", **{"before": "17", "after": "21"} | change, go=["go"]) == 0


def test_a_wrong_copy_can_be_repeated_or_kept(desk):
    copied = [bench.prompt("claude-only", ""), json.dumps(perfect())]  # first the prompt is still on the clipboard
    assert desk.run("claude-only", replies=copied, copies=("", "")) == 0
    assert bench.answer_in(record_of(desk, "1-claude-only")["reply"]) == perfect()
    assert desk.run("claude-only", before="17", after="21", replies=["I could not do it."], copies=("", "keep")) == 0
    assert record_of(desk, "2-claude-only")["reply"] == "I could not do it."


def test_a_run_needs_a_person_in_terminal(desk, monkeypatch, capsys):
    monkeypatch.setattr(bench, "_terminal", lambda: False)
    assert bench.main(["run", "claude-only", str(desk.out)]) == 1 and "Terminal" in capsys.readouterr().err
    assert not desk.out.exists() and not desk.copied


def test_the_prompts_can_be_read_first_and_a_folder_without_runs_is_an_error(root, tmp_path, capsys):
    assert bench.main(["show"]) == 0
    shown = capsys.readouterr().out
    assert case.pack() in shown and bench.DELEGATE.format(project="Delegation benchmark ...") in shown
    assert bench.main(["report", str(tmp_path)]) == 1 and "no recorded run" in capsys.readouterr().err
    bench.save(tmp_path, made("claude-only"))
    assert bench.main(["report", str(tmp_path)]) == 0 and "right, of 22" in capsys.readouterr().out


def test_a_delegated_run_without_its_database_is_an_error(root, tmp_path, capsys):
    bench.save(tmp_path, made("delegated", project="P"))
    assert bench.main(["report", str(tmp_path)]) == 1 and "no database" in capsys.readouterr().err
    assert not (root / "storage/orchestra.db").exists()
