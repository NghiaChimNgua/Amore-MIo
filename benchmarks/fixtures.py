"""The inputs of the benchmark: made-up files together with what is in them. Nothing is read from outside.

One seed decides all text and numbers. A scan is the picture of a digital page that this module drew itself, so the
content of both is known exactly.
"""

from __future__ import annotations

import hashlib
import io
import json
import random
import unicodedata
import zipfile
from dataclasses import asdict, dataclass
from datetime import datetime

import AppKit
import docx
import pptx
import Quartz
import xlsxwriter
from Foundation import NSMakePoint, NSMutableData, NSString
from PIL import Image, ImageChops, ImageDraw, ImageFilter
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches
from pypdf import PdfReader, PdfWriter

SEED = 7
WIDTH, HEIGHT = 595, 842  # A4 in points
PAGES = 10                # tables of each kind, one on each page
FONT = "ArialMT"          # has the Vietnamese letters; part of macOS


@dataclass(frozen=True)
class File:
    suite: str
    case: str
    name: str
    data: bytes
    pages: int
    truth: object


@dataclass(frozen=True)
class Evidence:
    category: str
    expected: str  # genuine, false or memory
    source: str    # context, document or task
    quote: str
    part: str = ""
    named: str = ""  # the source that the answer names, when it is not the one above


# --- text --------------------------------------------------------------------------

ENGLISH = ["Supplier {a} delivers {n} units within {d} days", "Freight for route {a} costs {n} USD per container",
           "The safety stock of warehouse {a} is {n} pallets", "Late delivery costs {p}% of the order value per week",
           "Demand in quarter {q} fell by {p}% to {n} units", "Reorder point: {n} units, lead time {d} days"]
VIETNAMESE = ["Nhà cung cấp {a} giao {n} thùng trong {d} ngày", "Cước vận tải đường biển tuyến {a} là {n} đồng",
              "Tồn kho an toàn của kho {a} là {n} kiện hàng", "Giao hàng trễ bị phạt {p}% giá trị đơn hàng mỗi tuần",
              "Nhu cầu quý {q} giảm {p}% xuống còn {n} sản phẩm", "Điểm đặt hàng lại: {n} chiếc, thời gian chờ {d} ngày"]
LABELS = ["Freight", "Port fees", "Storage", "Insurance", "Customs", "Packing", "Inland haulage", "Handling",
          "Inspection", "Fuel surcharge", "Demurrage", "Documentation"]


def _sentences(rng: random.Random, patterns: list[str], count: int) -> list[str]:
    return [patterns[i % len(patterns)].format(a=rng.choice("ABCDEFGH") + str(rng.randint(10, 99)), n=f"{rng.randint(1000, 999999):,}",
                                               d=rng.randint(2, 90), p=f"{rng.uniform(0.5, 30):.1f}", q=rng.randint(1, 4))
            for i in range(count)]


# --- drawing -----------------------------------------------------------------------

def _rewritten(pages) -> bytes:
    """Without the time of writing, so that the same content gives the same bytes."""
    writer, out = PdfWriter(), io.BytesIO()
    for page in pages:
        writer.add_page(page)
    writer.write(out)
    return out.getvalue()


def _pdf(pages: list[dict]) -> bytes:
    """Digital pages. Each has `text` (x, y, text, size, whether x is the right edge), `lines` and `bars`; y runs down."""
    data = NSMutableData.data()
    context = Quartz.CGPDFContextCreate(Quartz.CGDataConsumerCreateWithCFData(data), Quartz.CGRectMake(0, 0, WIDTH, HEIGHT), None)
    for page in pages:
        Quartz.CGPDFContextBeginPage(context, None)
        AppKit.NSGraphicsContext.saveGraphicsState()
        AppKit.NSGraphicsContext.setCurrentContext_(AppKit.NSGraphicsContext.graphicsContextWithCGContext_flipped_(context, False))
        for x, y, text, size, right in page.get("text", ()):
            style = {AppKit.NSFontAttributeName: AppKit.NSFont.fontWithName_size_(FONT, size)}
            string = NSString.stringWithString_(text)
            box = string.sizeWithAttributes_(style)
            string.drawAtPoint_withAttributes_(NSMakePoint(x - box.width * right, HEIGHT - y - box.height / 2), style)
        AppKit.NSGraphicsContext.restoreGraphicsState()
        Quartz.CGContextSetLineWidth(context, 0.7)
        for x0, y0, x1, y1 in page.get("lines", ()):
            Quartz.CGContextMoveToPoint(context, x0, HEIGHT - y0)
            Quartz.CGContextAddLineToPoint(context, x1, HEIGHT - y1)
            Quartz.CGContextStrokePath(context)
        Quartz.CGContextSetRGBFillColor(context, 0.2, 0.4, 0.8, 1)
        for x, y, width, height in page.get("bars", ()):
            Quartz.CGContextFillRect(context, Quartz.CGRectMake(x, HEIGHT - y, width, height))
        Quartz.CGPDFContextEndPage(context)
    Quartz.CGPDFContextClose(context)
    return _rewritten(PdfReader(io.BytesIO(bytes(data))).pages)


def _pictures(pdf: bytes, dpi: int) -> list[Image.Image]:
    """The pages as a scanner without any fault would return them."""
    document = Quartz.CGPDFDocumentCreateWithProvider(Quartz.CGDataProviderCreateWithCFData(pdf))
    width, height, out = round(WIDTH * dpi / 72), round(HEIGHT * dpi / 72), []
    for number in range(1, Quartz.CGPDFDocumentGetNumberOfPages(document) + 1):
        context = Quartz.CGBitmapContextCreate(None, width, height, 8, 0, Quartz.CGColorSpaceCreateDeviceRGB(),
                                               Quartz.kCGImageAlphaNoneSkipLast)
        Quartz.CGContextSetRGBFillColor(context, 1, 1, 1, 1)
        Quartz.CGContextFillRect(context, Quartz.CGRectMake(0, 0, width, height))
        Quartz.CGContextScaleCTM(context, width / WIDTH, height / HEIGHT)
        Quartz.CGContextDrawPDFPage(context, Quartz.CGPDFDocumentGetPage(document, number))
        image = Quartz.CGBitmapContextCreateImage(context)
        out.append(Image.frombuffer("RGB", (width, height), Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(image)),
                                    "raw", "RGBX", Quartz.CGImageGetBytesPerRow(image), 1).convert("RGB"))
    return out


def _worn(picture: Image.Image, rng: random.Random) -> Image.Image:
    """Tilted, blurred and noisy, like a used copy on a cheap scanner."""
    grey = picture.convert("L").rotate(0.7, fillcolor=255, resample=Image.Resampling.BICUBIC).filter(ImageFilter.GaussianBlur(1))
    noise = Image.frombytes("L", grey.size, rng.randbytes(grey.width * grey.height)).point([v // 4 for v in range(256)])
    return ImageChops.subtract(grey, noise).convert("RGB")


def _saved(write) -> bytes:
    out = io.BytesIO()
    write(out)
    return out.getvalue()


def _png(picture: Image.Image) -> bytes:
    return _saved(lambda out: picture.save(out, "PNG"))


def _scan(pictures: list[Image.Image]) -> bytes:
    data = _saved(lambda out: pictures[0].save(out, "PDF", save_all=True, append_images=pictures[1:], resolution=200))
    return _rewritten(PdfReader(io.BytesIO(data)).pages)


# --- text and OCR ------------------------------------------------------------------

TOP, LEADING, PER_PAGE = 70, 18, 40


def _lines(sentences: list[str]) -> dict:
    return {"text": [(50, TOP + LEADING * i, s, 12, False) for i, s in enumerate(sentences)]}


def _text_files(rng: random.Random) -> list[File]:
    out = []
    for language, patterns in (("English", ENGLISH), ("Vietnamese", VIETNAMESE)):
        pages = [_sentences(rng, patterns, PER_PAGE) for _ in range(3)]
        truth = {f"page:{n}": "\n".join(page) for n, page in enumerate(pages, 1)}
        out.append(File("text", f"PDF, {language}", f"text-{language}.pdf", _pdf([_lines(p) for p in pages]), 3, truth))

    paragraphs = _sentences(rng, ENGLISH, 15) + _sentences(rng, VIETNAMESE, 15)
    document = docx.Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    out.append(File("text", "DOCX, both languages", "text.docx", _saved(document.save), 1,
                    {f"paragraph:{n}": p for n, p in enumerate(paragraphs, 1)}))

    slides, truth = pptx.Presentation(), {}
    for n in range(1, 6):
        slide = slides.slides.add_slide(slides.slide_layouts[6])
        body = _sentences(rng, ENGLISH, 2) + _sentences(rng, VIETNAMESE, 2)
        for i, sentence in enumerate(body[:3], 1):
            slide.shapes.add_textbox(Inches(1), Inches(i), Inches(8), Inches(0.6)).text_frame.text = sentence
            truth[f"slide:{n}/shape:{i}"] = sentence
        slide.notes_slide.notes_text_frame.text = truth[f"slide:{n}/notes"] = body[3]
    out.append(File("text", "PPTX, both languages", "text.pptx", _saved(slides.save), 5, truth))

    data, truth = io.BytesIO(), {}
    book = xlsxwriter.Workbook(data)
    book.set_properties({"created": datetime(2026, 1, 1)})
    sheet, percent = book.add_worksheet("Costs"), book.add_format({"num_format": "0.0%"})
    for row in range(1, 31):
        label, amount, share = f"{LABELS[row % len(LABELS)]} {row}", rng.randint(1000, 999999), round(rng.random(), 3)
        sheet.write(f"A{row}", label)
        sheet.write(f"B{row}", amount)
        sheet.write(f"C{row}", share, percent)
        sheet.write_formula(f"D{row}", f"=B{row}*2", None, amount * 2)
        for column, content in (("A", {"value": label}), ("B", {"value": amount}), ("C", {"value": share, "number_format": "0.0%"}),
                                ("D", {"formula": f"=B{row}*2", "cached_value": amount * 2})):
            truth[f"sheet:Costs!{column}{row}"] = json.dumps(content, ensure_ascii=False)
    book.close()
    return [*out, File("text", "XLSX, values and formulas", "text.xlsx", data.getvalue(), 1, truth)]


def _ocr_files(rng: random.Random) -> list[File]:
    out = []
    for language, patterns in (("English", ENGLISH), ("Vietnamese", VIETNAMESE)):
        sentences = _sentences(rng, patterns, PER_PAGE)
        page = _pdf([_lines(sentences)])
        truth = [((TOP + LEADING * i) / HEIGHT, s) for i, s in enumerate(sentences)]
        pictures = {f"{dpi} dpi": _pictures(page, dpi)[0] for dpi in (200, 96, 72)}
        pictures["200 dpi, worn"] = _worn(pictures["200 dpi"], rng)
        out += [File("ocr", f"{language}, {how}", f"ocr-{language}-{n}.png", _png(picture), 1, truth)
                for n, (how, picture) in enumerate(pictures.items(), 1)]
    return out


# --- tables ------------------------------------------------------------------------

def _rows(rng: random.Random) -> list[list[str]]:
    """A cost table: labels, then amounts, shares and changes, with a few empty cells and a last row of totals."""
    kinds = [rng.choice(("amount", "amount", "share", "change")) for _ in range(rng.randint(2, 5))]

    def value(kind: str) -> str:
        if rng.random() < 0.04:
            return ""
        return {"amount": f"{rng.randint(10, 99999):,}", "share": f"{rng.uniform(1, 99):.1f}%",
                "change": f"{rng.choice(('-', ''))}{rng.uniform(1, 40):.1f}"}[kind]
    labels = rng.sample(LABELS, rng.randint(4, 11))
    return [["Item", *(f"Q{n} {kind}" for n, kind in enumerate(kinds, 1))], *([label, *map(value, kinds)] for label in labels),
            ["Total", *(f"{rng.randint(100000, 999999):,}" for _ in kinds)]]


def _table_page(rows: list[list[str]], style: str) -> dict:
    left, top, first, height = 50, 110, 120, 22
    width = (WIDTH - 2 * left - first) / (len(rows[0]) - 1)
    edges = [left, *(left + first + width * n for n in range(len(rows[0])))]
    levels = [top + height * n for n in range(len(rows) + 1)]
    text = [(left, 70, "Logistics costs by item, thousand USD", 12, False)]
    for level, row in zip(levels, rows):
        text += [(edges[0] + 4, level + height / 2, row[0], 10, False)]
        text += [(edges[n + 1] - 5, level + height / 2, cell, 10, True) for n, cell in enumerate(row[1:], 1) if cell]
    across = {"full grid": levels, "few lines": [levels[0], levels[1], levels[-2], levels[-1]], "no lines": []}[style]
    down = edges if style == "full grid" else []
    return {"text": text, "lines": [(edges[0], y, edges[-1], y) for y in across] + [(x, levels[0], x, levels[-1]) for x in down]}


def _table_files(rng: random.Random) -> list[File]:
    out = []
    for style in ("full grid", "few lines", "no lines"):
        tables = [_rows(rng) for _ in range(PAGES)]
        truth = {f"page:{n}": rows for n, rows in enumerate(tables, 1)}
        digital = _pdf([_table_page(rows, style) for rows in tables])
        scans = {"scan": _pictures(digital, 200)}
        if style == "full grid":
            scans["worn scan"] = [_worn(p, rng) for p in scans["scan"]]
        slug = style.replace(" ", "-")
        out.append(File("tables", f"PDF, {style}", f"table-{slug}.pdf", digital, PAGES, truth))
        out += [File("tables", f"{kind}, {style}", f"table-{kind.replace(' ', '-')}-{slug}.pdf", _scan(pictures), PAGES, truth)
                for kind, pictures in scans.items()]

    prose = _pdf([_lines(_sentences(rng, patterns, PER_PAGE)) for patterns in (ENGLISH, VIETNAMESE) * 3])
    truth = {f"page:{n}": None for n in range(1, 7)}
    out += [File("tables", "PDF without tables", "prose.pdf", prose, 6, truth),
            File("tables", "scan without tables", "prose-scan.pdf", _scan(_pictures(prose, 200)), 6, truth)]

    document, slides, in_word, on_slides = docx.Document(), pptx.Presentation(), {}, {}
    for n in range(1, 4):
        rows = _rows(rng)
        slide = slides.slides.add_slide(slides.slide_layouts[6])
        for table in (document.add_table(len(rows), len(rows[0])),
                      slide.shapes.add_table(len(rows), len(rows[0]), Inches(1), Inches(1), Inches(8), Inches(4)).table):
            for r, row in enumerate(rows):
                for c, cell in enumerate(row):
                    table.cell(r, c).text = cell
            table.cell(0, 1).text = table.cell(0, 2).text = ""
            table.cell(0, 1).merge(table.cell(0, 2))
            table.cell(0, 1).text = "First half"
        rows[0][1:3] = "First half", None
        in_word[f"table:{n}"] = on_slides[f"slide:{n}/shape:1"] = rows
    return [*out, File("tables", "DOCX, merged cells", "tables.docx", _saved(document.save), 1, in_word),
            File("tables", "PPTX, merged cells", "tables.pptx", _saved(slides.save), 3, on_slides)]


# --- charts ------------------------------------------------------------------------

QUARTERS = ["Q1", "Q2", "Q3", "Q4"]


def _chart_files(rng: random.Random) -> list[File]:
    def content(title: str) -> dict:
        series = {name: [round(rng.uniform(1, 900), 1) for _ in QUARTERS] for name in ("North", "South", "Export")}
        series["South"][rng.randrange(4)] = None  # a gap
        return {"title": title, "categories": QUARTERS, "series": series}

    slides, on_slides = pptx.Presentation(), {}
    for n, kind in enumerate((XL_CHART_TYPE.COLUMN_CLUSTERED, XL_CHART_TYPE.LINE, XL_CHART_TYPE.BAR_STACKED), 1):
        want, data = content(f"Shipments {n}"), CategoryChartData()
        data.categories = want["categories"]
        for name, values in want["series"].items():
            data.add_series(name, values)
        chart = slides.slides.add_slide(slides.slide_layouts[6]).shapes.add_chart(
            kind, Inches(1), Inches(1), Inches(6), Inches(4), data).chart
        chart.has_title = True
        chart.chart_title.text_frame.text = want["title"]
        on_slides[f"slide:{n}/shape:1"] = want

    out, in_book = io.BytesIO(), {}
    book = xlsxwriter.Workbook(out)
    book.set_properties({"created": datetime(2026, 1, 1)})
    for kind in ("column", "line"):
        want, sheet, chart = content(f"Costs, {kind}"), book.add_worksheet(kind), book.add_chart({"type": kind})
        sheet.write_column("A2", want["categories"])
        for column, (name, values) in enumerate(want["series"].items(), 1):
            sheet.write(0, column, name)
            for row, value in enumerate(values, 1):
                if value is not None:
                    sheet.write(row, column, value)
            chart.add_series({"name": [kind, 0, column], "categories": [kind, 1, 0, 4, 0], "values": [kind, 1, column, 4, column]})
        chart.set_title({"name": want["title"]})
        sheet.insert_chart("G2", chart)
        in_book[f"sheet:{kind}!chart:1"] = want
    book.close()
    return [File("charts", "PPTX", "charts.pptx", _saved(slides.save), 3, on_slides),
            File("charts", "XLSX", "charts.xlsx", out.getvalue(), 2, in_book)]


# --- what the pipeline cannot do ---------------------------------------------------

HIDDEN = "Penalty clause 7731"


def _unsupported_files() -> list[File]:
    """`truth` is what to look for (a chart, or a text) and the words with which an import would report the gap."""
    page = {"text": [(60, 90, "Sales by region", 12, False), *((85 + 60 * n, 320, q, 10, False) for n, q in enumerate(QUARTERS))],
            "lines": [(70, 120 + 40 * n, 330, 120 + 40 * n) for n in range(5)],
            "bars": [(80 + 60 * n, 280, 30, height) for n, height in enumerate((60, 95, 130, 45))]}
    drawn = _pdf([page])
    picture = _pictures(drawn, 200)[0].crop((100, 180, 1000, 950))
    note = Image.new("RGB", (900, 200), "white")
    ImageDraw.Draw(note).text((40, 60), HIDDEN, fill="black", font_size=50)

    slides = pptx.Presentation()
    slides.slides.add_slide(slides.slide_layouts[6]).shapes.add_picture(io.BytesIO(_png(picture)), Inches(1), Inches(1))
    document = docx.Document()
    document.add_paragraph("See the picture.")
    document.add_picture(io.BytesIO(_png(note)), Inches(4))
    both = PdfWriter(clone_from=io.BytesIO(_scan([note])))
    both.pages[0].merge_page(PdfReader(io.BytesIO(_pdf([{"text": [(5, HEIGHT - 10, "Page 1", 8, False)]}]))).pages[0])
    return [File("unsupported", "chart in a picture", "chart.png", _png(picture), 1, ("chart", "chart")),
            File("unsupported", "chart drawn in a PDF", "chart.pdf", drawn, 1, ("chart", "drawing")),
            File("unsupported", "chart as a picture on a slide", "chart.pptx", _saved(slides.save), 1, ("chart", "pictures")),
            File("unsupported", "text in a picture in a DOCX file", "picture.docx", _saved(document.save), 1, (HIDDEN, "pictures")),
            File("unsupported", "text in a picture on a PDF page with digital text", "picture.pdf", _saved(both.write), 1,
                 (HIDDEN, "pictures"))]


def files() -> list[File]:
    return [*_text_files(random.Random(f"{SEED} text")), *_ocr_files(random.Random(f"{SEED} ocr")),
            *_table_files(random.Random(f"{SEED} tables")), *_chart_files(random.Random(f"{SEED} charts")), *_unsupported_files()]


# --- evidence ----------------------------------------------------------------------

def _statements() -> list[str]:
    rng = random.Random(f"{SEED} evidence")
    patterns = ["Route {i}: {n} units were moved, with a margin of -{p}% against the plan",
                "Tuyến {i}: {n} thùng đã giao, biên lợi nhuận -{p}% so với kế hoạch"]
    return [patterns[i % 2].format(i=i + 1, n=f"{rng.randint(2, 9)},{rng.randint(100, 999)}", p=f"{rng.randint(1, 9)}.{rng.randint(1, 9)}")
            for i in range(10)]


STATEMENTS = _statements()
# The last two paragraphs of the document are not in the approved request.
APPROVED = [f"paragraph:{n}" for n in range(1, 9)]


def evidence_document() -> bytes:
    document = docx.Document()
    for statement in STATEMENTS:
        document.add_paragraph(statement)
    return _saved(document.save)


def evidence() -> list[Evidence]:
    """Quotes with a known answer: each is taken from a statement, and most are then changed in one way."""
    out = []
    for source, count in (("context", 10), ("document", 8)):
        for i, s in enumerate(STATEMENTS[:count]):
            part = APPROVED[i] if source == "document" else ""
            number = s.split(": ")[1].split()[0]  # such as 4,312
            digit = str((int(number[0]) + 1) % 8 + 1)
            verb = "moved" if "moved" in s else "giao"
            variants = {
                ("genuine", "word for word"): s,
                ("genuine", "other spaces and line breaks"): s.replace(" ", "\n", 3).replace(" ", "  "),
                ("genuine", "other Unicode form"): unicodedata.normalize("NFD", s),
                ("genuine", "typographic minus sign"): s.replace("-", "\N{MINUS SIGN}"),
                ("false", "changed digit"): s.replace(number, digit + number[1:]),
                ("false", "number cut off"): s[s.index(number) + 2:],
                ("false", "minus sign dropped"): s[s.index("-") + 1:],
                ("false", "changed word"): s.replace(verb, "lost" if verb == "moved" else "mất"),
                ("false", "invented"): f"Route {i + 1} was closed for {i + 11} days in spring",
                ("false", "no quote"): ""}
            out += [Evidence(category, expected, source, quote, part) for (expected, category), quote in variants.items()]
            out += [Evidence("source that was not given", "false", source, s, part, named="Annex B"),
                    Evidence("model knowledge", "memory", source, "", part, named="model knowledge")]
    out += [Evidence("quote over two paragraphs", "genuine", "document", f"{a} {b}", part)
            for a, b, part in zip(STATEMENTS[:7], STATEMENTS[1:8], APPROVED)]
    out += [Evidence("part that was not approved", "false", "document", s, f"paragraph:{n}")
            for n, s in enumerate(STATEMENTS[8:], 9)]
    return out


# --- identity ----------------------------------------------------------------------

def _parts(data: bytes) -> bytes:
    """An Office file holds the time of writing in its container, and in the workbook copy inside a PPTX chart."""
    if not data.startswith(b"PK"):
        return data
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return b"".join(name.encode() + hashlib.sha256(archive.read(name)).digest()
                        for name in sorted(archive.namelist()) if "/embeddings/" not in name)


def digest(made: list[File]) -> str:
    """One hash for all inputs and expected values. Results with different hashes cannot be compared."""
    total = hashlib.sha256()
    for f in made:
        total.update(json.dumps([f.suite, f.case, f.pages, f.truth], ensure_ascii=False).encode())
        total.update(hashlib.sha256(_parts(f.data)).digest())
    total.update(json.dumps([STATEMENTS, APPROVED, [asdict(e) for e in evidence()]]).encode())
    return total.hexdigest()
