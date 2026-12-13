"""Rows and columns of tables in PDF pages and scans, worked out on this Mac.

Two methods. Ruled tables come from the lines drawn on a digital PDF page (pdfplumber). Tables without lines come
from text that stands in the same columns over several rows; this also serves OCR regions. Cell text is copied,
never corrected. A layout that does not give clear columns is reported as unclear instead of guessed.
Used by extraction.py inside its child process. Table text is untrusted document data.
"""

from __future__ import annotations

import contextlib
import math
import re
import signal
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import pairwise
from pathlib import Path
from statistics import median
from typing import Callable

RULED, ALIGNED, BOTH = "ruled lines", "text positions", "ruled lines and text positions"
_AMOUNT = re.compile(r"[-−(]?\D?\d[\d.,]*%?\)?")
_SPACED = re.compile(r"\D{0,2}\d{1,3}(?: \d{3})+\D{0,2}")
UNREADABLE = "[unreadable]"  # something is printed there, but it could not be read
MIN_ROWS = 3         # rows that fill every column, before aligned text counts as a table
MIN_CELLS = 4        # in the grid of a scan; fewer are frames and boxes
MIN_DRAWINGS = 3     # shapes outside tables, before a page is reported as having a drawing
SNAP, JOIN = 0.006, 0.01  # for scans, as a share of the page width: pieces of one line, and gaps in it
COLUMN_GAP = 1.0     # in text heights: a wider gap between words starts a new cell
SCAN_GAP = 0.6       # the same inside one OCR region; two close cells can be one region


@dataclass
class Table:
    rows: list[list[str | None]]  # null: covered by a merged cell; "": empty
    merged: list[str]
    box: tuple[float, float, float, float]  # left, top, right, bottom; from the top-left corner
    basis: str
    parts: list[int] = field(default_factory=list)  # scans only: the segments used
    rotated: bool = False
    beside: bool = False  # something unread is printed to the left or right


@dataclass
class Page:
    tables: list[Table]
    unclear: int  # table-like layouts that were not rebuilt
    drawings: bool = False


@dataclass(frozen=True)
class Segment:
    """One piece of text on a page, measured from the top-left corner."""
    x0: float
    top: float
    x1: float
    bottom: float
    text: str
    number: int = 0
    words: tuple[Segment, ...] = ()  # when joined from several

    @property
    def middle(self) -> float:
        return (self.top + self.bottom) / 2

    @property
    def height(self) -> float:
        return self.bottom - self.top


class OutOfTime(BaseException):  # not an Exception, so no parser can swallow it
    pass


@contextlib.contextmanager
def time_limit(seconds: float):
    def stop(*_):
        raise OutOfTime
    before = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, max(seconds, 0.001))
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


class Budget:
    """The time that all scanned pages of a document share for table work, and the moment when it ends in any case."""

    def __init__(self, seconds: float, until: float = math.inf):
        self.seconds, self.until = seconds, until

    def left(self) -> float:
        return min(self.seconds, self.until - time.monotonic())

    @contextlib.contextmanager
    def spend(self, at_most: float):
        """Run table work for at most this long. Raises OutOfTime, at once if nothing is left."""
        if self.left() <= 0:
            raise OutOfTime
        started = time.monotonic()
        try:
            with time_limit(min(at_most, self.left())):
                yield
        finally:
            self.seconds -= time.monotonic() - started


# --- ruled lines -----------------------------------------------------------------

def _has_table(rows: list[list[str | None]]) -> bool:
    """Two rows with cells side by side, and text in two columns. Boxes around lines of text have neither."""
    return (sum(any(row) and sum(cell is not None for cell in row) > 1 for row in rows) >= 2
            and sum(any(col) for col in zip(*rows)) >= 2)


def _homes(words: list[Segment], cells: list[tuple]) -> tuple[list[tuple | None], bool]:
    """The cell of each word, and whether every word has one and no line of the grid cuts through a word."""
    homes, clear = [], True
    for w in words:
        home = next((c for c in cells if c[0] <= (w.x0 + w.x1) / 2 <= c[2] and c[1] <= w.middle <= c[3]), None)
        clear &= home is not None and w.x0 > home[0] - w.height and w.x1 < home[2] + w.height
        homes.append(home)
    return homes, clear


def _merged(cells: list[tuple], lefts: list[float], tops: list[float]) -> list[str]:
    """Cells that cover more than one row or column, such as R1C2:R1C4."""
    merged = []
    for x0, top, x1, bottom in sorted(cells, key=lambda c: (c[1], c[0])):
        r, c = tops.index(top) + 1, lefts.index(x0) + 1
        last_r, last_c = r + sum(top < t < bottom for t in tops), c + sum(x0 < x < x1 for x in lefts)
        if (last_r, last_c) != (r, c):
            merged.append(f"R{r}C{c}:R{last_r}C{last_c}")
    return merged


# --- text in columns -------------------------------------------------------------

def _lines(segments: list[Segment]) -> list[list[Segment]]:
    lines: list[list[Segment]] = []
    for s in sorted(segments, key=lambda s: s.middle):
        if lines and abs(s.middle - median(o.middle for o in lines[-1])) < 0.5 * min(s.height, lines[-1][0].height):
            lines[-1].append(s)
        else:
            lines.append([s])
    return [sorted(line, key=lambda s: s.x0) for line in lines]


def _join(words: list[Segment], gap: float, within_region: bool = False) -> list[Segment]:
    """Words joined up to the gaps that separate columns; `gap` is in text heights."""
    out: list[Segment] = []
    for line in _lines(words):
        for n, w in enumerate(line):
            last = out[-1] if n else None
            if last and w.x0 - last.x1 <= gap * min(w.height, last.height) and (w.number == last.number or not within_region):
                out[-1] = Segment(last.x0, min(last.top, w.top), w.x1, max(last.bottom, w.bottom), f"{last.text} {w.text}",
                                  w.number, (last.words or (last,)) + (w,))
            else:
                out.append(w)
    return out


def _on_page(tables: list[Table], left: float, top: float, width: float, height: float) -> list[Table]:
    """In reading order, with boxes as fractions of the page."""
    tables.sort(key=lambda t: (t.box[1], t.box[0]))
    for t in tables:
        t.box = ((t.box[0] - left) / width, (t.box[1] - top) / height, (t.box[2] - left) / width, (t.box[3] - top) / height)
    return tables


def _numbers_apart(line: list[Segment]) -> list[Segment]:
    """Numbers of neighbouring columns can stand so close that they were joined. "1 234 567" stays one number."""
    out: list[Segment] = []
    for s in line:
        joined = len(s.words) > 1 and all(_AMOUNT.fullmatch(w.text) for w in s.words) and not _SPACED.fullmatch(s.text)
        out += s.words if joined else (s,)
    return out


def _with_currency(line: list[Segment]) -> list[Segment]:
    """Accounts often set the currency sign apart from its number: keep the two in one cell."""
    out: list[Segment] = []
    for s in line:
        if out and all(unicodedata.category(ch) == "Sc" for ch in out[-1].text):
            sign = out.pop()
            s = replace(s, x0=sign.x0, text=f"{sign.text} {s.text}")
        out.append(s)
    return out


def _blocks(lines: list[list[Segment]]) -> list[list[list[Segment]]]:
    """Runs of lines with two or more segments. Up to two single ones may lie between: wrapped text or a subheading."""
    blocks, block = [], []
    height = median(s.height for line in lines for s in line) if lines else 0
    for line in lines:
        gap = line[0].top - max(s.bottom for s in block[-1]) if block else 0
        if block and (gap > 2.5 * height or len(line) == 1 and all(len(b) == 1 for b in block[-2:])):
            blocks.append(block)
            block = []
        if block or len(line) > 1:
            block.append(line)
    blocks.append(block)
    for b in blocks:
        while b and len(b[-1]) == 1:
            b.pop()
    return [b for b in blocks if b]


def _is_number(text: str) -> bool:
    signs = [ch for ch in text if ch.isalnum()]
    return bool(signs) and 2 * sum(ch.isdigit() for ch in signs) >= len(signs)


def _columns(lines: list[list[Segment]]) -> list[tuple[float, float]] | None | bool:
    """Left and right edge of each column; None if the lines only look like a table; False if they are no table."""
    counts = Counter(len(line) for line in lines if len(line) > 1)
    # The widest rows show every column. The most common ones may not: a scan can lose cells, and cells can be empty.
    width = max((n for n in counts if counts[n] >= MIN_ROWS), default=0)
    full = [line for line in lines if len(line) == width]
    if not full:
        return None if sum(n for k, n in counts.items() if k > 2) >= MIN_ROWS else False
    cells = [s.text for line in full for s in line[1:]]
    numbers = 2 * sum(map(_is_number, cells)) >= len(cells)
    if not numbers and (width < 3 or median(map(len, cells)) > 25):  # text set in columns, not a table
        return False
    columns = [(min(line[i].x0 for line in full), max(line[i].x1 for line in full)) for i in range(width)]
    return None if any(left[1] >= right[0] for left, right in pairwise(columns)) else columns


def _rebuild(block: list[list[Segment]], has_ink: Callable[..., bool]) -> Table | None | bool:
    """The block as a table; None and False as in _columns."""
    columns = _columns(block)
    if not columns:
        return columns
    full = [line for line in block if len(line) == len(columns)]

    def unread(left: float, right: float) -> bool:
        return sum(has_ink((left, min(s.top for s in line), right, max(s.bottom for s in line)), tall=True)
                   for line in full) >= MIN_ROWS
    if any(unread(left[1], right[0]) for left, right in pairwise(columns)):
        return None  # OCR missed a whole column
    rows, merged = [], []
    for r, line in enumerate(block, 1):
        row: list[str | None] = [""] * len(columns)
        for s in line:
            hit = [i for i, (x0, x1) in enumerate(columns) if s.x0 < x1 and s.x1 > x0]
            if not hit or row[hit[0]] is None:
                return None  # between two columns, or on top of a merged cell
            if row[hit[0]] and _is_number(row[hit[0]]) and _is_number(s.text):
                return None  # two numbers in one cell: a column is missing
            row[hit[0]] = f"{row[hit[0]]} {s.text}".strip()
            if len(hit) > 1:
                if any(row[i] for i in hit[1:]):
                    return None
                row[hit[0] + 1:hit[-1] + 1] = [None] * (len(hit) - 1)
                merged.append(f"R{r}C{hit[0] + 1}:R{r}C{hit[-1] + 1}")
        top, bottom = min(s.top for s in line), max(s.bottom for s in line)
        rows.append([UNREADABLE if text == "" and has_ink((x0, top, x1, bottom)) else text
                     for text, (x0, x1) in zip(row, columns)])
    used = [s for line in block for s in line]
    return Table(rows, merged, (min(s.x0 for s in used), min(s.top for s in used), max(s.x1 for s in used),
                                max(s.bottom for s in used)), ALIGNED, [s.number for s in used],
                 beside=unread(0, columns[0][0]) or unread(columns[-1][1], math.inf))


def _text_lines(segments: list[Segment]) -> list[list[Segment]]:
    return [_with_currency(_numbers_apart(line)) for line in _lines(segments)]


def _split(cells: list[tuple], segments: list[Segment]) -> list[tuple]:
    """Many grids have no line between some columns. Cut their cells where the text shows clear columns."""
    out = []
    for x0, x1 in {(c[0], c[2]) for c in cells}:
        column = [c for c in cells if (c[0], c[2]) == (x0, x1)]
        own = [[s for s in segments if x0 <= (s.x0 + s.x1) / 2 <= x1 and c[1] <= s.middle <= c[3]] for c in column]
        cuts = [(left[1] + right[0]) / 2 for left, right in pairwise(_columns(_text_lines(sum(own, []))) or ())]
        for c, texts in zip(column, own):
            edges = [x0, *(x for x in cuts if not any(s.x0 < x < s.x1 for s in texts)), x1]
            out += [(left, c[1], right, c[3]) for left, right in pairwise(edges)]
    return out


def aligned(segments: list[Segment], has_ink: Callable[..., bool] = lambda box, tall=False: False) -> tuple[list[Table], int]:
    """Tables without ruled lines, and the number of table-like layouts whose columns are not clear."""
    found = [_rebuild(block, has_ink) for block in _blocks(_text_lines(segments))]
    return [t for t in found if t], sum(t is None for t in found)


# --- scans -----------------------------------------------------------------------

def grids(lines: list[tuple], width: float) -> list[list[tuple]]:
    """The cells of each ruled table in a scan, from pieces of its lines (left, top, right, bottom)."""
    from pdfplumber import table
    edges = []
    for x0, top, x1, bottom in lines:
        flat = x1 - x0 > bottom - top
        if flat:
            top = bottom = (top + bottom) / 2
        else:
            x0 = x1 = (x0 + x1) / 2
        edges.append({"x0": x0, "x1": x1, "top": top, "bottom": bottom, "width": x1 - x0, "height": bottom - top,
                      "orientation": "h" if flat else "v", "object_type": "line"})
    # A tilted line is a staircase of pieces, so pieces this close together are one line.
    snap, join = SNAP * width, JOIN * width
    edges = table.merge_edges(edges, snap, snap, join, join)
    cells = table.intersections_to_cells(table.edges_to_intersections(edges, snap, snap))
    return [grid for grid in table.cells_to_tables(cells) if len(grid) >= MIN_CELLS]


def read_scan(scan) -> Page:
    """Tables of one scanned page: by their ruled lines where there are any, and by text positions elsewhere."""
    found, unclear = [], 0
    width, height = scan.size
    regions = [Segment(x * width, (1 - y - h) * height, (x + w) * width, (1 - y) * height, text or UNREADABLE, n)
               for n, (text, _, (x, y, w, h), _) in enumerate(scan.regions)]
    if not regions or not scan.grids and sum(len(line) > 1 for line in _lines(regions)) < MIN_ROWS:
        return Page([], 0)
    rest = [Segment(x0, top, x1, bottom, text, n) for n, text, x0, top, x1, bottom in scan.words()]
    for grid in scan.grids:
        box = (min(c[0] for c in grid), min(c[1] for c in grid), max(c[2] for c in grid), max(c[3] for c in grid))
        inside, outside = [], []
        for s in rest:
            (inside if box[0] <= (s.x0 + s.x1) / 2 <= box[2] and box[1] <= s.middle <= box[3] else outside).append(s)
        cells = _split(grid, _join(inside, SCAN_GAP, within_region=True))
        lefts, tops = (sorted({cell[i] for cell in cells}) for i in (0, 1))
        content: dict[tuple, list[Segment]] = {cell: [] for cell in cells}
        homes, clear = _homes(inside, cells)
        for s, home in zip(inside, homes):
            if home:
                content[home].append(s)
        rows: list[list[str | None]] = [[None] * len(lefts) for _ in tops]
        for cell, parts in content.items():
            text = "\n".join(" ".join(s.text for s in line) for line in _lines(parts))
            rows[tops.index(cell[1])][lefts.index(cell[0])] = text or UNREADABLE * scan.has_ink(cell)
        if _has_table(rows):
            rest = outside
            if clear and any(s.text != UNREADABLE for s in inside):
                found.append(Table(rows, _merged(cells, lefts, tops), box, RULED if len(cells) == len(grid) else BOTH,
                                   [s.number for s in inside]))
            else:
                unclear += 1
    more, also_unclear = aligned(_join(rest, SCAN_GAP, within_region=True), scan.has_ink)
    return Page(_on_page(found + more, 0, 0, *scan.size), unclear + also_unclear)


# --- digital PDF pages -----------------------------------------------------------

def _visible(o: dict) -> bool:
    """False for a white area without an outline: some programs put one behind every line of text."""
    if o["object_type"] != "rect" or o["stroke"] or min(o["width"], o["height"]) < 2:
        return True
    color = o["non_stroking_color"]
    color = color if isinstance(color, (tuple, list)) else (color,)
    if not all(isinstance(v, (int, float)) for v in color):  # a pattern, or not stated
        return True
    return not (all(v < 0.01 for v in color) if len(color) == 4 else all(v > 0.99 for v in color))


def _ruled(grid, words: list[Segment]) -> tuple[Table | None, bool]:
    """A pdfplumber table as rows, or None if this frame or grid holds no table; and whether its cells are clear."""
    cells = _split(grid.cells, _join(words, COLUMN_GAP))
    rows = type(grid)(grid.page, cells).extract(x_tolerance_ratio=0.15)  # the fixed default joins words in small print
    if not _has_table(rows):
        return None, True
    lefts, tops = (sorted({cell[i] for cell in cells}) for i in (0, 1))
    basis = RULED if len(cells) == len(grid.cells) else BOTH
    return Table(rows, _merged(cells, lefts, tops), grid.bbox, basis), _homes(words, cells)[1]


def _printed_once() -> Callable[[dict], bool]:
    """Filter out letters drawn twice in almost the same place, as some programs do for bold: they would double digits.

    pdfplumber's own dedupe_chars takes quadratic time.
    """
    seen: dict[tuple, list[tuple]] = {}

    def keep(o: dict) -> bool:
        if o["object_type"] != "char":
            return True
        x, y, near, column = o["x0"], o["top"], o["size"] / 10, int(o["x0"] // 2)
        if any(abs(x - a) < near and abs(y - b) < near
               for c in (column - 1, column, column + 1) for a, b in seen.get((o["text"], c), ())):
            return False
        seen.setdefault((o["text"], column), []).append((x, y))
        return True
    return keep


def _page(page) -> Page:
    once = _printed_once()
    page = page.filter(lambda o: once(o) and _visible(o))

    def within(box: tuple, o) -> bool:
        return box[0] <= (o["x0"] + o["x1"]) / 2 <= box[2] and box[1] <= (o["top"] + o["bottom"]) / 2 <= box[3]

    def words(test) -> list[Segment]:
        text = page.filter(lambda o: o["object_type"] == "char" and o["upright"] and test(o))
        return [Segment(w["x0"], w["top"], w["x1"], w["bottom"], w["text"]) for w in text.extract_words(x_tolerance_ratio=0.15)]

    tables, boxes = [], []
    for grid in page.find_tables():
        table, clear = _ruled(grid, words(partial(within, grid.bbox)))
        if table:
            boxes.append(table.box)
            if clear:
                table.rotated = any(not ch["upright"] and within(table.box, ch) for ch in page.chars)
                tables.append(table)
    cut = len(boxes) - len(tables)

    def outside(o) -> bool:
        return not any(within(box, o) for box in boxes)
    more, unclear = aligned(_join(words(outside), COLUMN_GAP))
    tables += more
    for t in tables:  # "(cid:12)" stands for a letter whose font does not say which one it is
        t.rows = [[UNREADABLE if cell and "(cid:" in cell else cell for cell in row] for row in t.rows]
    shapes = [o for o in (*page.curves, *page.rects, *page.lines) if o["width"] > 3 and o["height"] > 3 and outside(o)]
    return Page(_on_page(tables, *page.bbox[:2], page.width, page.height), unclear + cut, len(shapes) >= MIN_DRAWINGS)


def read_pdf(path: Path, numbers: list[int], seconds: float) -> tuple[dict[int, Page], int]:
    """The given pages, in that order and as far as `seconds` allow, and the number of pages that could not be read."""
    import pdfplumber
    done: dict[int, Page] = {}
    failed = 0
    try:
        with time_limit(seconds), pdfplumber.open(path, pages=numbers) as pdf:
            pages = {page.page_number: page for page in pdf.pages}
            for number in numbers:
                page = pages[number]
                try:
                    done[number] = _page(page)
                except Exception:  # the page text is already there; only its tables are lost
                    failed += 1
                page.close()  # frees the page's objects
    except OutOfTime:
        pass
    return done, failed
