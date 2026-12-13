"""Text extraction for one PDF, Office or image file, run in its own process.

documents.py starts this module as a child process, so a parser that hangs, crashes or prints
cannot block the MCP server or corrupt its stdio stream. There is no provider client, network
code or database access here. Extracted text is untrusted data: it is returned, never interpreted.

Error messages are fixed strings. Parser errors can quote the document, and messages reach
Claude Desktop, so only the error type is passed on.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import sys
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
SMALL_TEXT_PX = 14  # below this, Vision misread digits in our tests while reporting confidence 1.0

_OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")  # container of encrypted and of pre-2007 Office files
_DOCTYPES = [("<!DOCTYPE").encode(enc) for enc in ("utf-8", "utf-16-le", "utf-16-be")]
# Parts whose content this slice does not read. Their presence is reported, not ignored.
_UNREAD_PARTS = {
    ".docx": {"word/header": "headers", "word/footer": "footers", "word/footnotes": "footnotes",
              "word/endnotes": "endnotes", "word/comments": "comments", "word/media/": "pictures",
              "word/charts/": "charts", "word/diagrams/": "SmartArt"},
    ".xlsx": {"xl/comments": "comments", "xl/threadedComments/": "threaded comments", "xl/media/": "pictures",
              "xl/charts/": "charts", "xl/chartsheets/": "chart sheets", "xl/drawings/drawing": "drawings"},
    ".pptx": {"ppt/comments": "comments", "ppt/media/": "pictures", "ppt/diagrams/": "SmartArt"},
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
    for prefix, label in _UNREAD_PARTS[suffix].items():
        if any(n.startswith(prefix) for n in names):
            doc["warnings"].append(f"The file contains {label}, which were not extracted.")


def _ocr_units(regions: list[tuple], source: str, doc: dict) -> Iterator[Unit]:
    from orchestra import ocr
    record = doc["metadata"].setdefault("ocr", ocr.engine() | {"sources": [], "regions": 0, "uncertain_regions": 0})
    record["sources"].append(source)
    for n, (text, confidence, box, height) in enumerate(regions, 1):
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
    unread = pictures = 0
    scan = None
    for number, page in enumerate(reader.pages, 1):
        text = page.extract_text() or ""
        if text.strip():
            pictures += _picture_px(page) > 0
            yield Unit("page_text", f"page:{number}", text, "pypdf")
            continue
        from orchestra import ocr  # loads Apple frameworks, so only when a page needs it
        scan = scan or ocr.open_pdf(path)
        regions = ocr.read_page(scan, number, limit, _picture_px(page))
        unread += not regions
        yield Unit("page_text", f"page:{number}", text, "pypdf", (
            "No digital text; see the OCR regions of this page." if regions
            else "No digital text, and OCR found no readable text (blank or unreadable page).",))
        yield from _ocr_units(regions, f"page:{number}", doc)
    if unread:
        doc["warnings"].append(f"No readable text on {unread} of {number} pages (blank or unreadable).")
    if pictures:
        doc["warnings"].append(f"{pictures} of {number} pages contain digital text and pictures; text inside those pictures"
                               " was not read.")
    _ocr_warnings(doc)


def _image(path: Path, doc: dict, limit: int) -> Iterator[Unit]:
    from PIL import Image, UnidentifiedImageError

    from orchestra import ocr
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
        orientation = image.getexif().get(0x0112, 1)
    doc["metadata"]["image"] = {"width": width, "height": height, "exif_orientation": orientation}
    regions = ocr.read_image(path, width, height, orientation if orientation in range(1, 9) else 1)
    yield from _ocr_units(regions, "image:1", doc)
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
        if not isinstance(block, Table):
            paragraphs += 1  # blank paragraphs count, so the number matches the document
            if block.text.strip():
                yield Unit("text", f"paragraph:{paragraphs}", block.text, "python-docx")
            continue
        tables += 1
        seen, rows, nested = set(), [], False
        for row in block.rows:
            # A merged cell is returned once per grid position: keep the first, null for the rest.
            cells = []
            for cell in row.cells:
                cells.append(None if cell._tc in seen else cell.text)
                seen.add(cell._tc)
                nested = nested or bool(cell.tables)
            rows.append(cells)
        yield Unit("table", f"table:{tables}", _dumps(rows), "python-docx",
                   ("A table nested in a cell was not extracted.",) if nested else ())


def _plain(value):
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    return str(value) if isinstance(value, dt.timedelta) else value


def _xlsx(path: Path, doc: dict, limit: int) -> Iterator[Unit]:
    from openpyxl import load_workbook
    # openpyxl returns either formulas or the values Excel stored, so the file is read twice in step.
    formulas = load_workbook(path, read_only=True, keep_links=False)
    stored = load_workbook(path, read_only=True, keep_links=False, data_only=True)
    sheets = [{"name": ws.title, "state": ws.sheet_state} for ws in formulas.worksheets]
    if len({s["name"] for s in sheets}) != len(sheets):
        raise DocumentError("The workbook is malformed: two worksheets have the same name.")
    doc["metadata"]["sheets"] = sheets
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for ws, stored_ws in zip(formulas.worksheets, stored.worksheets, strict=True):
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


def _shapes(shapes, prefix: str) -> Iterator[tuple[str, object]]:
    from pptx.shapes.group import GroupShape
    for i, shape in enumerate(shapes, 1):
        locator = f"{prefix}/shape:{i}"
        if isinstance(shape, GroupShape):
            yield from _shapes(shape.shapes, locator)
        else:
            yield locator, shape


def _chart(chart) -> dict:
    try:
        kind = chart.chart_type.name
    except (NotImplementedError, IndexError):  # a chart type python-pptx does not know
        kind = None
    titled = chart.has_title and chart.chart_title.has_text_frame
    return {"chart_type": kind, "title": chart.chart_title.text_frame.text if titled else None}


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
            if shape.has_chart:
                yield Unit("chart_metadata", locator, _dumps(_chart(shape.chart)), "python-pptx",
                           ("Chart values were not extracted.",))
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
    if not doc["units"]:
        doc["warnings"].append("No extractable text was found.")
    return doc


if __name__ == "__main__":
    file, ext, limit = sys.argv[1:]
    with contextlib.redirect_stdout(sys.stderr):  # stdout carries only the JSON result
        try:
            output = extract(Path(file), ext, int(limit))
        except DocumentError as error:
            output = {"error": str(error)}
    json.dump(output, sys.stdout)
