"""Charts that exist only as a picture: `uv run python -m benchmarks.chart_pictures`. PHASE3_PLAN.md 3.4 has the results.

It draws charts whose values are known, and scores answers against them. No provider is called.

- Without an option it scores a reader that makes no mistake and fills in every field that chart_reader.py asks for. What
  is lost then is lost by the answer format, whichever model reads the picture. It says nothing about DeepSeek.
- `--pictures DIR` writes the pictures. `--answers DIR` scores real answers to them: one file NAME.json for each
  picture, with the record of its task. Only the owner can get those, through the approval of every picture.
- `--small` uses four box plots instead of the 30 charts, and counts exact numbers, errors and omissions apart.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import cos, radians, sin
from pathlib import Path
from statistics import mean, median

from PIL import Image, ImageDraw, ImageFont

from benchmarks.scores import one_line
from orchestra.agents import chart_reader

SEED = 34
CLOSE = 0.02     # of the value axis: about 11 pixels here, a little more than the width of an outlier mark
WIDTH, HEIGHT, FINE = 1200, 720, 2  # drawn at twice the size, then made smaller, so that edges are smooth
LEFT, RIGHT, TOP, BOTTOM = 110, 1160, 100, 620
ARIAL = "/System/Library/Fonts/Supplemental/Arial.ttf"
COLORS = ((58, 110, 190), (225, 135, 45), (80, 160, 95), (170, 80, 150), (140, 140, 140), (200, 70, 70))
SUBJECTS = (("Downtime by machine", "hours", ["M1", "M2", "M3", "M4", "M5", "M6"], ["Plant A", "Plant B", "Plant C"]),
            ("Giá cước theo tuyến", "triệu đồng", ["Hà Nội", "Đà Nẵng", "Cần Thơ", "Hải Phòng", "Huế", "Vinh"],
             ["Đường bộ", "Đường biển", "Đường sắt"]),
            ("Delivery time by supplier", "days", ["Alpha", "Beta", "Gamma", "Delta", "Omega", "Sigma"], ["2023", "2024", "2025"]))


@dataclass(frozen=True)
class Chart:
    name: str
    case: str
    truth: dict        # a chart in the form of chart_reader's answer, with everything that the picture shows
    span: float        # length of the value axis
    picture: Image.Image


# --- what is drawn -----------------------------------------------------------------

def _box(rng: random.Random, span: float, marks: int, whole: bool) -> tuple[float, dict]:
    """Median and box with the usual rule: whiskers within 1.5 box lengths, outliers beyond. `whole`: every number is on a
    whole percent of the axis."""
    def at(share: float) -> float:
        return round(share, 2) if whole else share
    middle = at(rng.uniform(.3, .5))
    q1, q3 = at(middle - rng.uniform(.03, .07)), at(middle + rng.uniform(.03, .07))
    reach = 1.5 * (q3 - q1)
    low, high = at(q1 - reach * rng.uniform(.5, .9)), at(q3 + reach * rng.uniform(.5, .9))
    free = [v / 100 for v in range(2, 98, 3) if v / 100 < q1 - reach - .02 or v / 100 > q3 + reach + .02]
    outliers = sorted(at(v + rng.uniform(-.004, .004)) for v in rng.sample(free, min(marks, len(free))))
    middle, low, q1, q3, high, *outliers = (round(v * span, 3) for v in (middle, low, q1, q3, high, *outliers))
    return middle, {"whisker_low": low, "q1": q1, "q3": q3, "whisker_high": high, "outliers": outliers}


def _truth(rng: random.Random, kind: str, n: int, names: int, basis: str, span: float, marks: int | None,
           whole: bool = False) -> dict:
    title, unit, categories, series = SUBJECTS[n % len(SUBJECTS)]
    categories = categories[:4 if names > 1 or kind == "pie" else 6]
    comma = n % 3 == 1  # the Vietnamese way to write 12.5

    def point(category: str, share: float | None = None) -> dict:
        if kind == "box plot":
            value, box = _box(rng, span, rng.randint(0 if whole else 1, marks) if marks else 0, whole)
        else:
            value, box = share or round(rng.uniform(.1, .95) * span, 1), None
        label = f"{value:.1f}".replace(".", "," if comma else ".") if basis == "printed" else None
        return {"category": category, "value": None if basis == "unreadable" else value, "basis": basis, "label": label, "box": box}

    shares = [None] * len(categories)
    if kind == "pie":
        cuts = sorted(rng.sample(range(80, 920, 60), len(categories) - 1))
        shares = [(b - a) / 10 for a, b in zip([0, *cuts], [*cuts, 1000])]
    return {"title": title, "chart_type": kind, "x_axis": None, "y_axis": None if kind == "pie" else unit,
            "unit": "%" if kind == "pie" else unit, "notes": [],
            "series": [{"name": series[s] if names > 1 else None, "points": [point(c, v) for c, v in zip(categories, shares)]}
                       for s in range(names)]}


def _draw(truth: dict, span: float, small: bool, slices: list[float]) -> Image.Image:
    image = Image.new("RGB", (WIDTH * FINE, HEIGHT * FINE), "white")
    pen, black, grey = ImageDraw.Draw(image), (30, 30, 30), (205, 205, 205)

    def text(x: float, y: float, words: str, size: int = 20, anchor: str = "mm", **look) -> None:
        pen.text((x * FINE, y * FINE), words, font=ImageFont.truetype(ARIAL, size * FINE), fill=black, anchor=anchor, **look)

    def line(*xy: float, fill=black, width: int = 2) -> None:
        pen.line([v * FINE for v in xy], fill=fill, width=width * FINE)

    def shape(draw, x0: float, y0: float, x1: float, y1: float, **look) -> None:
        draw([v * FINE for v in (x0, y0, x1, y1)], **look)

    series, kind = truth["series"], truth["chart_type"]
    categories = [p["category"] for p in series[0]["points"]]
    text(WIDTH / 2, 36, truth["title"], 28)
    legend = categories if kind == "pie" else [s["name"] for s in series if s["name"]]
    for n, name in enumerate(legend):
        shape(pen.rectangle, 130 + 230 * n, 672, 152 + 230 * n, 694, fill=COLORS[n])
        text(162 + 230 * n, 683, name, 20, "lm")
    if kind == "pie":
        angle = -90.0
        for n, share in enumerate(slices):
            shape(pen.pieslice, 350, 90, 850, 590, start=angle, end=angle + share * 3.6, fill=COLORS[n], outline="white", width=4)
            if label := series[0]["points"][n]["label"]:
                middle = radians(angle + share * 1.8)
                text(600 + 165 * cos(middle), 340 + 165 * sin(middle), label + "%", 22)
            angle += share * 3.6
        return image.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)

    def y(value: float) -> float:
        return BOTTOM - (BOTTOM - TOP) * value / span
    for n in range(6):
        line(LEFT, y(span * n / 5), RIGHT, y(span * n / 5), fill=grey, width=1)
        text(LEFT - 12, y(span * n / 5), f"{span * n / 5:g}", 19, "rm")
    text(LEFT, TOP - 26, truth["unit"], 19)
    line(LEFT, TOP, LEFT, BOTTOM)
    line(LEFT, BOTTOM, RIGHT, BOTTOM)
    room, labels = (RIGHT - LEFT) / len(categories), []
    for c, category in enumerate(categories):
        text(LEFT + room * (c + .5), BOTTOM + 24, category)
    for s, one in enumerate(series):
        wide = room * .62 / len(series)
        before = None
        for c, p in enumerate(one["points"]):
            x = LEFT + room * (c + .5) + (0 if kind == "line" else wide * (s - (len(series) - 1) / 2))
            top, half = y(p["value"]), wide * .38
            if box := p["box"]:
                for end, side in ((box["whisker_low"], box["q1"]), (box["whisker_high"], box["q3"])):
                    line(x, y(end), x, y(side))
                    line(x - half / 2, y(end), x + half / 2, y(end))
                shape(pen.rectangle, x - half, y(box["q3"]), x + half, y(box["q1"]), fill=COLORS[s], outline=black, width=2 * FINE)
                line(x - half, top, x + half, top, width=3)
                for mark in box["outliers"]:
                    r, look = (2.5, {"fill": black}) if small else (4.5, {"outline": black, "width": 3})
                    shape(pen.ellipse, x - r, y(mark) - r, x + r, y(mark) + r, **look)
            elif kind == "bar":
                shape(pen.rectangle, x - half, top, x + half, BOTTOM, fill=COLORS[s])
            else:
                if before:
                    line(*before, x, top, fill=COLORS[s], width=3)
                shape(pen.ellipse, x - 5, top - 5, x + 5, top + 5, fill=COLORS[s])
                before = (x, top)
            if p["label"]:
                labels.append((x + half + 24, top, p["label"]) if p["box"] else (x, top - 18, p["label"]))
    for label in labels:  # last, so that no line crosses a number
        text(*label, 18, stroke_width=4 * FINE, stroke_fill="white")
    return image.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)


# (file name, case, chart type, charts, series, basis, most outliers of one box, small marks)
CASES = (("box", "box plot, one series", "box plot", 3, 1, "estimated", 5, False),
         ("box-series", "box plot, two series", "box plot", 3, 2, "estimated", 5, False),
         ("box-small", "box plot, small marks", "box plot", 3, 1, "estimated", 5, True),
         ("box-none", "box plot, no outliers", "box plot", 3, 1, "estimated", 0, False),
         ("bar", "bar, printed values", "bar", 3, 1, "printed", None, False),
         ("bar-series", "bar, two series, no values", "bar", 3, 2, "estimated", None, False),
         ("line", "line, printed values", "line", 3, 1, "printed", None, False),
         ("line-series", "line, three series, no values", "line", 3, 3, "estimated", None, False),
         ("pie", "pie, printed values", "pie", 3, 1, "printed", None, False),
         ("pie-none", "pie, no values", "pie", 3, 1, "unreadable", None, False))


def charts() -> list[Chart]:
    made = []
    for file, case, kind, count, names, basis, marks, small in CASES:
        for n in range(count):
            rng, span = random.Random(f"{SEED} {file} {n}"), (0.5, 200, 60)[n % 3] if kind == "box plot" else (50, 200, 60)[n % 3]
            # the size of a slice is drawn also when the known answer is that its value cannot be read
            drawn = _truth(rng, kind, n, names, "estimated" if basis == "unreadable" else basis, span, marks)
            truth = drawn
            if basis == "unreadable":
                truth = drawn | {"series": [s | {"points": [p | {"value": None, "basis": basis} for p in s["points"]]} for s in drawn["series"]]}
            slices = [p["value"] for p in drawn["series"][0]["points"]]
            made.append(Chart(f"{file}-{n + 1}", case, truth, span, _draw(truth, span, small, slices)))
    return made


# (file name, case, series, basis of the medians, length of the axis, small marks)
SMALL = (("small-1", "two series", 2, "estimated", 100, False),
         ("small-2", "one series, printed medians", 1, "printed", 50, False),
         ("small-3", "three series", 3, "estimated", 200, False),
         ("small-4", "two series, small marks", 2, "estimated", 10, True))


def small() -> list[Chart]:
    """Four box plots for real calls. A careful reader can hit their numbers, because each is on a whole percent of the axis."""
    made = []
    for n, (file, case, names, basis, span, little) in enumerate(SMALL):
        truth = _truth(random.Random(f"{SEED} {file}"), "box plot", n, names, basis, span, 5, whole=True)
        made.append(Chart(file, case, truth, span, _draw(truth, span, little, [])))
    return made


def digest(made: list[Chart]) -> str:
    total = hashlib.sha256()
    for c in made:
        total.update(json.dumps([c.name, c.case, c.truth, c.span], sort_keys=True).encode() + c.picture.tobytes())
    return total.hexdigest()


# --- scoring -----------------------------------------------------------------------

def _pairs(want: list[float], have: list[float], reach: float) -> list[float]:
    """As many pairs as possible, one to one, with at most `reach` between the two of a pair: the distance in each."""
    want, have, found = sorted(want), sorted(have), []
    while want and have:
        if abs(want[0] - have[0]) <= reach:
            found, want, have = [*found, abs(want[0] - have[0])], want[1:], have[1:]
        elif want[0] < have[0]:
            want = want[1:]
        else:
            have = have[1:]
    return found


def _name(value: str | None) -> str:
    return one_line(value or "")


def _matched(truth: dict, answered: list[dict]) -> tuple[Counter, list[tuple[dict, dict]]]:
    """Counts of the names, and each known point with the one of the answer that belongs to it, or {}. Only the first chart of
    an answer counts. A series with another name is compared with the one that is left at its place."""
    out, pairs = Counter(), []
    have = list(answered[0]["series"]) if answered else []
    matched = [next((h for h in have if _name(h.get("name")) == _name(s["name"])), None) for s in truth["series"]]
    out.update(series=len(matched), series_right=sum(m is not None for m in matched))
    left = [h for h in have if not any(h is m for m in matched)]
    matched = [m if m is not None else left.pop(0) if left else {"points": []} for m in matched]
    out["points_invented"] += sum(p.get("value") is not None for h in left for p in h["points"])
    for want, got in zip(truth["series"], matched):
        points = {}
        for p in got["points"]:
            if _name(p["category"]) in points or _name(p["category"]) not in {_name(w["category"]) for w in want["points"]}:
                out["points_invented"] += p.get("value") is not None
            else:
                points[_name(p["category"])] = p
        pairs += [(w, points.get(_name(w["category"]), {})) for w in want["points"]]
    out.update(categories=len(pairs), categories_right=sum(bool(p) for _, p in pairs))
    return out, pairs


def score(truth: dict, span: float, answered: list[dict]) -> tuple[dict, list[float]]:
    """Counts for one chart, and the error of each estimated value as a share of the value axis."""
    out = Counter({k: 0 for k in ("charts", "charts_answered", "series", "series_right", "categories", "categories_right", "printed",
                                  "printed_right", "estimated", "estimated_close", "unreadable", "unreadable_admitted", "box_parts",
                                  "box_parts_close", "outliers", "outliers_found", "outliers_omitted", "outliers_invented", "points_invented")})
    errors, reach = [], CLOSE * span + 1e-9
    names, pairs = _matched(truth, answered)
    out.update(names, charts=1, charts_answered=bool(answered))
    for w, p in pairs:
        value, box, marks = p.get("value"), p.get("box") or {}, []
        out[w["basis"]] += 1
        if w["basis"] == "printed":
            out["printed_right"] += value == w["value"] and _name(p.get("label")) == w["label"]
        elif w["basis"] == "unreadable":
            out["unreadable_admitted"] += bool(p) and value is None
            out["points_invented"] += value is not None
        elif value is not None:
            errors.append(abs(value - w["value"]) / span)
            out["estimated_close"] += abs(value - w["value"]) <= reach
        if w["box"]:
            marks = w["box"]["outliers"]
            out["box_parts"] += len(chart_reader.BOX_PARTS)
            out["box_parts_close"] += sum(box.get(k) is not None and abs(box[k] - w["box"][k]) <= reach for k in chart_reader.BOX_PARTS)
        read = [v for v in box.get("outliers") or [] if v is not None]
        found = len(_pairs(marks, read, reach))
        out.update(outliers=len(marks), outliers_found=found, outliers_omitted=len(marks) - found, outliers_invented=len(read) - found)
    return dict(out), errors


def detail(truth: dict, span: float, answered: list[dict]) -> dict[str, dict]:
    """Each part of the box plots of one chart: how many are known, exactly right and left out, and the error of every number
    that was read, as a share of the value axis.

    An outlier is compared with a mark of the answer within CLOSE, so a larger error cannot show up as an error. Without such
    a mark it is misread if the answer has another mark to spare for this box, and left out if not."""
    rows = {k: {"known": 0, "exact": 0, "omitted": 0, "misread": 0, "invented": 0, "errors": []} for k in (
        "title", "unit", "series name", "category", "median, printed", "median, estimated", *chart_reader.BOX_PARTS, "outliers")}
    names, pairs = _matched(truth, answered)
    for k in ("title", "unit"):
        told = answered[0].get(k) if answered else None
        rows[k].update(known=1, exact=int(_name(told) == _name(truth[k])), omitted=int(told is None))
    for k, count in (("series name", "series"), ("category", "categories")):
        rows[k].update(known=names[count], exact=names[f"{count}_right"])
    for w, p in pairs:
        box, printed = p.get("box") or {}, w["basis"] == "printed"
        known = {f"median, {w['basis']}": (w["value"], p.get("value")), **{k: (w["box"][k], box.get(k)) for k in chart_reader.BOX_PARTS}}
        for k, (value, read) in known.items():
            rows[k]["known"] += 1
            if read is None:
                rows[k]["omitted"] += 1
            else:
                rows[k]["errors"].append(abs(read - value) / span)
                rows[k]["exact"] += read == value and (not (printed and k.startswith("median")) or _name(p.get("label")) == w["label"])
        marks, read = w["box"]["outliers"], [v for v in box.get("outliers") or [] if v is not None]
        off = _pairs(marks, read, CLOSE * span + 1e-9)
        misread = min(len(marks), len(read)) - len(off)
        for k, more in (("known", len(marks)), ("exact", off.count(0)), ("omitted", len(marks) - len(off) - misread),
                        ("misread", misread), ("invented", len(read) - len(off) - misread), ("errors", [v / span for v in off])):
            rows["outliers"][k] += more
    return rows


def _asked(known: object, form: object) -> object:
    """Of what is known, only the fields that the answer format asks for."""
    if isinstance(form, dict) and isinstance(known, dict):
        return {k: _asked(known.get(k), form[k]) for k in form}
    if isinstance(form, list) and isinstance(known, list):
        return [_asked(v, form[0]) for v in known]
    return known


def perfect(chart: Chart) -> list[dict]:
    """The answer of a reader without mistakes, after the real check and conversion."""
    output = _asked({"charts": [chart.truth], "confidence": 1}, chart_reader.SCHEMA)
    if problems := chart_reader.validate(output):
        raise ValueError(f"{chart.name}: {problems[0]}")
    return chart_reader.to_result(output, "benchmark", "image:1")["charts"]


# --- the command -------------------------------------------------------------------

TOTALS = {"charts_answered": "charts", "series_right": "series", "categories_right": "categories", "printed_right": "printed",
          "estimated_close": "estimated", "unreadable_admitted": "unreadable", "box_parts_close": "box_parts",
          "outliers_found": "outliers", "outliers_omitted": "outliers"}


def report(scored: list[tuple[Chart, dict, list[float]]]) -> str:
    groups, errors = defaultdict(Counter), defaultdict(list)
    for chart, counts, off in scored:
        for group in (chart.case, "ALL"):
            groups[group].update(counts)
            errors[group] += off
    rows = []
    for group in [*dict.fromkeys(c.case for c, *_ in scored), "ALL"]:
        counts = groups[group]
        shown = [f"{k} {counts[k]} of {counts[total]}" for k, total in TOTALS.items() if counts[total]]
        shown += [f"{k} {counts[k]}" for k in ("outliers_invented", "points_invented") if counts[k]]
        if errors[group]:
            shown.append(f"error of estimated values: median {median(errors[group]):.1%}, largest {max(errors[group]):.1%} of the axis")
        rows.append(f"{group:30} " + ", ".join(shown))
    return "\n".join(rows)


def table(details: list[dict[str, dict]]) -> str:
    """The sum of several charts. `omitted`: no number in the answer."""
    lines = [f"{'part':18}  known  exact  omitted  misread  invented  mean, median and largest error in % of the axis"]
    for part in details[0]:
        rows = [d[part] for d in details]
        counts = [sum(r[k] for r in rows) for k in ("known", "exact", "omitted", "misread", "invented")]
        errors = [e for r in rows for e in r["errors"]]
        off = f"{mean(errors):.2%}  {median(errors):.2%}  {max(errors):.1%}" if errors else ""
        lines.append("{:18}  {:5}  {:5}  {:7}  {:7}  {:8}  {}".format(part, *counts, off).rstrip())
    return "\n".join(lines)


def _saved(folder: Path, made: list[Chart]) -> list[tuple[Chart, list[dict]]]:
    out = []
    for chart in made:
        path = folder / f"{chart.name}.json"
        if path.is_file():
            record = json.loads(path.read_text(encoding="utf-8"))
            record = (record["result"] or {"charts": []}) if "result" in record else record
            if "charts" not in record or chart_reader.validate({"charts": record["charts"], "confidence": 1}):
                raise ValueError(f"{path.name} holds no chart answer")
            out.append((chart, record["charts"]))
    if not out:
        raise ValueError("there is no answer in this folder: the files must have the names of the pictures, such as box-1.json")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m benchmarks.chart_pictures", description="Score the reading of chart pictures")
    chosen = parser.add_mutually_exclusive_group()
    chosen.add_argument("--pictures", type=Path, metavar="DIR", help="write the pictures to this folder")
    chosen.add_argument("--answers", type=Path, metavar="DIR", help="score the saved answers in this folder")
    parser.add_argument("--small", action="store_true", help="four box plots, with exact numbers, errors and omissions apart")
    args = parser.parse_args(argv)
    made = small() if args.small else charts()
    if args.pictures:
        for chart in made:
            chart.picture.save(args.pictures / f"{chart.name}.png")
        print(f"{len(made)} pictures written. Inputs {digest(made)[:12]}.")
        return 0
    if args.answers:
        try:
            answers = _saved(args.answers, made)
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        print(f"Answers for {len(answers)} of {len(made)} charts. Charts without an answer are left out.")
    else:
        answers = [(chart, perfect(chart)) for chart in made]
        print(f"A reader without mistakes, {len(made)} charts: what the answer format keeps. This says nothing about DeepSeek.")
    print(report([(chart, *score(chart.truth, chart.span, answer)) for chart, answer in answers]))
    if args.small:
        print(table([detail(chart.truth, chart.span, answer) for chart, answer in answers]))
    print(f"An estimated value or outlier is close within {CLOSE:.0%} of the value axis. Inputs {digest(made)[:12]}, 0 provider calls.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
