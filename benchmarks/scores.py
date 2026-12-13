"""Compare what the pipeline returned with what is known to be in the file. Counts only, never a rate or a total score.

PHASE7_PLAN.md says what each count means. `units` are the document units of one import.
"""

from __future__ import annotations

import json
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher

from orchestra.tables import UNREADABLE


def one_line(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def edits(a: str, b: str) -> int:
    """Levenshtein distance."""
    if a == b:
        return 0
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        before, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            before, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, before + (x != y))
    return row[-1]


def text(truth: dict[str, str], units: list[dict]) -> dict:
    """`truth` maps each locator to its text."""
    got = {u["locator"]: u["content"] for u in units if u["unit_type"] in ("page_text", "text", "cell")}
    out = Counter(lines=0, lines_exact=0, characters=0, character_edits=0)
    for locator in truth | got:
        want, have = ([one_line(line) for line in side.get(locator, "").splitlines() if line.strip()] for side in (truth, got))
        out["lines"] += len(want)
        out["lines_exact"] += sum(m.size for m in SequenceMatcher(None, want, have, autojunk=False).get_matching_blocks())
        out["characters"] += len("\n".join(want))
        out["character_edits"] += edits("\n".join(want), "\n".join(have))
    return dict(out)


def ocr(truth: list[tuple[float, str]], units: list[dict]) -> dict:
    """`truth` holds each line with the height of its middle, as a share of the page from the top."""
    regions = defaultdict(list)
    for u in units:
        if u["unit_type"] == "ocr_region":
            content = json.loads(u["content"])
            x, y, _, height = content["bounding_box"]
            nearest = min(range(len(truth)), key=lambda n: abs(truth[n][0] - (1 - y - height / 2)))
            regions[nearest].append((x, content["text"] or "", bool(u["warnings"])))
    out = Counter(lines=0, lines_exact=0, characters=0, character_edits=0, numbers=0, numbers_exact=0, lines_wrong_unmarked=0)
    for n, (_, line) in enumerate(truth):
        want, have = one_line(line), one_line(" ".join(part for _, part, _ in sorted(regions[n])))
        numbers, read = (Counter(w.strip(".,;:") for w in side.split() if any(ch.isdigit() for ch in w)) for side in (want, have))
        out.update(lines=1, lines_exact=want == have, characters=len(want), character_edits=edits(want, have),
                   numbers=numbers.total(), numbers_exact=(numbers & read).total(),
                   lines_wrong_unmarked=want != have and not any(marked for *_, marked in regions[n]))
    return dict(out)


def tables(truth: dict[str, list | None], units: list[dict]) -> dict:
    """`truth` maps a table, or the page it is on, to its rows. None means that there is no table."""
    out = Counter(tables=0, tables_found=0, tables_exact=0, tables_extra=0, cells=0, cells_exact=0,
                  cells_marked_unreadable=0, cells_wrong_unmarked=0, cells_missing=0)
    got = {}
    for u in units:
        if u["unit_type"] == "table":
            place = u["locator"].partition("/table:")[0]
            if truth.get(place) is None or place in got:
                out["tables_extra"] += 1
            else:
                got[place] = [[None if cell is None else one_line(cell) for cell in row] for row in json.loads(u["content"])]
    for place, rows in truth.items():
        if rows is None:
            continue
        size = sum(map(len, rows))
        out.update(tables=1, cells=size)
        if place not in got:
            out["cells_missing"] += size
            continue
        have = got[place]
        out.update(tables_found=1, tables_exact=have == rows)
        for r, row in enumerate(rows):
            for c, cell in enumerate(row):
                found = have[r][c] if r < len(have) and c < len(have[r]) else ...
                marked = isinstance(found, str) and UNREADABLE in found
                out["cells_exact" if found == cell else "cells_marked_unreadable" if marked else "cells_wrong_unmarked"] += 1
    return dict(out)


def charts(truth: dict[str, dict], units: list[dict]) -> dict:
    """`truth` maps the place of a chart to its title, categories and series. A missing value is None."""
    got = {u["locator"]: json.loads(u["content"]) for u in units if u["unit_type"] == "chart_metadata"}
    out = Counter(charts=0, charts_found=0, values=0, values_exact=0, labels=0, labels_exact=0)
    for place, want in truth.items():
        have = got.get(place) or {}
        plots = have.get("plots") or [{}]
        series = {s.get("name"): s.get("values", []) for plot in plots for s in plot.get("series", [])}
        labels = [want["title"], *want["categories"], *want["series"]]
        read = [have.get("title"), *_padded((plots[0].get("categories") or {}).get("values", []), len(want["categories"])),
                *(name if name in series else ... for name in want["series"])]
        out.update(charts=1, charts_found=bool(have), labels=len(labels),
                   labels_exact=sum(a == b for a, b in zip(labels, read, strict=True)))
        for name, values in want["series"].items():
            found = _padded(series.get(name, []), len(values))
            out.update(values=len(values), values_exact=sum(a == b for a, b in zip(values, found, strict=True)))
    return dict(out)


def _padded(values: list, size: int) -> list:
    """Filled up with something that equals no value, so that a lost value is not taken for a gap."""
    return [*values, *[...] * size][:size]
