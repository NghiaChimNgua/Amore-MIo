"""Chart values from DOCX, XLSX and PPTX files. Every file is generated here; nothing is sent anywhere."""

import datetime as dt
import io
import json
import zipfile

import docx
import openpyxl
import pptx
import pytest
import xlsxwriter
from openpyxl.chart import BarChart, Reference
from pptx.chart.data import BubbleChartData, CategoryChartData, XyChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches
from test_documents import rezip, saved

from orchestra import charts, extraction

BOX = (Inches(1), Inches(1), Inches(6), Inches(4))


@pytest.fixture
def extract(tmp_path):
    def run(name, data):
        (tmp_path / name).write_bytes(data)
        return extraction.extract(tmp_path / name, f".{name.rpartition('.')[2]}", 2**28)
    return run


def found(doc):
    return {u["locator"]: (json.loads(u["content"]), u["warnings"]) for u in doc["units"] if u["unit_type"] == "chart_metadata"}


def categories(**series):
    data = CategoryChartData()
    data.categories = ["Q1", "Q2", "Q3"]
    for name, values in series.items():
        data.add_series(name, values)
    return data


def slides(kind, data, change=lambda chart: None) -> bytes:
    prs = pptx.Presentation()
    chart = prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_chart(kind, *BOX, data).chart
    change(chart)
    return saved(prs.save)


def workbook(build) -> bytes:
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf)
    build(wb)
    wb.close()
    return buf.getvalue()


# --- PPTX ------------------------------------------------------------------------

def test_pptx_chart_values_names_axes_and_gaps(extract):
    def change(chart):
        chart.has_title = True
        chart.chart_title.text_frame.text = "Cost"
        chart.value_axis.has_title = True
        chart.value_axis.axis_title.text_frame.text = "USD m"
    doc = extract("a.pptx", slides(XL_CHART_TYPE.COLUMN_STACKED, categories(North=(1, 2.5, None), South=(4, 5, 6)), change))
    [(locator, (chart, notes))] = found(doc).items()
    assert locator == "slide:1/shape:1" and notes == ()
    assert (chart["chart_type"], chart["title"]) == ("COLUMN_STACKED", "Cost")
    [plot] = chart["plots"]
    assert (plot["type"], plot["direction"], plot["grouping"]) == ("bar", "col", "stacked")
    assert {"position": "l", "title": "USD m"} in plot["axes"]
    assert plot["categories"] == {"ref": "Sheet1!$A$2:$A$4", "values": ["Q1", "Q2", "Q3"]}
    assert [(s["name"], s["values"], s["values_ref"]) for s in plot["series"]] == [
        ("North", [1, 2.5, None], "Sheet1!$B$2:$B$4"), ("South", [4, 5, 6], "Sheet1!$C$2:$C$4")]  # the gap stays a gap
    assert not any("chart" in w.lower() for w in doc["warnings"])


def test_pptx_scatter_and_bubble_keep_pairs_together(extract):
    xy, bubble = XyChartData(), BubbleChartData()
    points = xy.add_series("a")
    points.add_data_point(0.5, 10)
    points.add_data_point(1.5, 20)
    bubble.add_series("b").add_data_point(1, 2, 30)
    [(chart, _)] = found(extract("x.pptx", slides(XL_CHART_TYPE.XY_SCATTER, xy))).values()
    [series] = chart["plots"][0]["series"]
    assert (series["x_values"], series["values"]) == ([0.5, 1.5], [10, 20]) and "categories" not in chart["plots"][0]
    [(chart, _)] = found(extract("b.pptx", slides(XL_CHART_TYPE.BUBBLE, bubble))).values()
    [series] = chart["plots"][0]["series"]
    assert (series["x_values"], series["values"], series["sizes"]) == ([1], [2], [30])


def test_dates_and_grouped_labels(extract):
    dates, groups = CategoryChartData(number_format="0.0%"), CategoryChartData()
    dates.categories = [dt.date(2025, 1, 31), dt.date(2025, 2, 28)]
    dates.add_series("share", (0.1, 0.2))
    for year in ("2024", "2025"):
        outer = groups.add_category(year)
        for half in ("H1", "H2"):
            outer.add_sub_category(half)
    groups.add_series("s", (1, 2, 3, 4))
    [(chart, _)] = found(extract("d.pptx", slides(XL_CHART_TYPE.LINE, dates))).values()
    plot = chart["plots"][0]
    assert plot["categories"]["values"] == ["2025-01-31T00:00:00", "2025-02-28T00:00:00"]  # not 45688
    assert plot["series"][0]["number_format"] == "0.0%" and plot["series"][0]["values"] == [0.1, 0.2]
    [(chart, _)] = found(extract("g.pptx", slides(XL_CHART_TYPE.COLUMN_CLUSTERED, groups))).values()
    assert chart["plots"][0]["categories"]["values"] == [["2024", "H1"], ["2024", "H2"], ["2025", "H1"], ["2025", "H2"]]


# --- XLSX ------------------------------------------------------------------------

def test_xlsx_charts_on_sheets_and_chart_sheets(extract):
    def build(wb):
        ws = wb.add_worksheet("Data!1")  # "!" is allowed in a sheet name and is also part of the locator
        ws.write_row("A1", ["Month", "Cost", "Margin"])
        for i, row in enumerate((("Jan", 10, 0.1), ("Feb", 20, 0.2)), 1):
            ws.write_row(i, 0, row)
        bars, line = wb.add_chart({"type": "column"}), wb.add_chart({"type": "line"})
        bars.add_series({"name": ["Data!1", 0, 1], "categories": "='Data!1'!$A$2:$A$3", "values": "='Data!1'!$B$2:$B$3"})
        line.add_series({"name": "Margin", "categories": "='Data!1'!$A$2:$A$3", "values": "='Data!1'!$C$2:$C$3", "y2_axis": True})
        bars.combine(line)
        bars.set_y_axis({"name": "USD"})
        line.set_y2_axis({"name": "Share"})
        ws.insert_chart("E5", bars)
        alone = wb.add_chart({"type": "pie"})
        alone.add_series({"name": "Pie", "values": "='Data!1'!$B$2:$B$3"})
        wb.add_chartsheet("Pie sheet").set_chart(alone)
    doc = extract("c.xlsx", workbook(build))
    got = found(doc)
    assert list(got) == ["sheet:Data!1!chart:1", "sheet:Pie sheet!chart:1"]
    chart, notes = got["sheet:Data!1!chart:1"]
    assert chart["anchor"] == "E5" and notes == ()
    bars, line = chart["plots"]
    assert (bars["type"], bars["series"][0]["name"], bars["series"][0]["values"]) == ("bar", "Cost", [10, 20])
    assert (line["type"], line["series"][0]["name"], line["series"][0]["values"]) == ("line", "Margin", [0.1, 0.2])
    assert {"position": "l", "title": "USD"} in bars["axes"] and {"position": "r", "title": "Share"} in line["axes"]
    assert got["sheet:Pie sheet!chart:1"][0]["plots"][0]["series"][0]["values"] == [10, 20]
    assert doc["warnings"] == []


def test_a_chart_without_stored_values_says_so(extract):
    wb = openpyxl.Workbook()  # openpyxl writes charts that only refer to cells
    for row in (("a", "b"), (1, 2), (3, 4)):
        wb.active.append(row)
    chart = BarChart()
    chart.add_data(Reference(wb.active, min_col=1, max_col=2, min_row=1, max_row=3), titles_from_data=True)
    wb.active.add_chart(chart, "D2")
    [(content, [note])] = found(extract("n.xlsx", saved(wb.save))).values()
    assert "no values for 2 of 2 series" in note
    assert [s["values"] for s in content["plots"][0]["series"]] == [[], []]
    assert content["plots"][0]["series"][0]["values_ref"] == "'Sheet'!$A$2:$A$3"


# --- DOCX ------------------------------------------------------------------------

def word_with_chart(place="body") -> bytes:
    """A Word file with a chart part taken from a presentation, the way Word links one."""
    source = zipfile.ZipFile(io.BytesIO(slides(XL_CHART_TYPE.PIE, categories(Share=(50, 30, 20)))))
    part = next(n for n in source.namelist() if n.startswith("ppt/charts/chart"))
    d = docx.Document()
    d.add_paragraph("Before")
    d.add_paragraph("MARK") if place == "body" else None
    d.add_table(1, 1).cell(0, 0).text = "MARK" if place == "table" else "x"
    if place == "header":
        d.sections[0].header.paragraphs[0].text = "x"
    data = saved(d.save)
    read = zipfile.ZipFile(io.BytesIO(data)).read
    drawing = ('<w:drawing xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><c:chart'
               ' xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" r:id="rId900"'
               ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/></w:drawing>')
    kind = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart"
    return rezip(data, {
        "word/charts/chart1.xml": source.read(part),
        "word/document.xml": read("word/document.xml").decode().replace("<w:t>MARK</w:t>", drawing),
        "word/_rels/document.xml.rels": read("word/_rels/document.xml.rels").decode().replace(
            "</Relationships>", f'<Relationship Id="rId900" Type="{kind}" Target="charts/chart1.xml"/></Relationships>'),
        "[Content_Types].xml": read("[Content_Types].xml").decode().replace(
            "</Types>", '<Override PartName="/word/charts/chart1.xml" ContentType="application/vnd.openxmlformats-'
                        'officedocument.drawingml.chart+xml"/></Types>')})


@pytest.mark.parametrize("place, locator", [("body", "paragraph:2/chart:1"), ("table", "table:1/chart:1")])
def test_docx_chart_is_found_where_it_stands(extract, place, locator):
    doc = extract("w.docx", word_with_chart(place))
    chart, notes = found(doc)[locator]
    assert chart["chart_type"] == "PIE" and chart["plots"][0]["series"][0]["values"] == [50, 30, 20] and notes == ()
    assert not any("charts" in w for w in doc["warnings"])


def test_a_chart_that_cannot_be_located_is_reported(extract):
    doc = extract("h.docx", word_with_chart("header"))
    assert found(doc) == {} and "1 charts were not extracted, for example charts in a header or text box." in doc["warnings"]


# --- limits and damage -----------------------------------------------------------

def chart_part(data: bytes) -> tuple[str, str]:
    archive = zipfile.ZipFile(io.BytesIO(data))
    name = next(n for n in archive.namelist() if n.startswith("ppt/charts/chart"))
    return name, archive.read(name).decode()


def test_a_broken_or_huge_chart_does_not_stop_the_import(extract):
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_chart(XL_CHART_TYPE.PIE, *BOX, categories(s=(1, 2, 3)))
    slide.shapes.add_textbox(*BOX).text_frame.text = "Still here"
    data = saved(prs.save)
    name, xml = chart_part(data)
    huge = xml.replace('<c:ptCount val="3"/>', '<c:ptCount val="4000000000"/>')
    assert huge != xml
    for broken in (huge, xml.replace("<c:plotArea>", "<c:other>").replace("</c:plotArea>", "</c:other>")):
        doc = extract("b.pptx", rezip(data, {name: broken}))
        assert [u["content"] for u in doc["units"] if u["unit_type"] == "text"] == ["Still here"]
        assert found(doc)["slide:1/shape:1"] == ({}, (found(doc)["slide:1/shape:1"][1][0],))
        assert "could not be read" in found(doc)["slide:1/shape:1"][1][0]


def test_an_unknown_chart_type_and_error_values(extract):
    data = slides(XL_CHART_TYPE.LINE, categories(s=(1, 2, 3)))
    name, xml = chart_part(data)
    odd = xml.replace("c:lineChart>", "c:stockChart>").replace("<c:v>2</c:v>", "<c:v>#N/A</c:v>", 1)
    [(chart, _)] = found(extract("s.pptx", rezip(data, {name: odd}))).values()
    assert chart["chart_type"] is None and chart["plots"][0]["type"] == "stock"
    assert chart["plots"][0]["series"][0]["values"] == [1, "#N/A", 3]


@pytest.mark.parametrize("text, value", [("12", 12), ("1.5E-3", 0.0015), ("nan", "nan"), ("1e999", "1e999"), ("#REF!", "#REF!")])
def test_numbers_stay_valid_json(text, value):
    assert charts._number(text) == value


def test_charts_of_newer_types_are_reported(extract):
    data = slides(XL_CHART_TYPE.PIE, categories(s=(1, 2, 3)))
    doc = extract("n.pptx", rezip(data, {"ppt/charts/chartEx1.xml": "<x/>"}))
    assert any("waterfall" in w and "were not extracted" in w for w in doc["warnings"]) and len(found(doc)) == 1
