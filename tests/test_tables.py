"""Tables: merged and nested cells in Office files, and rows and columns worked out from PDF pages and scans.

Every file is generated here; nothing is sent anywhere.
"""

import io
import json
import subprocess
import sys
import time

import docx
import pptx
import pytest
import xlsxwriter
from PIL import Image, ImageDraw, ImageFont
from pptx.util import Inches
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject
from test_documents import pdf, saved
from test_ocr import FONT, encode, scanned

from orchestra import documents, extraction, gate, ocr, tables

ROWS = [["Item", "Q1", "Q2", "Total"], ["Freight", "1,200", "950", "2,150"], ["Port fees", "310", "", "310"],
        ["Storage", "88", "92", "180"], ["Sum", "1,598", "1,042", "2,640"]]
LEFTS, ROW = (40, 160, 240, 320, 400), 22


def text_width(text, size):
    return ImageFont.truetype(FONT, 100).getlength(text) * size / 100  # Arial is as wide as Helvetica


class Digital:
    """A PDF page with real text and lines; y runs down from the top."""
    width, height = 500, 500

    def __init__(self):
        self.ops = []

    def text(self, x, y, text, size=10):
        self.ops.append(f"BT /F1 {size} Tf {x} {self.height - y} Td ({text}) Tj ET")

    def line(self, x0, y0, x1, y1):
        self.ops.append(f"0.5 w {x0} {self.height - y0} m {x1} {self.height - y1} l S")

    def op(self, code):
        self.ops.append(code)

    def save(self, rotate=0) -> bytes:
        w = PdfWriter(clone_from=io.BytesIO(pdf("x")))
        page = w.pages[0]
        page.mediabox.upper_right = page.cropbox.upper_right = (self.width, self.height)
        stream = DecodedStreamObject()
        stream.set_data("\n".join(self.ops).encode("latin-1"))
        page[NameObject("/Contents")] = w._add_object(stream)
        page.rotate(rotate)
        return saved(w.write)


class Scanned:
    """The same page as a picture at 200 dpi."""
    width, height, scale = 500, 500, 200 / 72

    def __init__(self):
        self.picture = Image.new("RGB", (int(self.width * self.scale), int(self.height * self.scale)), "white")
        self.draw = ImageDraw.Draw(self.picture)

    def text(self, x, y, text, size=10):
        self.draw.text((x * self.scale, y * self.scale), text, font=ImageFont.truetype(FONT, int(size * self.scale)),
                       fill="black", anchor="ls")

    def line(self, x0, y0, x1, y1):
        self.draw.line([v * self.scale for v in (x0, y0, x1, y1)], fill="black", width=2)


def draw_table(page, rows=ROWS, grid=True, top=60):
    """First column to the left, the others to the right, like most accounts."""
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            if text:
                page.text(LEFTS[c] + 4 if c == 0 else LEFTS[c + 1] - 5 - text_width(text, 10), top + ROW * r + 15, text)
    if grid:
        bottom = top + ROW * len(rows)
        for r in range(len(rows) + 1):
            page.line(LEFTS[0], top + ROW * r, LEFTS[len(rows[0])], top + ROW * r)
        for x in LEFTS[:len(rows[0]) + 1]:
            page.line(x, top, x, bottom)
    return page


@pytest.fixture
def extract(tmp_path):
    def run(name, data):
        (tmp_path / name).write_bytes(data)
        return extraction.extract(tmp_path / name, f".{name.rpartition('.')[2]}", 2**28)
    return run


def found(doc, kind="table"):
    return {u["locator"]: json.loads(u["content"]) for u in doc["units"] if u["unit_type"] == kind}


def notes(doc, locator):
    return next(u["warnings"] for u in doc["units"] if u["locator"] == locator)


# --- Office files ----------------------------------------------------------------

def test_docx_merged_shifted_and_nested_cells(extract):
    d = docx.Document()
    t = d.add_table(3, 3)
    t.cell(0, 1).merge(t.cell(0, 2)).text = "2025"
    t.cell(0, 0).merge(t.cell(1, 0)).text = "Item"
    t.cell(1, 1).text, t.cell(1, 2).text = "Q1", "Q2"
    inner = t.cell(2, 2).add_table(1, 2)
    inner.cell(0, 0).text, inner.cell(0, 1).text = "a", "b"
    late = t.rows[2]._tr  # this row starts in the second column
    late.remove(late.tc_lst[0])
    before = docx.oxml.OxmlElement("w:gridBefore")
    before.set(docx.oxml.ns.qn("w:val"), "1")
    late.get_or_add_trPr().append(before)
    t.cell(2, 1)  # still readable
    doc = extract("m.docx", saved(d.save))
    assert found(doc) == {"table:1": [["Item", "2025", None], [None, "Q1", "Q2"], [None, "", "\n"]],
                          "table:1/cell:R3C3/table:1": [["a", "b"]]}
    assert found(doc, "table_structure") == {"table:1/structure": {"merged_cells": ["R1C1:R2C1", "R1C2:R1C3"]}}
    assert doc["warnings"] == []


def test_pptx_merged_cells(extract):
    prs = pptx.Presentation()
    box = (Inches(1), Inches(1), Inches(3), Inches(1))
    t = prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_table(3, 3, *box).table
    t.cell(0, 0).merge(t.cell(1, 1))
    t.cell(0, 0).text = "big"
    doc = extract("m.pptx", saved(prs.save))
    assert found(doc)["slide:1/shape:1"][:2] == [["big", None, ""], [None, None, ""]]
    assert found(doc, "table_structure") == {"slide:1/shape:1/structure": {"merged_cells": ["R1C1:R2C2"]}}


def test_xlsx_merged_cells_and_named_tables_come_before_the_cells(extract):
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf)
    ws = wb.add_worksheet("Plan")
    ws.merge_range("A1:C1", "Budget 2025")
    ws.add_table("A3:B6", {"name": "Costs", "total_row": True, "columns": [{"header": "Item"}, {"header": "USD"}],
                           "data": [["Freight", 5], ["Port", 6]]})
    wb.add_worksheet("Plain").write("A1", 1)
    wb.close()
    doc = extract("m.xlsx", buf.getvalue())
    assert found(doc, "table_structure") == {"sheet:Plan!structure": {
        "merged_cells": ["A1:C1"],
        "tables": [{"name": "Costs", "range": "A3:B6", "header_rows": 1, "total_rows": 1, "columns": ["Item", "USD"]}]}}
    assert [u["locator"] for u in doc["units"]][:2] == ["sheet:Plan!structure", "sheet:Plan!A1"]
    assert doc["warnings"] == []


# --- digital PDF pages -----------------------------------------------------------

@pytest.mark.parametrize("grid", [True, False])
def test_pdf_table_with_and_without_lines(extract, grid):
    page = draw_table(Digital(), grid=grid)
    page.text(40, 30, "Costs by item, USD thousand")
    doc = extract("t.pdf", page.save())
    assert found(doc) == {"page:1/table:1": ROWS}
    assert [u["locator"] for u in doc["units"]] == ["page:1", "page:1/table:1", "page:1/table:1/structure"]
    basis = "ruled lines" if grid else "text positions"
    assert notes(doc, "page:1/table:1") == (f"Rows and columns were worked out from {basis}; check them against the original.",)
    assert doc["warnings"] == ["1 tables were rebuilt from the page layout; check their rows and columns against the"
                               " original: page:1/table:1."]
    x, y, width, height = found(doc, "table_structure")["page:1/table:1/structure"]["bounding_box"]
    if grid:  # fractions from the lower-left corner, like the OCR regions
        assert (x, y) == pytest.approx((40 / 500, 1 - (60 + 5 * ROW) / 500), abs=0.002)
        assert (width, height) == pytest.approx((360 / 500, 5 * ROW / 500), abs=0.002)
    assert "Freight" in doc["units"][0]["content"]  # the page text is as before


def test_pdf_merged_cells_and_wrapped_text(extract):
    page = Digital()
    for x0, y0, x1, y1 in ((40, 60, 280, 60), (120, 80, 280, 80), (40, 100, 280, 100), (40, 140, 280, 140),
                           (40, 60, 40, 140), (120, 60, 120, 140), (200, 80, 200, 140), (280, 60, 280, 140)):
        page.line(x0, y0, x1, y1)
    for x, y, text in ((45, 85, "Item"), (125, 75, "Year 2025"), (125, 95, "Q1"), (205, 95, "Q2"),
                       (45, 115, "Inland"), (45, 130, "haulage"), (125, 115, "12"), (205, 115, "15")):
        page.text(x, y, text)
    doc = extract("m.pdf", page.save())
    assert found(doc)["page:1/table:1"] == [["Item", "Year 2025", None], [None, "Q1", "Q2"], ["Inland\nhaulage", "12", "15"]]
    assert found(doc, "table_structure")["page:1/table:1/structure"]["merged_cells"] == ["R1C1:R2C1", "R1C2:R1C3"]


def partly_ruled(page):
    """A frame, a line under each row and one line after the first column: the numbers have no line between them."""
    draw_table(page, grid=False)
    for r in range(len(ROWS) + 1):
        page.line(LEFTS[0], 60 + ROW * r, LEFTS[4], 60 + ROW * r)
    for x in (LEFTS[0], LEFTS[1], LEFTS[4]):
        page.line(x, 60, x, 60 + ROW * len(ROWS))
    return page


@pytest.mark.parametrize("name", ["p.pdf", "p.png"])
def test_numbers_without_a_line_between_them_do_not_share_a_cell(extract, name):
    doc = extract(name, partly_ruled(Digital()).save() if name == "p.pdf" else encode(partly_ruled(Scanned()).picture))
    [(locator, rows)] = found(doc).items()
    assert rows == ROWS and "ruled lines and text positions" in notes(doc, locator)[0]


@pytest.mark.parametrize("color, drawing", [("1 1 1", False), ("0.9 0.9 0.9", True)])
def test_boxes_behind_lines_of_text_are_no_table(extract, color, drawing):
    page = Digital()
    for r, width in enumerate((400, 400, 260, 400, 400, 180)):  # right-aligned lines, each on its own background
        page.op(f"{color} rg {450 - width} {430 - r * 14} {width} 14 re f 0 g")
        page.text(455 - width, 67 + r * 14, "the supplier delivers 12 goods"[:width // 9])
    doc = extract("w.pdf", page.save())
    assert found(doc) == {} and bool(doc["warnings"]) is drawing  # white boxes cannot be seen, so they are no drawing


def test_two_numbers_in_one_column_are_not_joined():
    """One line shows a number more than the other lines have columns: a column was missed there."""
    lines = [[(0, 60, "Freight"), (100, 160, "1,234,567"), (200, 240, "12")] for _ in range(4)]
    lines.append([(0, 60, "Port"), (100, 120, "310"), (140, 160, "77"), (200, 240, "15")])
    segments = [tables.Segment(x0, 20 * r, x1, 20 * r + 10, text) for r, line in enumerate(lines)
                for x0, x1, text in line]
    assert tables.aligned(segments) == ([], 1)
    assert len(tables.aligned(segments[:12])[0]) == 1


def test_a_grid_that_cuts_through_words_is_reported(extract):
    page = Digital()
    for r in range(5):
        page.text(50, 80 + r * 20, "the supplier delivers the goods to the port of shipment")
    for r in range(6):
        page.line(45, 65 + r * 20, 320, 65 + r * 20)
    for x in (45, 103, 171, 320):
        page.line(x, 65, x, 165)
    doc = extract("c.pdf", page.save())
    assert found(doc) == {} and "without clear columns" in doc["warnings"][0]


def test_heading_over_several_columns_without_lines(extract):
    rows = [["Item", "Q1", "Q2"], ["Freight", "10", "20"], ["Port", "30", "40"], ["Rent", "50", "60"]]
    page = draw_table(Digital(), rows, grid=False, top=82)
    page.text(45, 75, "USD")
    page.text(228, 75, "Financial year 25")
    doc = extract("h.pdf", page.save())
    assert found(doc)["page:1/table:1"] == [["USD", "Financial year 25", None], *rows]
    assert found(doc, "table_structure")["page:1/table:1/structure"]["merged_cells"] == ["R1C2:R1C3"]


def test_bold_text_drawn_twice_does_not_double_digits(extract):
    page = draw_table(Digital())
    page.op("1 0 0 1 0.3 0 cm")
    draw_table(page, grid=False)
    assert found(extract("b.pdf", page.save()))["page:1/table:1"] == ROWS


def test_currency_signs_and_spaced_thousands_stay_with_their_number(extract):
    page = Digital()
    for r, (name, a, b) in enumerate((("Freight", "1 234 567", "12"), ("Port", "90 000", "15"), ("Rent", "5 400", "16"))):
        y = 80 + r * 20
        page.text(40, y, name)
        page.text(150, y, "$")
        page.text(230 - text_width(a, 10), y, a)
        page.text(300 - text_width(b, 10), y, b)
    assert found(extract("c.pdf", page.save()))["page:1/table:1"] == [
        ["Freight", "$ 1 234 567", "12"], ["Port", "$ 90 000", "15"], ["Rent", "$ 5 400", "16"]]


@pytest.mark.parametrize("angle", [90, 180, 270])
def test_table_on_a_rotated_page(extract, angle):
    doc = extract("r.pdf", draw_table(Digital()).save(rotate=angle))
    [(locator, rows)] = found(doc).items()
    x, y, width, height = found(doc, "table_structure")[f"{locator}/structure"]["bounding_box"]
    assert 0 <= x < x + width <= 1 and 0 <= y < y + height <= 1
    if angle == 180:
        assert len(rows) == 5 and "letters may be out of order" not in str(notes(doc, locator))
    else:  # sideways text is marked, because its order is not certain
        assert "rotated text" in notes(doc, locator)[1]


def test_text_that_is_no_table(extract):
    words = "the supplier shall deliver the goods to the port of shipment and".split()
    page = Digital()
    for r in range(20):
        page.text(40, 60 + r * 14, " ".join(words[r % 5:r % 5 + 7]))
        page.text(270, 60 + r * 14, " ".join(words[r % 4:r % 4 + 7]))
    page.line(40, 400, 460, 400)
    doc = extract("p.pdf", page.save())
    assert found(doc) == {} and doc["warnings"] == [] and len(doc["units"]) == 1


def test_frames_and_chart_grids_are_no_tables_but_the_drawing_is_reported(extract):
    page = Digital()
    for i in range(5):
        page.line(60, 100 + i * 40, 300, 100 + i * 40)
        page.line(60 + i * 60, 100, 60 + i * 60, 260)
    for x, height in ((70, 60), (130, 90), (190, 120), (250, 40)):
        page.op(f"0.2 0.4 0.8 rg {x} {500 - 260} 30 {height} re f")
    page.text(60, 80, "Sales by region")
    doc = extract("d.pdf", page.save())
    assert found(doc) == {}
    assert "The page has a drawing" in notes(doc, "page:1")[0]
    assert doc["warnings"] == ["Drawings, for example charts or diagrams, were not read except for their text on: page:1."]


def test_a_layout_without_clear_columns_is_reported_not_guessed(extract):
    page = Digital()
    for r, xs in enumerate(((40, 140, 240), (70, 190, 330), (100, 160, 290), (55, 215, 300))):
        for x in xs:
            page.text(x, 80 + r * 16, "1,234,567")
    doc = extract("u.pdf", page.save())
    assert found(doc) == {} and doc["warnings"] == [
        "Text that looks like a table, but without clear columns, was left as plain text on: page:1."]


def merged_pdf(*files) -> bytes:
    w = PdfWriter()
    for data in files:
        w.append(PdfReader(io.BytesIO(data)))
    return saved(w.write)


def test_units_stay_in_page_order(extract):
    doc = extract("o.pdf", merged_pdf(draw_table(Digital()).save(), pdf("Middle"), draw_table(Digital(), grid=False).save()))
    assert [u["locator"] for u in doc["units"]] == ["page:1", "page:1/table:1", "page:1/table:1/structure", "page:2",
                                                    "page:3", "page:3/table:1", "page:3/table:1/structure"]


def test_too_little_time_costs_tables_never_the_import(extract, monkeypatch):
    data = merged_pdf(pdf("No digits"), draw_table(Digital()).save())
    real = tables._page

    def slow(page):
        if page.page_number == 1:
            time.sleep(5)  # stopped by the time limit
        return real(page)
    monkeypatch.setattr(tables, "_page", slow)
    monkeypatch.setattr(extraction, "TABLES_UNTIL_S", 1.5)
    started = time.monotonic()
    doc = extract("s.pdf", data)
    assert time.monotonic() - started < 4
    assert found(doc) == {"page:2/table:1": ROWS}  # the page with the most digits comes first
    assert ("Tables were not looked for on 1 of 2 pages with digital text, because the file is too long: page:1."
            in doc["warnings"])
    monkeypatch.setattr(extraction, "TABLES_UNTIL_S", -1)
    doc = extract("s.pdf", data)
    assert found(doc) == {} and [u["locator"] for u in doc["units"]] == ["page:1", "page:2"]


def test_a_long_scan_is_still_read_when_there_is_no_time_for_tables(extract, monkeypatch):
    monkeypatch.setattr(extraction, "TABLES_UNTIL_S", -1)
    doc = extract("l.pdf", scanned(draw_table(Scanned()).picture))
    assert found(doc) == {} and any('"Freight"' in u["content"] for u in doc["units"])
    assert "because it took too long: page:1." in str(doc["warnings"])


def test_slow_scanned_pages_share_one_time_budget(extract, monkeypatch):
    """Each page once had its own limit, so a few slow ones could use up the 30 s of the whole import."""
    spent = []

    def slow(scan):
        started = time.monotonic()
        try:
            time.sleep(60)
        finally:
            spent.append(time.monotonic() - started)
    monkeypatch.setattr(tables, "read_scan", slow)
    monkeypatch.setattr(extraction, "SCANS_TABLES_S", 2)
    scan = scanned(draw_table(Scanned()).picture)
    doc = extract("s.pdf", merged_pdf(scan, scan, scan, scan, draw_table(Digital()).save()))
    assert len(spent) == 1 and 1 < spent[0] < 2.5  # it ran on page 1, used up the budget, and never started again
    for page in range(1, 5):  # pages 2 to 4 were read after that
        texts = [json.loads(u["content"])["text"] for u in doc["units"] if u["locator"].startswith(f"page:{page}/region:")]
        assert {"Freight", "2,640"} <= set(texts)
    pages = {u["locator"]: u for u in doc["units"] if u["unit_type"] == "page_text"}
    assert list(pages) == [f"page:{n}" for n in range(1, 6)] and "Freight" in pages["page:5"]["content"]
    assert all("see the OCR regions" in pages[f"page:{n}"]["warnings"][0] for n in range(1, 5))
    assert found(doc) == {"page:5/table:1": ROWS}  # looked for last, when all text is there
    assert ("Scans on which tables were not looked for, or only in part, because it took too long:"
            " page:1, page:2, page:3, page:4.") in doc["warnings"]


def test_letters_without_a_meaning_are_marked(extract, monkeypatch):
    real = tables._ruled

    def unmapped(*args):
        table, clear = real(*args)
        table.rows[1][1] = "1(cid:12)00"
        return table, clear
    monkeypatch.setattr(tables, "_ruled", unmapped)
    assert found(extract("i.pdf", draw_table(Digital()).save()))["page:1/table:1"][1] == [
        "Freight", "[unreadable]", "950", "2,150"]


def test_a_page_that_the_table_search_cannot_read_keeps_its_text(extract, monkeypatch):
    real, data = tables._page, merged_pdf(pdf("SECRET 1"), draw_table(Digital()).save())

    def broken(page):
        if page.page_number == 1:
            raise ValueError("SECRET")
        return real(page)
    monkeypatch.setattr(tables, "_page", broken)
    doc = extract("e.pdf", data)
    assert doc["units"][0]["content"] == "SECRET 1" and "SECRET" not in str(doc["warnings"])
    assert found(doc) == {"page:2/table:1": ROWS}
    assert "Tables were not looked for on 1 of 2 pages with digital text (1 could not be analysed): page:1." in doc["warnings"]

    def refused(*args):
        raise ValueError("SECRET")
    monkeypatch.setattr(tables, "read_pdf", refused)
    doc = extract("e.pdf", data)
    assert [u["locator"] for u in doc["units"]] == ["page:1", "page:2"]
    assert doc["warnings"] == ["Tables were not looked for on 2 of 2 pages with digital text (2 could not be analysed): page:1, page:2."]


# --- scans -----------------------------------------------------------------------

@pytest.mark.parametrize("grid", [True, False])
@pytest.mark.parametrize("name", ["s.png", "s.pdf"])
def test_scanned_table(extract, name, grid):
    page = draw_table(Scanned(), grid=grid)
    doc = extract(name, encode(page.picture) if name == "s.png" else scanned(page.picture))
    source = "image:1" if name == "s.png" else "page:1"
    assert found(doc) == {f"{source}/table:1": ROWS}
    unit = next(u for u in doc["units"] if u["locator"] == f"{source}/table:1")
    assert unit["method"] == "apple-vision" and "The text is from OCR." in unit["warnings"]
    assert unit["confidence"] == min(u["confidence"] for u in doc["units"] if u["unit_type"] == "ocr_region")
    assert {t for row in ROWS for t in row if t} <= {
        json.loads(u["content"])["text"] for u in doc["units"] if u["unit_type"] == "ocr_region"}  # regions are kept


def test_commas_and_periods_in_one_scanned_table_are_reported(extract):
    rows = [["Item", "Q1"], ["Freight", "12,400"], ["Port fees", "3.100"], ["Storage", "8,800"]]  # as OCR misreads it
    doc = extract("c.png", encode(draw_table(Scanned(), rows).picture))
    assert found(doc)["image:1/table:1"] == rows and "factor of 1,000" in str(notes(doc, "image:1/table:1"))
    doc = extract("d.png", encode(draw_table(Scanned()).picture))
    assert "factor of 1,000" not in str(notes(doc, "image:1/table:1"))


@pytest.mark.parametrize("angle", [0.7, -0.7])
def test_slightly_tilted_scan(extract, angle):
    picture = draw_table(Scanned()).picture.rotate(angle, fillcolor="white", resample=Image.Resampling.BICUBIC)
    doc = extract("t.png", encode(picture))
    assert found(doc) == {"image:1/table:1": ROWS}
    assert "ruled lines" in notes(doc, "image:1/table:1")[0]


def test_scanned_grid_with_merged_and_wrapped_cells(extract):
    page = Scanned()
    for x0, y0, x1, y1 in ((40, 60, 340, 60), (140, 85, 340, 85), (40, 110, 340, 110), (40, 160, 340, 160),
                           (40, 60, 40, 160), (140, 60, 140, 160), (240, 85, 240, 160), (340, 60, 340, 160)):
        page.line(x0, y0, x1, y1)
    for x, y, text in ((45, 90, "Item"), (150, 77, "Year 2025"), (150, 102, "Half 1"), (250, 102, "Half 2"),
                       (45, 130, "Inland"), (45, 148, "haulage"), (150, 130, "120"), (250, 130, "150")):
        page.text(x, y, text, 11)
    doc = extract("g.png", encode(page.picture))
    assert found(doc)["image:1/table:1"] == [["Item", "Year 2025", None], [None, "Half 1", "Half 2"],
                                             ["Inland\nhaulage", "120", "150"]]
    assert found(doc, "table_structure")["image:1/table:1/structure"]["merged_cells"] == ["R1C1:R2C1", "R1C2:R1C3"]


@pytest.mark.parametrize("orientation", range(2, 9))
def test_table_in_a_photo_stored_sideways_or_mirrored(extract, orientation):
    flip = Image.Transpose  # what turns the upright picture into the stored one
    stored = draw_table(Scanned()).picture.transpose({
        2: flip.FLIP_LEFT_RIGHT, 3: flip.ROTATE_180, 4: flip.FLIP_TOP_BOTTOM, 5: flip.TRANSPOSE, 6: flip.ROTATE_90,
        7: flip.TRANSVERSE, 8: flip.ROTATE_270}[orientation])
    exif = Image.Exif()
    exif[0x0112] = orientation
    assert found(extract("o.png", encode(stored, exif=exif))) == {"image:1/table:1": ROWS}


def fake_scan(monkeypatch, change):
    """Run the real OCR and then lose or change regions, as Vision sometimes does."""
    real = ocr.read_image

    def read(*args):
        scan = real(*args)
        kept = [n for n, r in enumerate(scan.regions) if not change(r[0])]
        words = [w for w in scan.words() if w[0] in kept]
        scan.regions = [scan.regions[n] for n in kept]
        scan.words = lambda: [(kept.index(w[0]), *w[1:]) for w in words]
        return scan
    monkeypatch.setattr(ocr, "read_image", read)


@pytest.mark.parametrize("grid", [True, False])
def test_a_number_that_ocr_missed_is_marked_and_an_empty_cell_stays_empty(extract, monkeypatch, grid):
    fake_scan(monkeypatch, lambda text: text == "92")
    rows = found(extract("m.png", encode(draw_table(Scanned(), grid=grid).picture)))["image:1/table:1"]
    assert rows[3] == ["Storage", "88", "[unreadable]", "180"] and rows[2] == ["Port fees", "310", "", "310"]


def test_a_grid_without_any_readable_cell_does_not_stop_the_import(extract, monkeypatch):
    page = draw_table(Scanned())  # as with icons or handwriting
    page.text(40, 300, "Legend below the grid", 14)
    fake_scan(monkeypatch, lambda text: text != "Legend below the grid")
    doc = extract("i.png", encode(page.picture))
    assert found(doc) == {} and "without clear columns" in doc["warnings"][0]
    assert ["Legend below the grid"] == [json.loads(u["content"])["text"] for u in doc["units"]]


def test_a_grid_that_takes_too_long_keeps_the_text(extract, monkeypatch):
    """Graph paper has thousands of cells."""
    monkeypatch.setattr(tables, "grids", lambda *args: time.sleep(5))
    monkeypatch.setattr(ocr, "GRID_S", 0.2)
    started = time.monotonic()
    doc = extract("g.png", encode(draw_table(Scanned()).picture))
    assert time.monotonic() - started < 4 and any('"Freight"' in u["content"] for u in doc["units"])
    assert "because it took too long: image:1." in str(doc["warnings"])


@pytest.mark.parametrize("error", [True, False])
def test_an_error_or_a_long_table_search_keeps_the_text_of_a_scan(extract, monkeypatch, error):
    def broken(scan):
        if error:
            raise ValueError("SECRET")
        time.sleep(5)
    monkeypatch.setattr(extraction, "SCAN_TABLES_S", 0.2)
    monkeypatch.setattr(tables, "read_scan", broken)
    doc = extract("e.png", encode(draw_table(Scanned()).picture))
    assert any('"Freight"' in u["content"] for u in doc["units"]) and "SECRET" not in str(doc)
    assert ("without clear columns" if error else "because it took too long: image:1.") in str(doc["warnings"])


@pytest.mark.parametrize("column, message", [(2, "without clear columns"), (3, "a column may be missing")])
def test_a_whole_column_that_ocr_missed_is_reported(extract, monkeypatch, column, message):
    rows = [["Item", "Q1", "Q2", "Total"], ["Freight", "1,200", "951", "2,151"], ["Port fees", "310", "77", "387"],
            ["Storage", "88", "92", "180"]]
    fake_scan(monkeypatch, lambda text: text in [row[column] for row in rows])
    doc = extract("c.png", encode(draw_table(Scanned(), rows, grid=False).picture))
    assert message in str(doc["warnings"]) + str([u["warnings"] for u in doc["units"]])
    assert column == 3 or found(doc) == {}


def grids(picture) -> tuple[list, bool]:
    """The grids found in a picture, and whether their lines were erased."""
    quartz, context = ocr.Quartz, ocr._canvas(*picture.size)
    image = quartz.CGImageSourceCreateImageAtIndex(quartz.CGImageSourceCreateWithData(encode(picture), None), 0, None)
    quartz.CGContextDrawImage(context, quartz.CGRectMake(0, 0, *picture.size), image)

    def pixels() -> bytes:
        return bytes(quartz.CGDataProviderCopyData(quartz.CGImageGetDataProvider(quartz.CGBitmapContextCreateImage(context))))
    before = pixels()
    return ocr._take_grids(context, tables.Budget(60))[0], pixels() != before


def test_lines_are_erased_only_where_they_form_a_table():
    """Anything else must reach OCR as it is: erasing edges in dark screenshots destroyed the text around them."""
    [cells], changed = grids(draw_table(Scanned()).picture)
    assert len(cells) == 20 and changed

    rules, few, bar, frame = Scanned(), Scanned(), Scanned(), Scanned()
    for y in (100, 130, 400):
        rules.line(40, y, 400, y)
        few.line(40, y, 200 + y, y)
    assert grids(rules.picture) == ([], True)  # no vertical lines, but the same length
    bar.draw.rectangle((0, 0, 1400, 60), fill="#403010")  # a title bar: dark gaps between light letters
    bar.draw.text((30, 12), "Python 3.13.0 (64-bit) Setup", font=ImageFont.truetype(FONT, 34), fill="white")
    for line in ((40, 40, 400, 40), (40, 300, 400, 300), (40, 40, 40, 300), (200, 40, 200, 300), (400, 40, 400, 300)):
        frame.line(*line)
    for page in (few, bar, frame):
        assert grids(page.picture) == ([], False)


def test_only_thin_lines_count():
    picture = Image.new("L", (400, 200), 255)
    draw = ImageDraw.Draw(picture)
    draw.rectangle((50, 50, 350, 90), fill=0)
    assert ocr._dark_runs(picture) == []
    draw.rectangle((190, 64, 215, 67), fill=255)  # light marks in a dark area make it thin at one place
    draw.rectangle((190, 73, 215, 76), fill=255)
    assert ocr._dark_runs(picture) == []
    draw.rectangle((0, 150, 400, 151), fill=0)
    for x in range(0, 401, 40):  # ten cells: each place where the thickness is measured is on a crossing line
        draw.rectangle((x - 1, 120, x + 1, 180), fill=0)
    assert [y for y, *_ in ocr._dark_runs(picture)] == [150, 151]


# --- from the import to the approved request -------------------------------------

def test_tables_and_charts_go_through_the_same_gate_with_their_location(cfg, store, project):
    (documents.inbox(cfg) / "t.pdf").write_bytes(draw_table(Digital()).save())
    doc = documents.ingest(cfg, store, project["id"], "t.pdf")
    assert "Freight" not in json.dumps(doc) and store.recent("api_calls") == []
    preview = gate.preview(cfg, store, doc["id"], "deepseek", ["page:1/table:1"], "Add up the costs")
    _, text, _ = gate.owner_view(cfg, store, preview["preview_id"])
    assert '[page:1/table:1] [["Item", "Q1", "Q2", "Total"]' in text and "worked out from ruled lines" in text
    assert doc["sha256"] in text and "[page:1] " not in text  # only the selected table, not the page text
    assert '"location": "page, section or URL' in text  # the worker must say where each claim comes from
    with pytest.raises(gate.GateError, match="is pending"):
        gate.queue(cfg, store, preview["preview_id"])


def test_tables_and_charts_are_read_with_every_network_operation_denied(tmp_path):
    book = io.BytesIO()
    wb = xlsxwriter.Workbook(book)
    chart = wb.add_chart({"type": "line"})
    chart.add_series({"values": "=Sheet1!$A$1:$A$2"})
    ws = wb.add_worksheet()
    ws.write_column("A1", [1, 2])
    ws.insert_chart("C1", chart)
    wb.close()
    for name, data, kind in (("d.pdf", draw_table(Digital()).save(), "table"), ("c.xlsx", book.getvalue(), "chart_metadata"),
                             ("s.pdf", scanned(draw_table(Scanned()).picture), "table")):
        (tmp_path / name).write_bytes(data)
        done = subprocess.run(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)", sys.executable,
                               "-I", "-m", "orchestra.extraction", str(tmp_path / name), f".{name[2:]}", str(2**28)],
                              capture_output=True, env={}, timeout=60)
        assert len(found(json.loads(done.stdout), kind)) == 1, name
