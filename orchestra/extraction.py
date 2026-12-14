"""Text extraction for one PDF, Office or image file, run in its own process.

documents.py starts this module as a child process, so a parser that hangs, crashes or prints
cannot block the MCP server or corrupt its stdio stream. There is no provider client, network
code or database access here. Extracted text is untrusted data: it is returned, never interpreted.

Error messages are fixed strings. Parser errors can quote the document, and messages reach
Claude Desktop, so only the error type is passed on.
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import io
import json
import os
import re
import sys
import time
import warnings
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterator
from xml.etree import ElementTree

_OOXML = "application/vnd.openxmlformats-officedocument."
MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".docx": _OOXML + "wordprocessingml.document",
    ".xlsx": _OOXML + "spreadsheetml.sheet",
    ".pptx": _OOXML + "presentationml.presentation",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}
# The output is bounded too: a small workbook can repeat one long shared string in every cell.
MAX_UNITS = 200_000
MAX_CHARS = 20_000_000
MAX_EXCEL_ROWS = 1_048_576
LOW_CONFIDENCE = 0.6  # Vision reports 0.3, 0.5 or 1.0
MAX_WORD_COLUMNS = 63
TABLES_UNTIL_S = 15  # after the start of a PDF import, so the import still ends within its 30 s
SCANS_TABLES_S = 5   # of that, for all scanned pages together: their tables take time from text that is not yet read
SCAN_TABLES_S = 3    # for one scanned page; a usual one takes 0.01 s, but graph paper has thousands of cells
PICTURE_PX = 1300 * 1300  # DeepSeek makes larger pictures this small itself, so more pixels would add bytes and no detail
MAX_PICTURE_SIDE_PX = 8192  # DeepSeek refuses longer sides
MIN_PICTURE_PX = 32
SMALL_TEXT_PX = 14  # below this, Vision misread digits in our tests while reporting confidence 1.0

_CHART_TAG = "{http://schemas.openxmlformats.org/drawingml/2006/chart}chart"
_CHART_PART = re.compile(r"(word|xl|ppt)/charts/chart\d*\.xml")
_RELATION = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_DRAWING = "{http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing}"
_OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")  # container of encrypted and of pre-2007 Office files
_DOCTYPES = [("<!DOCTYPE").encode(enc) for enc in ("utf-8", "utf-16-le", "utf-16-be")]
NEWER_CHARTS = "charts of newer types (such as waterfall, treemap or funnel)"
# Parts whose content this module does not read. Their presence is reported, not ignored.
_UNREAD_PARTS = {
    ".docx": {"word/header": "headers", "word/footer": "footers", "word/footnotes": "footnotes",
              "word/endnotes": "endnotes", "word/comments": "comments", "word/media/": "pictures",
              "word/charts/chartEx": NEWER_CHARTS, "word/diagrams/": "SmartArt"},
    ".xlsx": {"xl/comments": "comments", "xl/threadedComments/": "threaded comments", "xl/media/": "pictures",
              "xl/charts/chartEx": NEWER_CHARTS},
    ".pptx": {"ppt/comments": "comments", "ppt/media/": "pictures", "ppt/charts/chartEx": NEWER_CHARTS,
              "ppt/diagrams/": "SmartArt"},
}


class DocumentError(ValueError):
    """An import cannot safely or reliably be completed."""


@dataclass(frozen=True)
class Unit:
    unit_type: str
    locator: str
    content: str
    method: str
    warnings: tuple[str, ...] = ()
    confidence: float | None = None  # OCR only; digital text has none


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _check_office(path: Path, suffix: str, max_expanded: int, doc: dict) -> None:
    """Refuse unsafe archives before a parser opens them; collect properties and unread parts."""
    with path.open("rb") as f:
        if f.read(8) == _OLE_MAGIC:
            if "EncryptedPackage".encode("utf-16-le") in path.read_bytes():
                raise DocumentError("The file is encrypted. Remove the password in Office and import the unlocked copy.")
            raise DocumentError(f"The file is in an old binary Office format, not {suffix}. Save it as {suffix} first.")
    with zipfile.ZipFile(path) as archive:
        parts = archive.infolist()
        if any(p.flag_bits & 1 for p in parts):
            raise DocumentError("The file is encrypted. Import an unlocked copy.")
        # zipfile never reads past the declared size, so the declared total is a real upper bound.
        if sum(p.file_size for p in parts) > max_expanded:
            raise DocumentError(f"The file expands beyond the {max_expanded // 2**20} MiB limit.")
        for part in parts:
            data = archive.read(part)  # also verifies the part's checksum
            if part.filename.lower().endswith((".xml", ".rels")) and any(d in data for d in _DOCTYPES):
                raise DocumentError("The file contains an XML document type declaration, which Office files never use.")
        if (MEDIA_TYPES[suffix] + ".main+xml").encode() not in archive.read("[Content_Types].xml"):
            raise DocumentError(f"The content is not a {suffix} document. Check the file extension.")
        if b"purl.oclc.org/ooxml" in archive.read("_rels/.rels"):
            raise DocumentError(f"Strict Open XML is not supported. Save the file as a normal {suffix} file.")
        names = archive.namelist()
        if "docProps/core.xml" in names:  # read directly: the libraries invent defaults when it is missing
            doc["metadata"]["properties"] = {
                el.tag.rpartition("}")[2]: el.text for el in ElementTree.fromstring(archive.read("docProps/core.xml"))}
    if charts := sum(bool(_CHART_PART.fullmatch(n)) for n in names):
        doc["metadata"]["charts"] = charts
    for prefix, label in _UNREAD_PARTS[suffix].items():
        if any(n.startswith(prefix) for n in names):
            doc["warnings"].append(f"The file contains {label}, which were not extracted.")


def _structure(locator: str, merged: list[str], **more) -> Iterator[Unit]:
    """Which cells of a table are merged, so that a null cell can be understood."""
    content = ({"merged_cells": merged} if merged else {}) | more
    if content:
        yield Unit("table_structure", f"{locator}/structure", _dumps(content), "derived")


def _chart(locator: str, blob: bytes, method: str, **more) -> Iterator[Unit]:
    from orchestra import charts
    try:
        content, notes = charts.read(blob)
    except Exception as e:  # one broken chart must not stop the import of the rest
        content, notes = {}, (f"This chart could not be read ({type(e).__name__}).",)
    yield Unit("chart_metadata", locator, _dumps(content | more), method, notes)


def _layout_table(locator: str, table, method: str, notes: tuple = (), confidence: float | None = None) -> Iterator[Unit]:
    """A table rebuilt from the layout of a page or scan."""
    notes = (f"Rows and columns were worked out from {table.basis}; check them against the original.", *notes)
    if table.rotated:
        notes += ("Contains rotated text, whose letters may be out of order.",)
    if table.beside:
        notes += ("Print next to this table was not read; a column may be missing.",)
    yield Unit("table", locator, _dumps(table.rows), method, notes, confidence)
    yield from _structure(locator, table.merged, bounding_box=[
        round(v, 5) for v in (table.box[0], 1 - table.box[3], table.box[2] - table.box[0], table.box[3] - table.box[1])])


def _table_warnings(doc: dict, unclear: list[str], late: list[str]) -> None:
    rebuilt = [u["locator"] for u in doc["units"] if u["unit_type"] == "table"]
    if rebuilt:
        doc["warnings"].append(f"{len(rebuilt)} tables were rebuilt from the page layout; check their rows and columns"
                               f" against the original: {_some(rebuilt)}.")
    if unclear:
        doc["warnings"].append(f"Text that looks like a table, but without clear columns, was left as plain text on:"
                               f" {_some(unclear)}.")
    if late:
        doc["warnings"].append("Scans on which tables were not looked for, or only in part, because it took too long:"
                               f" {_some(late)}.")


def _some(names: list[str]) -> str:
    return ", ".join(names[:20]) + (f" and {len(names) - 20} more" if len(names) > 20 else "")


def _ocr_units(scan, source: str, doc: dict, budget, unclear: list[str], late: list[str]) -> Iterator[Unit]:
    from orchestra import ocr, tables
    record = doc["metadata"].setdefault("ocr", ocr.engine() | {"sources": [], "regions": 0, "uncertain_regions": 0})
    record["sources"].append(source)
    for n, (text, confidence, box, height) in enumerate(scan.regions, 1):
        notes = []
        if not text:
            notes.append("Text was detected but could not be read.")
        elif confidence < LOW_CONFIDENCE:
            notes.append("Low OCR confidence; check this text against the original.")
        if height < SMALL_TEXT_PX:
            notes.append("Very small text; check it against the original even if confidence is high.")
        record["regions"] += 1
        record["uncertain_regions"] += bool(notes)
        yield Unit("ocr_region", f"{source}/region:{n}", _dumps({"text": text, "bounding_box": box}), ocr.METHOD,
                   tuple(notes), confidence)
    page, in_time = tables.Page([], 0), scan.in_time
    try:  # the text is already there; only its tables can be lost
        with budget.spend(SCAN_TABLES_S):
            page = tables.read_scan(scan)
    except tables.OutOfTime:
        in_time = False
    except Exception:
        page = tables.Page([], 1)
    unclear += [source] * bool(page.unclear)
    late += [source] * bool(scan.regions and not in_time)
    for n, table in enumerate(page.tables, 1):
        notes = ("The text is from OCR.",)
        if all(any(re.search(rf"\d{sign}\d{{3}}(?!\d)", cell or "") for row in table.rows for cell in row) for sign in (",", r"\.")):
            notes += ("Some numbers have a comma before three digits and others a period. OCR confuses the two in small text,"
                      " which changes a number by a factor of 1,000.",)
        yield from _layout_table(f"{source}/table:{n}", table, ocr.METHOD, notes,
                                 min(scan.regions[i][1] for i in table.parts))


def _ocr_warnings(doc: dict) -> None:
    from orchestra import ocr
    if record := doc["metadata"].get("ocr"):
        if record["regions"]:
            doc["warnings"].append(f"{record['regions']} text regions were read by OCR, {record['uncertain_regions']} of"
                                   " them uncertain. OCR can be wrong even at high confidence; check the original.")
        if missing := set(ocr.LANGUAGES) - set(record["languages"]):
            doc["warnings"].append(f"This Mac's OCR does not support: {', '.join(sorted(missing))}.")


def _picture_px(page) -> int:
    """Longest side, in pixels, of the pictures placed directly on the page; 0 if there are none."""
    def entry(parent, key):  # a broken reference resolves to a null object
        value = parent[key] if key in parent else None
        return value if isinstance(value, dict) else {}
    objects = entry(entry(page, "/Resources"), "/XObject")
    pictures = [p for p in (entry(objects, name) for name in objects) if p.get("/Subtype") == "/Image"]
    return max((int(p[side]) for p in pictures for side in ("/Width", "/Height") if side in p), default=0)


def _pdf(path: Path, doc: dict, limit: int) -> Iterator[Unit]:
    from pypdf import PdfReader
    reader = PdfReader(path, strict=True)
    if reader.is_encrypted:
        raise DocumentError("The PDF is encrypted. Import an unlocked copy.")
    doc["metadata"] = {"page_count": len(reader.pages),
                       "properties": {k.lstrip("/"): str(v) for k, v in (reader.metadata or {}).items()}}
    from orchestra import tables
    budget = tables.Budget(SCANS_TABLES_S, until=time.monotonic() + TABLES_UNTIL_S)
    unread = pictures = 0
    pages, digital, unclear, late = None, [], [], []
    for number, page in enumerate(reader.pages, 1):
        text = page.extract_text() or ""
        if text.strip():
            pictures += _picture_px(page) > 0
            digital.append(number)
            yield Unit("page_text", f"page:{number}", text, "pypdf")
            continue
        from orchestra import ocr  # loads Apple frameworks, so only when a page needs it
        pages = pages or ocr.open_pdf(path)
        scan = ocr.read_page(pages, number, limit, _picture_px(page), budget)
        unread += not scan.regions
        yield Unit("page_text", f"page:{number}", text, "pypdf", (
            "No digital text; see the OCR regions of this page." if scan.regions
            else "No digital text, and OCR found no readable text (blank or unreadable page).",))
        yield from _ocr_units(scan, f"page:{number}", doc, budget, unclear, late)
    if digital:  # all text is there now, so this may use the time up to the end
        yield from _pdf_tables(path, doc, digital, budget.until - time.monotonic(), unclear)
    if unread:
        doc["warnings"].append(f"No readable text on {unread} of {number} pages (blank or unreadable).")
    if pictures:
        doc["warnings"].append(f"{pictures} of {number} pages contain digital text and pictures; text inside those pictures"
                               " was not read.")
    _table_warnings(doc, unclear, late)
    _ocr_warnings(doc)


def _pdf_tables(path: Path, doc: dict, digital: list[int], seconds: float, unclear: list[str]) -> Iterator[Unit]:
    """Look for tables last, and only as long as time allows: the text of every page is already there."""
    from orchestra import tables
    texts = {u["locator"]: u for u in doc["units"] if u["unit_type"] == "page_text"}
    try:
        # Pages with the most digits first, in case the time is not enough for all.
        order = sorted(digital, key=lambda n: -sum(ch.isdigit() for ch in texts[f"page:{n}"]["content"]))
        pages, failed = tables.read_pdf(path, order, seconds)
    except Exception:  # pdfplumber refuses some files that pypdf reads
        pages, failed = {}, len(digital)
    drawings = []
    for number, page in sorted(pages.items()):
        for n, table in enumerate(page.tables, 1):
            yield from _layout_table(f"page:{number}/table:{n}", table, "pdfplumber")
        if page.unclear:
            unclear.append(f"page:{number}")
        if page.drawings:
            drawings.append(f"page:{number}")
            texts[f"page:{number}"]["warnings"] += ("The page has a drawing, for example a chart or diagram. Only its text"
                                                    " was read, not its values.",)
    doc["units"].sort(key=lambda u: int(u["locator"].partition("/")[0].removeprefix("page:")))  # back to page order
    if drawings:
        doc["warnings"].append(f"Drawings, for example charts or diagrams, were not read except for their text on:"
                               f" {_some(drawings)}.")
    if missed := [f"page:{n}" for n in digital if n not in pages]:
        doc["warnings"].append(f"Tables were not looked for on {len(missed)} of {len(digital)} pages with digital text"
                               + (f" ({failed} could not be analysed)" if failed else ", because the file is too long")
                               + f": {_some(missed)}.")


def _check_image(path: Path, limit: int) -> tuple[int, int, int]:
    """The size and EXIF orientation of an image that is safe to decode."""
    from PIL import Image, UnidentifiedImageError
    Image.MAX_IMAGE_PIXELS = None  # the limit below applies instead
    try:
        image = Image.open(path, formats=[MEDIA_TYPES[path.suffix].removeprefix("image/").upper()])
    except UnidentifiedImageError:
        raise DocumentError(f"The content is not a readable {path.suffix} image. Check the file extension.") from None
    with image:
        width, height = image.size
        if width * height * 4 > limit:
            raise DocumentError(f"The image expands beyond the {limit // 2**20} MiB limit.")
        image.load()  # refuses damaged files; Apple's decoder would return a partly grey picture
        return width, height, image.getexif().get(0x0112, 1)


def _upright(orientation: int) -> int:
    return orientation if orientation in range(1, 9) else 1


def _image(path: Path, doc: dict, limit: int) -> Iterator[Unit]:
    from orchestra import ocr, tables
    width, height, orientation = _check_image(path, limit)
    doc["metadata"]["image"] = {"width": width, "height": height, "exif_orientation": orientation}
    budget = tables.Budget(SCANS_TABLES_S)
    scan = ocr.read_image(path, width, height, _upright(orientation), budget)
    unclear, late = [], []
    yield from _ocr_units(scan, "image:1", doc, budget, unclear, late)
    _table_warnings(doc, unclear, late)
    _ocr_warnings(doc)


def _docx(path: Path, doc: dict, limit: int) -> Iterator[Unit]:
    from docx import Document
    from docx.table import Table
    document = Document(str(path))
    if document.element.xpath(".//w:sdt | .//w:txbxContent | .//w:ins | .//w:moveTo | .//w:fldSimple"
                              " | .//w:smartTag | .//w:customXml | .//m:oMath"):
        doc["warnings"].append("Some text is in content controls, text boxes, fields, equations or tracked"
                               " changes and may be missing.")
    paragraphs = tables = 0
    for block in document.iter_inner_content():  # reading order; each kind keeps its own number
        if isinstance(block, Table):
            tables += 1
            locator = f"table:{tables}"
            yield from _docx_table(block, locator)
        else:
            paragraphs += 1  # blank paragraphs count, so the number matches the document
            locator = f"paragraph:{paragraphs}"
            if block.text.strip():
                yield Unit("text", locator, block.text, "python-docx")
        links = dict.fromkeys(e.get(_RELATION + "id") for e in block._element.iter(_CHART_TAG))
        for n, link in enumerate(links, 1):
            part = document.part.related_parts.get(link)
            yield from _chart(f"{locator}/chart:{n}", part.blob if part else b"", "chart xml")


def _docx_table(table, locator: str) -> Iterator[Unit]:
    rows, spans, nested = [], {}, []
    for r, row in enumerate(table.rows, 1):
        cells = [None] * min(row.grid_cols_before, MAX_WORD_COLUMNS)  # a row may start after the first column
        for cell in row.cells:
            # A merged cell is returned once per grid position: keep the first, null for the rest.
            here, merged = f"R{r}C{len(cells) + 1}", cell._tc in spans
            spans[cell._tc] = (spans[cell._tc][0] if merged else here, here)
            cells.append(None if merged else cell.text)
            if not merged:
                nested += [(f"{locator}/cell:{here}/table:{n}", inner) for n, inner in enumerate(cell.tables, 1)]
        rows.append(cells)
    yield Unit("table", locator, _dumps(rows), "python-docx")
    yield from _structure(locator, [f"{first}:{last}" for first, last in spans.values() if first != last])
    for inner_locator, inner in nested:
        yield from _docx_table(inner, inner_locator)


def _plain(value):
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    return str(value) if isinstance(value, dt.timedelta) else value


class _Layout:
    """What openpyxl leaves out in its fast read-only mode: merged cells, named tables and charts.

    Read from the archive parts directly. A problem here is reported and never stops the import of the cells.
    """

    def __init__(self, path: Path, doc: dict):
        self.archive, self.doc = zipfile.ZipFile(path), doc

    def _related(self, part: str, kind: str) -> list:
        from openpyxl.packaging.relationship import get_dependents, get_rels_path
        name = get_rels_path(part)
        if name not in self.archive.namelist():
            return []
        return [r for r in get_dependents(self.archive, name) if r.Type.endswith("/" + kind)]

    def _failed(self, what: str, error: Exception) -> None:
        self.doc["warnings"].append(f"{what} could not be read ({type(error).__name__}).")

    def structure(self, ws) -> Iterator[Unit]:
        try:
            merged, named = [], []
            with self.archive.open(ws._worksheet_path) as f:
                for _, element in ElementTree.iterparse(f):
                    if element.tag == _SHEET + "mergeCell":
                        merged.append(element.get("ref"))
                    elif element.tag == _SHEET + "row":
                        element.clear()
            for rel in self._related(ws._worksheet_path, "table"):
                table = ElementTree.fromstring(self.archive.read(rel.target))
                named.append({"name": table.get("displayName"), "range": table.get("ref"),
                              "header_rows": int(table.get("headerRowCount", 1)),
                              "total_rows": int(table.get("totalsRowCount", 0)),
                              "columns": [c.get("name") for c in table.iter(_SHEET + "tableColumn")]})
        except Exception as e:
            self._failed("Merged cells and named tables of a sheet", e)
            return
        if content := ({"merged_cells": merged} if merged else {}) | ({"tables": named} if named else {}):
            yield Unit("table_structure", f"sheet:{ws.title}!structure", _dumps(content), "sheet xml")

    def chart_sheets(self, taken: set[str]) -> list[tuple[str, str]]:
        try:
            parts = {r.id: r.target for r in self._related("xl/workbook.xml", "chartsheet")}
            sheets = ElementTree.fromstring(self.archive.read("xl/workbook.xml")).iter(_SHEET + "sheet") if parts else ()
            found = {s.get("name"): parts[s.get(_RELATION + "id")] for s in sheets if s.get(_RELATION + "id") in parts}
            return [(name, part) for name, part in found.items() if name not in taken]
        except Exception as e:
            self._failed("Chart sheets", e)
            return []

    def charts(self, sheet: str, part: str) -> Iterator[Unit]:
        found = []
        try:
            for drawing in self._related(part, "drawing"):
                root = ElementTree.fromstring(self.archive.read(drawing.target))
                if any(True for tag in ("sp", "cxnSp") for _ in root.iter(_DRAWING + tag)):
                    self.doc["warnings"].append("A sheet contains text boxes or shapes, which were not extracted.")
                targets = {r.id: r.target for r in self._related(drawing.target, "chart")}
                for anchor in root:
                    corner = anchor.find(_DRAWING + "from")
                    place = {"anchor": _cell_name(corner)} if corner is not None else {}
                    found += [(self.archive.read(targets[c.get(_RELATION + "id")]), place)
                              for c in anchor.iter(_CHART_TAG) if c.get(_RELATION + "id") in targets]
        except Exception as e:
            self._failed("Charts of a sheet", e)
        for n, (blob, place) in enumerate(found, 1):
            yield from _chart(f"sheet:{sheet}!chart:{n}", blob, "chart xml", **place)


def _cell_name(corner) -> str:
    from openpyxl.utils import get_column_letter
    return f"{get_column_letter(int(corner.findtext(_DRAWING + 'col')) + 1)}{int(corner.findtext(_DRAWING + 'row')) + 1}"


def _xlsx(path: Path, doc: dict, limit: int) -> Iterator[Unit]:
    from openpyxl import load_workbook
    # openpyxl returns either formulas or the values Excel stored, so the file is read twice in step.
    formulas = load_workbook(path, read_only=True, keep_links=False)
    stored = load_workbook(path, read_only=True, keep_links=False, data_only=True)
    sheets = [{"name": ws.title, "state": ws.sheet_state} for ws in formulas.worksheets]
    layout = _Layout(path, doc)
    if len({s["name"] for s in sheets}) != len(sheets):
        raise DocumentError("The workbook is malformed: two worksheets have the same name.")
    doc["metadata"]["sheets"] = sheets
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for ws, stored_ws in zip(formulas.worksheets, stored.worksheets, strict=True):
            yield from layout.structure(ws)
            for sheet in (ws, stored_ws):
                sheet.reset_dimensions()  # a wrong declared size would silently cut off cells
            for n, rows in enumerate(zip(ws.iter_rows(), stored_ws.iter_rows(), strict=True), 1):
                if n > MAX_EXCEL_ROWS:
                    raise DocumentError("The workbook is malformed: a row number is beyond Excel's limit.")
                # openpyxl replaces a date it cannot convert with "#VALUE!"; that is not in the file.
                bad_dates = {str(w.message).split()[1] for w in caught if "marked as a date" in str(w.message)}
                caught.clear()
                for cell, stored_cell in zip(*rows, strict=True):
                    if cell.value is None:
                        continue
                    notes = []
                    result = _plain(stored_cell.value)
                    if cell.coordinate in bad_dates:
                        result = None
                        notes.append("The stored number is outside Excel's date range and was not read.")
                    if cell.data_type == "f":  # not "starts with '='": that can be ordinary text
                        formula = cell.value
                        if not isinstance(formula, str):  # array formula or data table
                            formula = dict(formula) | {"text": getattr(formula, "text", None)}
                        payload = {"formula": formula, "cached_value": result}
                        if stored_cell.value is None:
                            notes.append("The file stores no cached value, or an empty one; nothing was calculated.")
                    else:
                        payload = {"value": result}
                    if cell.number_format != "General":
                        payload["number_format"] = cell.number_format
                    yield Unit("cell", f"sheet:{ws.title}!{cell.coordinate}", _dumps(payload), "openpyxl", tuple(notes))
            yield from layout.charts(ws.title, ws._worksheet_path)
        for name, part in layout.chart_sheets({s["name"] for s in sheets}):
            yield from layout.charts(name, part)


def _shapes(shapes, prefix: str) -> Iterator[tuple[str, object]]:
    from pptx.shapes.group import GroupShape
    for i, shape in enumerate(shapes, 1):
        locator = f"{prefix}/shape:{i}"
        if isinstance(shape, GroupShape):
            yield from _shapes(shape.shapes, locator)
        else:
            yield locator, shape


def _pptx(path: Path, doc: dict, limit: int) -> Iterator[Unit]:
    from pptx import Presentation
    slides = Presentation(str(path)).slides
    doc["metadata"]["slide_count"] = len(slides)
    for number, slide in enumerate(slides, 1):
        for locator, shape in _shapes(slide.shapes, f"slide:{number}"):
            if shape.has_text_frame and shape.text_frame.text.strip():
                yield Unit("text", locator, shape.text_frame.text, "python-pptx")
            if shape.has_table:
                rows = [[None if cell.is_spanned else cell.text for cell in row.cells] for row in shape.table.rows]
                yield Unit("table", locator, _dumps(rows), "python-pptx")
                yield from _structure(locator, [
                    f"R{r}C{c}:R{r + cell.span_height - 1}C{c + cell.span_width - 1}"
                    for r, row in enumerate(shape.table.rows, 1) for c, cell in enumerate(row.cells, 1)
                    if cell.is_merge_origin])
            if shape.has_chart:
                yield from _chart(locator, shape.chart.part.blob, "chart xml")
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame
            if notes is not None and notes.text.strip():
                yield Unit("text", f"slide:{number}/notes", notes.text, "python-pptx")


_EXTRACTORS = {".pdf": _pdf, ".docx": _docx, ".xlsx": _xlsx, ".pptx": _pptx,
               ".jpg": _image, ".jpeg": _image, ".png": _image}


def extract(path: Path, suffix: str, max_expanded: int) -> dict:
    """Return {"units": [...], "metadata": {...}, "warnings": [...]} or raise DocumentError."""
    doc = {"units": [], "metadata": {}, "warnings": []}
    chars = 0
    try:
        if suffix in _UNREAD_PARTS:
            _check_office(path, suffix, max_expanded, doc)
        for unit in _EXTRACTORS[suffix](path, doc, max_expanded):
            chars += len(unit.content)
            if len(doc["units"]) >= MAX_UNITS or chars > MAX_CHARS:
                raise DocumentError(f"The file holds more than {MAX_UNITS:,} cells or text blocks,"
                                    f" or {MAX_CHARS:,} characters. Split it into smaller files.")
            # PDF fonts can yield half a surrogate pair, which SQLite cannot store.
            text = unit.content.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
            doc["units"].append(asdict(unit) | {"content": text})
    except DocumentError:
        raise
    except Exception as e:
        raise DocumentError(f"The {suffix} file is malformed or uses a feature the parser does not support"
                            f" ({type(e).__name__}).") from e
    if unread := doc["metadata"].get("charts", 0) - sum(u["unit_type"] == "chart_metadata" for u in doc["units"]):
        if unread > 0:
            doc["warnings"].append(f"{unread} charts were not extracted, for example charts in a header or text box.")
    if not doc["units"]:
        doc["warnings"].append("No extractable text was found.")
    doc["warnings"] = list(dict.fromkeys(doc["warnings"]))  # the same one can come from several sheets
    return doc


def picture(path: Path, suffix: str, max_expanded: int, part: str, region: list[float]) -> dict:
    """Draw one region of a PDF page or image as a PNG file, as it is seen and without the file's embedded properties.
    The region is left, top, right, bottom in percent, measured from the top left corner."""
    from PIL import Image

    from orchestra import ocr
    try:
        if suffix == ".pdf":
            context = ocr.draw_page(ocr.open_pdf(path), int(part.removeprefix("page:")), max_expanded)
        else:
            width, height, orientation = _check_image(path, max_expanded)
            context = ocr.draw_image(path, width, height, _upright(orientation))
        whole = ocr.to_pil(context).convert("RGB")
        image = whole.crop([round(v / 100 * side) for v, side in zip(region, whole.size * 2)])
        if min(image.size) < MIN_PICTURE_PX:
            raise DocumentError(f"The region is too small: it needs at least {MIN_PICTURE_PX} pixels on each side.")
        if (scale := min((PICTURE_PX / (image.width * image.height)) ** 0.5, MAX_PICTURE_SIDE_PX / max(image.size))) < 1:
            image = image.resize([max(1, int(side * scale)) for side in image.size], Image.Resampling.LANCZOS)
        out = io.BytesIO()
        image.save(out, "PNG")
    except DocumentError:
        raise
    except Exception as e:
        raise DocumentError(f"This part of the {suffix} file could not be drawn ({type(e).__name__}).") from e
    return {"png": base64.b64encode(out.getvalue()).decode(), "width": image.width, "height": image.height}


if __name__ == "__main__":
    file, ext, limit, *selected = sys.argv[1:]
    with contextlib.redirect_stdout(sys.stderr):  # stdout carries only the JSON result
        try:
            if selected:
                output = picture(Path(file), ext, int(limit), selected[0], json.loads(selected[1]))
            else:
                output = extract(Path(file), ext, int(limit))
        except DocumentError as error:
            output = {"error": str(error)}
    json.dump(output, sys.stdout)
    sys.stdout.flush()
    os._exit(0)  # macOS may still be releasing OCR objects on its own threads, which crashes a normal shutdown at random
