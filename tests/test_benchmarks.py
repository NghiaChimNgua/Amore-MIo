"""The benchmark itself: known errors must lower its counts, and a result must hold nothing private."""

import getpass
import json
import re
import socket
import subprocess
import sys
from pathlib import Path

import pytest

import benchmarks.__main__ as bench
from benchmarks import fixtures, scores
from orchestra import config, gate
from orchestra.integrations import claude_api, deepseek_api

ROWS = [["Item", "Q1", "Q2"], ["Freight", "1,200", "950"], ["Port", "310", ""]]


def unit(kind, locator, content, warnings=()):
    return {"unit_type": kind, "locator": locator, "warnings": list(warnings),
            "content": content if isinstance(content, str) else json.dumps(content)}


def region(text, y, warnings=()):  # y runs up from the bottom, like Vision's boxes
    return unit("ocr_region", "image:1/region:1", {"text": text, "bounding_box": [0.1, y - 0.01, 0.5, 0.02]}, warnings)


# --- metrics, with results counted by hand ----------------------------------------

@pytest.mark.parametrize("a, b, n", [("", "", 0), ("abc", "abc", 0), ("kitten", "sitting", 3), ("", "ab", 2),
                                     ("1,234", "1.234", 1), ("đường", "duong", 3)])
def test_character_edits(a, b, n):
    assert scores.edits(a, b) == scores.edits(b, a) == n


def test_text_counts_wrong_missing_and_additional_lines():
    truth = {"page:1": "one line\nsecond line", "page:2": "third"}
    units = [unit("page_text", "page:1", " one  line \nsecond line"), unit("page_text", "page:2", "third")]
    assert scores.text(truth, units) == {"lines": 3, "lines_exact": 3, "characters": 25, "character_edits": 0}
    units = [unit("page_text", "page:1", "new\none line\nsecond lime"), unit("text", "page:9", "more")]
    assert scores.text(truth, units) == {"lines": 3, "lines_exact": 1, "characters": 25, "character_edits": 4 + 1 + 5 + 4}


def test_ocr_joins_the_regions_of_a_line_and_shows_unmarked_errors():
    truth = [(0.1, "Total 1,234 USD"), (0.2, "Due in 14 days"), (0.3, "Phí 5%")]
    units = [region("1,234 USD", 0.9) | {"content": json.dumps({"text": "1,234 USD", "bounding_box": [0.5, 0.89, 0.2, 0.02]})},
             region("Total", 0.9), region("Due in 74 days", 0.8), region("Phi 5%", 0.7, ["Low OCR confidence"])]
    assert scores.ocr(truth, units) == {
        "lines": 3, "lines_exact": 1, "characters": 35, "character_edits": 2, "numbers": 3, "numbers_exact": 2,
        "lines_wrong_unmarked": 1}
    nothing = scores.ocr(truth, [])
    assert (nothing["lines_exact"], nothing["numbers_exact"], nothing["character_edits"]) == (0, 0, 35)
    assert nothing["lines_wrong_unmarked"] == 3  # a line that is simply gone is not marked either


def table(rows, page=1, n=1):
    return unit("table", f"page:{page}/table:{n}", rows)


def test_every_cell_is_counted_once():
    truth = {"page:1": ROWS, "page:2": ROWS, "page:3": None}
    wrong = [["Item", "Q1", "Q2"], ["Freight", "1.200", "[unreadable]"], ["Port", "310", ""]]
    got = scores.tables(truth, [table(ROWS), table(wrong, 2), table(ROWS, 3)])
    assert got == {"tables": 2, "tables_found": 2, "tables_exact": 1, "tables_extra": 1, "cells": 18, "cells_exact": 16,
                   "cells_marked_unreadable": 1, "cells_wrong_unmarked": 1, "cells_missing": 0}
    got = scores.tables(truth, [table([row[:2] for row in ROWS]), table(ROWS, 1, 2)])  # a column is lost; page 2 is missed
    assert got == {"tables": 2, "tables_found": 1, "tables_exact": 0, "tables_extra": 1, "cells": 18, "cells_exact": 6,
                   "cells_marked_unreadable": 0, "cells_wrong_unmarked": 3, "cells_missing": 9}


def test_additional_rows_are_not_exact():
    got = scores.tables({"page:1": ROWS}, [table([*ROWS, ["x", "", ""]])])
    assert got["tables_exact"] == 0 and got["cells_exact"] == 9


def chart(title="Cost", categories=("Q1", "Q2"), **series):
    return unit("chart_metadata", "slide:1/shape:1", {"title": title, "plots": [
        {"categories": {"values": list(categories)}, "series": [{"name": n, "values": v} for n, v in series.items()]}]})


def test_charts_need_the_right_value_at_the_right_place():
    truth = {"slide:1/shape:1": {"title": "Cost", "categories": ["Q1", "Q2"], "series": {"North": [1, None], "South": [3, 4]}}}
    assert scores.charts(truth, [chart(North=[1, None], South=[3, 4])]) == {
        "charts": 1, "charts_found": 1, "values": 4, "values_exact": 4, "labels": 5, "labels_exact": 5}
    got = scores.charts(truth, [chart("Costs", North=[1, 0], South=[4, 3])])  # a gap became 0, two values changed places
    assert (got["values_exact"], got["labels_exact"]) == (1, 4)
    assert scores.charts(truth, []) == {"charts": 1, "charts_found": 0, "values": 4, "values_exact": 0, "labels": 5, "labels_exact": 0}


# --- inputs ------------------------------------------------------------------------

@pytest.fixture(scope="module")
def made():
    return fixtures.files()


def test_the_inputs_are_the_same_every_time(made):
    first, second = made, fixtures.files()
    assert fixtures.digest(first) == fixtures.digest(second)
    assert len({f.name for f in first}) == len(first) and len({(f.suite, f.case) for f in first}) == len(first)
    changed = [first[0].__class__(**{**first[0].__dict__, "truth": {"page:1": "other"}}), *first[1:]]
    assert fixtures.digest(changed) != fixtures.digest(first)


def test_false_quotes_are_really_not_in_the_source():
    """Otherwise the benchmark would blame the check for its own mistake."""
    for case in fixtures.evidence():
        assert case.expected in ("genuine", "false", "memory")
        if case.category in ("changed digit", "changed word", "invented"):
            assert case.quote and case.quote not in " ".join(fixtures.STATEMENTS)


# --- the run -----------------------------------------------------------------------

@pytest.fixture
def small(made, monkeypatch):
    """One file per suite, and two runs."""
    chosen = {}
    for f in made:
        chosen.setdefault(f.suite, f)
    monkeypatch.setattr(fixtures, "files", lambda: list(chosen.values()))
    monkeypatch.setattr(bench, "RUNS", 2)
    return chosen


def test_a_run_is_complete_private_and_calls_nobody(small, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ORCHESTRA_ROOT", str(tmp_path / "elsewhere"))  # must not be used
    assert bench.main(["--out", str(tmp_path / "r.json")]) == 0
    text = (tmp_path / "r.json").read_text()
    result = json.loads(text)
    assert {c["suite"] for c in result["cases"]} == {*small, "evidence"} - {"unsupported"}
    assert result["provider_calls"] == 0 and result["cases_that_varied"] == [] and result["runs"] == 2
    assert result["environment"]["python"] and result["environment"]["packages"]["pypdf"]
    assert all(c["seconds"]["min"] <= c["seconds"]["median"] <= c["seconds"]["max"] for c in result["cases"] if "seconds" in c)
    assert not (tmp_path / "elsewhere").exists()
    private = [str(Path.home()), getpass.getuser(), socket.gethostname(), "/private/", "/var/", "/Users/", "/tmp"]
    shown = text + capsys.readouterr().out
    assert not [word for word in [*private, *fixtures.STATEMENTS, *fixtures.LABELS] if word in shown]
    assert not re.search(r"(PRJ|DOC|TASK|PLAN|PRV)-[0-9a-f]{8}", text)


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """Let the benchmark start from a copy of the settings with some values changed."""
    def change(**values):
        (tmp_path / "config").mkdir()
        for name in ("settings.yaml", "models.yaml"):
            (tmp_path / "config" / name).write_text((bench.CONFIG / name).read_text())
        path = tmp_path / "config/settings.yaml"
        for key, value in values.items():
            text, n = re.subn(rf"(?m)^{key}:.*$", f"{key}: {value}", path.read_text())
            assert n == 1
            path.write_text(text)
        monkeypatch.setattr(bench, "CONFIG", tmp_path / "config")
        return path
    return change


def test_settings_cannot_lead_the_benchmark_to_another_database(small, tmp_path, settings):
    settings(data_dir=tmp_path / "live")
    assert bench.main([]) == 0
    assert not (tmp_path / "live").exists()


def test_empty_document_limits_do_not_stop_the_benchmark_and_nothing_is_sent(tmp_path, settings, monkeypatch):
    """The owner can empty them to switch sending off. The evidence suite sends nothing, so it must still work."""
    path = settings(document_task_limit_usd="", document_project_day_limit_usd="")
    before = path.read_bytes()

    def no_call(*args, **kwargs):
        raise AssertionError("a provider was called")
    monkeypatch.setattr(deepseek_api, "_http", no_call)
    monkeypatch.setattr(deepseek_api, "complete", no_call)
    monkeypatch.setattr(claude_api, "complete", no_call)
    monkeypatch.setattr(fixtures, "files", list)
    monkeypatch.setattr(bench, "RUNS", 1)
    result = bench.run()
    counts = {c["case"]: c["counts"] for c in result["cases"]}
    assert counts["part that was not approved"] == {"false": 2, "false_held": 2}  # needs the document, so it was measured
    assert result["provider_calls"] == 0
    assert path.read_bytes() == before
    with pytest.raises(gate.GateError, match="Sending document content is off"):  # the real gate still refuses
        gate.limits(config.load(tmp_path))


def test_a_case_that_varies_fails_the_command(small, monkeypatch, capsys):
    real, calls = scores.text, []

    def unstable(*args):
        calls.append(1)
        return real(*args) | {"lines_exact": len(calls)}
    monkeypatch.setattr(scores, "text", unstable)
    assert bench.main([]) == 1
    assert "not the same in every run" in capsys.readouterr().err


def test_the_whole_command_has_a_time_limit(small, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bench, "LIMIT_S", 0)
    assert bench.main(["--out", str(tmp_path / "r.json")]) == 1
    assert "limit of 0 s" in capsys.readouterr().err and not (tmp_path / "r.json").exists()


def test_a_refused_file_counts_as_missed(monkeypatch):
    bad = fixtures.File("text", "broken", "broken.pdf", b"no PDF", 1, {"page:1": "one line"})
    monkeypatch.setattr(fixtures, "files", lambda: [bad])
    [case] = [c for c in bench.run()["cases"] if c["suite"] == "text"]
    assert case["counts"] == {"lines": 1, "lines_exact": 0, "characters": 8, "character_edits": 8, "files_refused": 1}


def test_what_the_pipeline_cannot_do_is_tried_and_stays_unsupported(made, monkeypatch):
    probes = [f for f in made if f.suite == "unsupported"]
    monkeypatch.setattr(fixtures, "files", lambda: probes)
    monkeypatch.setattr(bench, "RUNS", 1)
    result = bench.run()
    found = {u["capability"]: u for u in result["unsupported"]}
    assert len(found) == len(probes) + 1 and not any(c["suite"] == "unsupported" for c in result["cases"])
    assert {"chart in a picture", "chart drawn in a PDF", "whether a finding follows from its quote"} <= set(found)
    assert all(u["status"] == "unsupported" and u["handled"] == 0 < u["tried"] for u in found.values())
    assert found["chart drawn in a PDF"]["reported"] and not found["chart in a picture"]["reported"]


def test_support_that_appears_later_is_not_hidden():
    assert bench.unsupported("x", tried=2, handled=1, reported=True)["status"] == "no longer unsupported: measure it"


@pytest.mark.parametrize("name, broken, case, metric", [
    ("_contains", lambda text, quote: True, "changed digit", "false_held"),
    ("_contains", lambda text, quote: False, "word for word", "genuine_accepted"),
    ("MODEL_KNOWLEDGE", "something else", "model knowledge", "memory_labelled")])
def test_the_evidence_suite_notices_a_damaged_check(monkeypatch, name, broken, case, metric):
    monkeypatch.setattr(fixtures, "files", list)
    monkeypatch.setattr(bench, "RUNS", 1)

    def measured():
        return next(c["counts"][metric] for c in bench.run()["cases"] if c["case"] == case)
    assert measured() == 18
    monkeypatch.setattr(bench.quality, name, broken)
    assert measured() == 0


def test_it_works_with_every_network_operation_denied():
    """Only the evidence suite and one scan, in a process that cannot open a connection."""
    code = ("from benchmarks import fixtures; import benchmarks.__main__ as b; files = fixtures.files();"
            "fixtures.files = lambda: [next(f for f in files if f.suite == 'ocr')]; b.RUNS = 1; raise SystemExit(b.main([]))")
    done = subprocess.run(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)", sys.executable,
                           "-I", "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-500:]
    assert "lines_exact" in done.stdout
