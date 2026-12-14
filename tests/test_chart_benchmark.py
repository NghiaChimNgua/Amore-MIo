"""The benchmark of chart pictures: its scoring, with results counted by hand, and its inputs. No provider is called."""

import copy
import json
import subprocess
import sys

import pytest

from benchmarks import chart_pictures as bench
from orchestra.agents import chart_reader


def point(category, value, basis="estimated", label=None, box=None):
    return {"category": category, "value": value, "basis": basis, "label": label, "box": box}


def box(*outliers, low=10, q1=20, q3=40, high=50):
    return {"whisker_low": low, "q1": q1, "q3": q3, "whisker_high": high, "outliers": list(outliers)}


def answer(*series, kind="box plot"):
    return {"charts": [{"title": "T", "chart_type": kind, "x_axis": None, "y_axis": None, "unit": None, "notes": [],
                        "series": [{"name": n, "points": list(p)} for n, p in series]}], "confidence": 0.5}


TRUTH = answer(("North", [point("A", 30, box=box(60, 70, 90)), point("B", 30, box=box())]),
               ("South", [point("A", 12.5, "printed", "12,5"), point("B", None, "unreadable")]))["charts"][0]
SPAN = 100  # so that 2% of the axis is 2


def score(*series):
    counts, errors = bench.score(TRUTH, SPAN, answer(*series)["charts"] if series else [])
    return counts, errors


def test_a_perfect_answer_has_every_count_at_its_total():
    counts, errors = score(*((s["name"], s["points"]) for s in TRUTH["series"]))
    assert counts == {"charts": 1, "charts_answered": 1, "series": 2, "series_right": 2, "categories": 4, "categories_right": 4,
                      "printed": 1, "printed_right": 1, "estimated": 2, "estimated_close": 2, "unreadable": 1,
                      "unreadable_admitted": 1, "box_parts": 8, "box_parts_close": 8, "outliers": 3, "outliers_found": 3,
                      "outliers_omitted": 0, "outliers_invented": 0, "points_invented": 0}
    assert errors == [0, 0]


def test_no_answer_misses_everything_and_invents_nothing():
    counts, errors = score()
    assert {k: v for k, v in counts.items() if v} == {
        "charts": 1, "series": 2, "categories": 4, "printed": 1, "estimated": 2, "unreadable": 1, "box_parts": 8,
        "outliers": 3, "outliers_omitted": 3}
    assert errors == []


def changed(series, n, **values):
    made = copy.deepcopy(TRUTH["series"])
    made[series]["points"][n].update(values)
    return score(*((s["name"], s["points"]) for s in made))


@pytest.mark.parametrize("outliers, found, omitted, invented", [
    ([], 0, 3, 0), ([60], 1, 2, 0), ([61.9, 68.1, 90], 3, 0, 0), ([62.1, 70, 90], 2, 1, 1),  # 2.1 is too far
    ([60, 60, 60], 1, 2, 2),      # one mark is not found three times
    ([58.5, 61.5, 70, 90], 3, 0, 1), ([90, None, 70], 2, 1, 0), ([80], 0, 3, 1)])
def test_outliers_are_matched_one_to_one(outliers, found, omitted, invented):
    counts, _ = changed(0, 0, box=box(*outliers))
    assert (counts["outliers_found"], counts["outliers_omitted"], counts["outliers_invented"]) == (found, omitted, invented)


@pytest.mark.parametrize("want, have, found", [([60, 63], [61.5], 1), ([60], [59, 61], 1), ([60, 63], [61.5, 64], 2), ([], [1], 0)])
def test_one_mark_is_used_for_one_pair_only(want, have, found):
    assert len(bench._pairs(want, have, 2)) == found


def test_a_box_that_is_left_out_loses_its_parts_and_outliers():
    for missing in (None, {}):
        counts, _ = changed(0, 0, box=missing)
        assert (counts["outliers_omitted"], counts["box_parts_close"], counts["estimated_close"]) == (3, 4, 2)
    counts, _ = changed(0, 1, box=box(60, q1=23, high=None))  # an outlier that is not there, one part wrong, one missing
    assert (counts["outliers_invented"], counts["outliers_omitted"], counts["box_parts_close"]) == (1, 0, 6)


@pytest.mark.parametrize("values, right", [({"label": "12.5"}, 0), ({"value": 125}, 0), ({"label": " 12,5 "}, 1),
                                           ({"basis": "estimated", "label": None}, 0)])
def test_a_printed_value_needs_the_number_and_its_text(values, right):
    assert changed(1, 0, **values)[0]["printed_right"] == right


def test_estimated_values_may_be_off_by_two_percent_of_the_axis():
    for value, close in ((32, 1), (32.1, 0), (28, 1), (None, 0)):
        counts, errors = changed(0, 0, value=value, basis="estimated" if value else "unreadable")
        assert counts["estimated_close"] == 1 + close  # the other box is right
        assert errors == ([pytest.approx(abs(value - 30) / 100), 0] if value else [0])


def test_an_invented_value_is_not_admitted():
    counts, _ = changed(1, 1, value=5, basis="estimated")
    assert counts["unreadable_admitted"] == 0 and counts["points_invented"] == 1


def test_names_and_values_are_scored_apart():
    north, south = (s["points"] for s in TRUTH["series"])
    counts, _ = score(("Nord", north), ("South", south))  # one wrong name: its values still count
    assert (counts["series_right"], counts["estimated_close"], counts["outliers_found"]) == (1, 2, 3)
    counts, _ = score(("South", south), ("North", north))  # another order is no error
    assert counts["series_right"] == 2 and counts["printed_right"] == 1
    counts, _ = score(("North", north))
    assert (counts["series_right"], counts["categories_right"], counts["printed_right"]) == (1, 2, 0)
    renamed = [north[0] | {"category": "Z"}, north[1]]
    counts, _ = score(("North", renamed), ("South", south))
    assert (counts["categories_right"], counts["estimated_close"], counts["points_invented"]) == (3, 1, 1)


# --- exact numbers, errors and omissions of box plots ---------------------------------

def detail(*series, **changes):
    chart = answer(*series)["charts"][0] | changes
    return bench.detail(TRUTH_BOXES, SPAN, [chart] if series else [])


TRUTH_BOXES = answer(("North", [point("A", 30, box=box(60, 70, 90)), point("B", 30, box=box())]),
                     ("South", [point("A", 12.5, "printed", "12,5", box(5, low=8, q1=10, q3=20))]))["charts"][0] | {"unit": "days"}


def row(known, exact, omitted=0, misread=0, invented=0, errors=()):
    return {"known": known, "exact": exact, "omitted": omitted, "misread": misread, "invented": invented,
            "errors": pytest.approx(list(errors))}


def test_a_perfect_answer_is_exact_in_every_part():
    assert detail(*((s["name"], s["points"]) for s in TRUTH_BOXES["series"]), unit="days") == {
        "title": row(1, 1), "unit": row(1, 1), "series name": row(2, 2), "category": row(3, 3),
        "median, printed": row(1, 1, errors=[0]), "median, estimated": row(2, 2, errors=[0, 0]),
        **{k: row(3, 3, errors=[0, 0, 0]) for k in chart_reader.BOX_PARTS}, "outliers": row(4, 4, errors=[0] * 4)}


def test_exact_numbers_errors_and_omissions_are_told_apart():
    found = detail(("North", [point("A", 31, box=box(60, 71.5, q1=15, high=None)), point("B", 30, box=box(80))]),
                   ("Sud", [point("A", 12.5, "printed", "12.5", box(9, low=8, q1=10, q3=20))]), title="Other")
    assert found["title"] == row(1, 0) and found["unit"] == row(1, 0, omitted=1) and found["series name"] == row(2, 1)
    assert found["median, estimated"] == row(2, 1, errors=[.01, 0])
    assert found["median, printed"] == row(1, 0, errors=[0])   # the right number, with another text than the printed one
    assert found["q1"] == row(3, 2, errors=[.05, 0, 0])
    assert found["whisker_high"] == row(3, 2, omitted=1, errors=[0, 0])
    # A: 60 is exact, 70 is off by 1.5, and 90 is left out. B: 80 is not in the picture. South: 5 was read as 9.
    assert found["outliers"] == row(4, 1, omitted=1, misread=1, invented=1, errors=[0, .015])


def test_what_is_not_answered_is_omitted():
    assert detail()["outliers"] == row(4, 0, omitted=4) and detail()["q3"] == row(3, 0, omitted=3)
    seen = detail(("North", [point("A", 30, box=box(60, None, None))]))  # two marks that the reader saw and could not read
    assert seen["outliers"] == row(4, 1, omitted=3, errors=[0]) and seen["median, estimated"] == row(2, 1, omitted=1, errors=[0])


# --- inputs ------------------------------------------------------------------------

@pytest.fixture(scope="module")
def made():
    return bench.charts()


def test_the_inputs_are_the_same_every_time_and_well_formed(made):
    assert bench.digest(made) == bench.digest(bench.charts()) and len({c.name for c in made}) == len(made)
    kinds = {c.truth["chart_type"] for c in made}
    assert kinds == {"box plot", "bar", "line", "pie"}
    for c in [*made, *bench.small()]:
        assert chart_reader.validate({"charts": [c.truth], "confidence": 1}) == []
        assert c.picture.width * c.picture.height <= 1300 * 1300  # sent as it is, not made smaller


def test_the_known_answer_is_really_in_the_picture(made):
    """Every mark can be told from its neighbours, and is beyond its whisker. Otherwise the benchmark blames the reader."""
    boxes = 0
    for c in [*made, *bench.small()]:
        for p in (p for s in c.truth["series"] for p in s["points"] if p["box"]):
            b, boxes = p["box"], boxes + 1
            assert b["whisker_low"] < b["q1"] < p["value"] < b["q3"] < b["whisker_high"]
            reach = 1.5 * (b["q3"] - b["q1"])
            marks = sorted([b["whisker_low"], *b["outliers"], b["whisker_high"]])
            assert all(y - x > 0.02 * c.span for x, y in zip(marks, marks[1:]))
            assert all(o < b["q1"] - reach or o > b["q3"] + reach for o in b["outliers"])
            assert b["q1"] - reach <= b["whisker_low"] and b["whisker_high"] <= b["q3"] + reach
    assert boxes >= 50


def test_the_small_set_is_the_same_every_time_and_covers_what_it_should():
    small = bench.small()
    assert bench.digest(small) == bench.digest(bench.small()) and len({c.name for c in small}) == len(small) == 4
    assert {len(c.truth["series"]) for c in small} == {1, 2, 3}
    points = [(p, c.span) for c in small for s in c.truth["series"] for p in s["points"]]
    assert {p["basis"] for p, _ in points} == {"printed", "estimated"}
    assert min(len(p["box"]["outliers"]) for p, _ in points) == 0 and max(len(p["box"]["outliers"]) for p, _ in points) >= 4
    for p, span in points:  # on a whole percent of the axis, so that a careful reader can hit the number
        for v in (p["value"], *(p["box"][k] for k in chart_reader.BOX_PARTS), *p["box"]["outliers"]):
            assert v / span * 100 == pytest.approx(round(v / span * 100), abs=1e-6)


def test_the_answer_format_has_a_place_for_everything_that_is_known(made):
    """The baseline of 2026-12-14 lost all outliers, box ends and whiskers here."""
    for c in made:
        counts, errors = bench.score(c.truth, c.span, bench.perfect(c))
        assert all(counts[got] == counts[total] for got, total in bench.TOTALS.items() if got != "outliers_omitted"), c.name
        assert not (counts["outliers_omitted"] or counts["outliers_invented"] or counts["points_invented"] or any(errors))


# --- the command -------------------------------------------------------------------

def test_the_format_is_measured_with_the_real_check_and_conversion(made, capsys, monkeypatch):
    assert bench.main([]) == 0
    shown = capsys.readouterr().out
    assert "says nothing about DeepSeek" in shown and bench.digest(made)[:12] in shown
    monkeypatch.setattr(chart_reader, "validate", lambda output: ["refused"])
    with pytest.raises(ValueError, match="refused"):
        bench.main([])


def test_saved_answers_are_scored(made, tmp_path, capsys):
    """Answers that the owner collected, as get_task returns them. A chart without an answer is left out, not scored as wrong."""
    first = next(c for c in made if any(p["box"] and p["box"]["outliers"] for s in c.truth["series"] for p in s["points"]))
    total = sum(len(p["box"]["outliers"]) for s in first.truth["series"] for p in s["points"])
    path = tmp_path / f"{first.name}.json"
    for saved in ({"result": {"charts": [first.truth]}}, {"charts": [first.truth]}):
        path.write_text(json.dumps(saved))
        assert bench.main(["--answers", str(tmp_path)]) == 0
        shown = capsys.readouterr().out
        assert f"Answers for 1 of {len(made)} charts" in shown and f"outliers_found {total} of {total}" in shown
    path.write_text(json.dumps({"status": "FAILED", "result": {"charts": []}}))
    assert bench.main(["--answers", str(tmp_path)]) == 0
    assert f"outliers_omitted {total} of {total}" in capsys.readouterr().out
    path.write_text("{}")
    assert bench.main(["--answers", str(tmp_path)]) == 1 and first.name in capsys.readouterr().err
    path.unlink()
    assert bench.main(["--answers", str(tmp_path)]) == 1 and "no answer" in capsys.readouterr().err


def test_the_small_set_has_its_own_table(capsys):
    assert bench.main(["--small"]) == 0
    shown = capsys.readouterr().out
    assert "says nothing about DeepSeek" in shown and bench.digest(bench.small())[:12] in shown
    outliers = next(line for line in shown.splitlines() if line.startswith("outliers"))
    total = sum(len(p["box"]["outliers"]) for c in bench.small() for s in c.truth["series"] for p in s["points"])
    assert outliers.split()[1:6] == [str(total), str(total), "0", "0", "0"]


def test_the_pictures_can_be_written(made, tmp_path):
    assert bench.main(["--pictures", str(tmp_path)]) == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(f"{c.name}.png" for c in made)


def test_it_works_with_every_network_operation_denied():
    done = subprocess.run(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)", sys.executable,
                           "-m", "benchmarks.chart_pictures"], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and "outliers" in done.stdout, done.stderr[-500:]
