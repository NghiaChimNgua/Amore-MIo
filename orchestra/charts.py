"""Chart values stored in DOCX, XLSX and PPTX files.

All three formats keep a chart in the same kind of XML part, with a copy of the values that the chart shows.
Only that copy is read: nothing is calculated, and no value is taken from the drawing itself.
Used by extraction.py inside its child process. Chart text is untrusted document data.
"""

from __future__ import annotations

import math
from xml.etree import ElementTree

from openpyxl.styles.numbers import is_date_format
from openpyxl.utils.datetime import CALENDAR_MAC_1904, CALENDAR_WINDOWS_1900, from_excel

CHART = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
_TEXT = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
MAX_POINTS = 100_000  # per series; a small file can claim billions of points


def _number(text: str) -> int | float | str:
    for kind in (int, float):
        try:
            value = kind(text)
        except ValueError:
            continue
        if math.isfinite(value):
            return value
    return text  # an error value such as #N/A


def _rich_text(title) -> str | None:
    """The text of a title: typed, or copied from a cell."""
    if title is None:
        return None
    paragraphs = ["".join("\n" if e.tag == _TEXT + "br" else e.text or "" for e in p.iter()
                          if e.tag in (_TEXT + "t", _TEXT + "br")) for p in title.iter(_TEXT + "p")]
    typed = "\n".join(paragraphs).strip()
    return typed or title.findtext(f"{CHART}tx/{CHART}strRef/{CHART}strCache/{CHART}pt/{CHART}v")


def _points(level, numeric: bool) -> list:
    """The stored points in order; a gap in the stored data stays null."""
    found = {int(p.get("idx")): p.findtext(CHART + "v") for p in level.findall(CHART + "pt")}
    size = level.find(CHART + "ptCount")
    size = max([int(size.get("val")) if size is not None else 0, *(i + 1 for i in found)])
    if size > MAX_POINTS:
        raise ValueError("too many points")
    return [_number(found[i]) if numeric and found.get(i) is not None else found.get(i) for i in range(size)]


def _data(parent, epoch) -> dict | None:
    """One c:cat, c:val, c:xVal, c:yVal, c:bubbleSize or c:tx element: its cells, stored values and format."""
    source = next((e for e in parent if e.tag.endswith(("Ref", "Lit"))), None) if parent is not None else None
    if source is None:
        return None
    ref = source.findtext(CHART + "f")
    cache = source if source.tag.endswith("Lit") else next((e for e in source if e.tag.endswith("Cache")), None)
    if cache is None:
        return {"ref": ref, "values": []}
    if levels := cache.findall(CHART + "lvl"):  # several label rows, innermost first; an outer label spans its group
        rows = [_points(level, False) for level in levels]
        size = max(map(len, rows))
        for row in rows[1:]:
            row += [None] * (size - len(row))
            for i in range(1, size):
                row[i] = row[i - 1] if row[i] is None else row[i]
        rows[0] += [None] * (size - len(rows[0]))
        return {"ref": ref, "values": [list(labels) for labels in zip(*reversed(rows))]}
    values = _points(cache, source.tag.startswith(CHART + "num"))
    code = cache.findtext(CHART + "formatCode")
    if code and is_date_format(code):
        values = [from_excel(v, epoch).isoformat() if isinstance(v, (int, float)) else v for v in values]
    return {"ref": ref, "values": values} | ({"number_format": code} if code not in (None, "", "General") else {})


def _series(ser, epoch) -> tuple[dict, dict | None]:
    """One series, and its category labels apart, because the series of a chart usually share them."""
    name = ser.find(CHART + "tx")
    stored = _data(name, epoch)
    out = {"name": (stored["values"] or [None])[0] if stored else name.findtext(CHART + "v") if name is not None else None}
    for key, tag in (("values", "val"), ("x_values", "xVal"), ("values", "yVal"), ("sizes", "bubbleSize")):
        if data := _data(ser.find(CHART + tag), epoch):
            out[key] = data["values"]
            if data["ref"]:
                out[f"{key}_ref"] = data["ref"]
            if key == "values" and "number_format" in data:
                out["number_format"] = data["number_format"]
    return out, _data(ser.find(CHART + "cat"), epoch)


def _type_name(blob: bytes) -> str | None:
    from pptx.chart.chart import Chart
    from pptx.oxml import parse_xml
    try:
        return Chart(parse_xml(blob), None).chart_type.name
    except Exception:  # a chart type python-pptx does not know
        return None


def read(blob: bytes) -> tuple[dict, tuple[str, ...]]:
    """Return the chart as plain data, and warnings."""
    root = ElementTree.fromstring(blob)
    chart = root.find(CHART + "chart")
    area = chart.find(CHART + "plotArea")
    mac = root.find(CHART + "date1904")
    epoch = CALENDAR_MAC_1904 if mac is not None and mac.get("val", "1") in ("1", "true") else CALENDAR_WINDOWS_1900

    def setting(element, tag):
        found = element.find(CHART + tag)
        return found.get("val") if found is not None else None

    axes = {setting(a, "axId"): {"position": setting(a, "axPos"), "title": _rich_text(a.find(CHART + "title"))}
            for a in area if a.tag.endswith("Ax") and setting(a, "delete") not in ("1", "true")}
    plots, empty, total = [], 0, 0
    for plot in area:
        if not plot.tag.endswith("Chart"):
            continue
        series = [_series(s, epoch) for s in plot.findall(CHART + "ser")]
        total += len(series)
        empty += sum(not s.get("values") for s, _ in series)
        out = {"type": plot.tag.removeprefix(CHART).removesuffix("Chart"), "direction": setting(plot, "barDir"),
               "grouping": setting(plot, "grouping")}
        out = {k: v for k, v in out.items() if v}
        if used := [axes[a.get("val")] for a in plot.findall(CHART + "axId") if a.get("val") in axes]:
            out["axes"] = used
        labels = [c for _, c in series]
        shared = labels[0] if labels and all(c == labels[0] for c in labels) else None
        if shared:
            out["categories"] = shared
        out["series"] = [s if shared or not c else s | {"categories": c} for s, c in series]
        plots.append(out)
    notes = []
    if empty:
        notes.append(f"The file stores no values for {empty} of {total} series of this chart; nothing was read from the"
                     " cells they refer to.")
    return {"chart_type": _type_name(blob), "title": _rich_text(chart.find(CHART + "title")), "plots": plots}, tuple(notes)
