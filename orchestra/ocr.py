"""Local OCR with Apple Vision. Runs on this Mac only; nothing here opens a connection.

Used by extraction.py inside its child process. Recognised text is untrusted document data.
"""

from __future__ import annotations

import math
import platform
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import partial
from itertools import pairwise, product
from pathlib import Path
from typing import Callable

import objc
import Quartz
import Vision
from Foundation import NSURL

from orchestra import tables

LANGUAGES = ("vi-VT", "en-US")  # vi-VT is Apple's code for Vietnamese
DPI = 300  # for PDF pages; Vision takes as long at 200
METHOD = "apple-vision"
LINE_SHARE, LINE_PX = 0.03, 30  # a ruled line is a dark run at least this long, as a share of the side and in pixels
LINE_THICKNESS = 6              # in pixels; thicker dark areas are filled cells or pictures
TABLE_LINES = 3                 # with the same length and position, before they count as a table without a grid
GRID_S = 2                      # to find the grids of one picture; graph paper would take much longer
# Turns the stored picture upright for each EXIF orientation, given its width w and height h.
_UPRIGHT = {2: lambda w, h: (-1, 0, 0, 1, w, 0), 3: lambda w, h: (-1, 0, 0, -1, w, h), 4: lambda w, h: (1, 0, 0, -1, 0, h),
            5: lambda w, h: (0, -1, -1, 0, h, w), 6: lambda w, h: (0, -1, 1, 0, 0, w), 7: lambda w, h: (0, 1, 1, 0, 0, 0),
            8: lambda w, h: (0, 1, -1, 0, h, 0)}


class OCRError(Exception):
    pass


@dataclass
class Scan:
    """One page or image as read. Words and cells are in pixels from the top-left corner of the upright picture."""
    regions: list[tuple]         # text or None, confidence, [x, y, width, height] as fractions, text height in pixels
    words: Callable[[], list[tuple]] = list  # region index, text, left, top, right, bottom
    grids: list[list[tuple]] = ()  # the cells of each ruled table: left, top, right, bottom
    size: tuple[int, int] = (1, 1)
    has_ink: Callable[..., bool] = lambda box, tall=False: False  # see _has_ink
    in_time: bool = True         # False when the time for table work ended before all grids were found


def languages() -> list[str]:
    """The wanted languages this Mac's Vision supports."""
    supported, _ = Vision.VNRecognizeTextRequest.alloc().init().supportedRecognitionLanguagesAndReturnError_(None)
    return [lang for lang in LANGUAGES if lang in (supported or ())]


def engine() -> dict:
    return {"engine": "Apple Vision", "request": "VNRecognizeTextRequest",
            "revision": Vision.VNRecognizeTextRequest.alloc().init().revision(),
            "os": f"macOS {platform.mac_ver()[0]}", "languages": languages(), "language_correction": False,
            "bounding_box": "x, y, width, height as fractions of the upright page or image, from its lower-left corner"}


def _canvas(width: int, height: int):
    """A white bitmap, so transparent areas do not turn black."""
    context = Quartz.CGBitmapContextCreate(None, width, height, 8, 0, Quartz.CGColorSpaceCreateDeviceRGB(),
                                           Quartz.kCGImageAlphaNoneSkipLast)
    if context is None:
        raise OCRError("no bitmap")
    Quartz.CGContextSetRGBFillColor(context, 1, 1, 1, 1)
    Quartz.CGContextFillRect(context, Quartz.CGRectMake(0, 0, width, height))
    return context


def open_pdf(path: Path):
    pdf = Quartz.CGPDFDocumentCreateWithURL(NSURL.fileURLWithPath_(str(path)))
    if pdf is None:
        raise OCRError("PDF not readable")
    return pdf


def draw_page(pdf, number: int, max_bytes: int):
    """One PDF page as displayed: cropped, rotated, at 300 dpi or less if it would exceed max_bytes."""
    page = Quartz.CGPDFDocumentGetPage(pdf, number)
    if page is None:
        raise OCRError("page not readable")
    box = Quartz.CGPDFPageGetBoxRect(page, Quartz.kCGPDFCropBox).size
    size = (box.width, box.height)
    if Quartz.CGPDFPageGetRotationAngle(page) % 180:
        size = size[::-1]
    scale = min(DPI / 72, math.sqrt(max_bytes / 4 / (size[0] * size[1])))
    width, height = (max(1, int(side * scale)) for side in size)
    context = _canvas(width, height)
    Quartz.CGContextSaveGState(context)
    Quartz.CGContextScaleCTM(context, width / size[0], height / size[1])
    Quartz.CGContextConcatCTM(context, Quartz.CGPDFPageGetDrawingTransform(
        page, Quartz.kCGPDFCropBox, Quartz.CGRectMake(0, 0, *size), 0, True))
    Quartz.CGContextDrawPDFPage(context, page)
    Quartz.CGContextRestoreGState(context)
    return context


def read_page(pdf, number: int, max_bytes: int, scan_px: int, budget: tables.Budget) -> Scan:
    """OCR one PDF page.

    scan_px is the longest side of the scanned picture, or 0. Enlarging a coarse scan adds no detail,
    so text height is reported in the scan's own pixels.
    """
    with objc.autorelease_pool():
        context = draw_page(pdf, number, max_bytes)
        width, height = Quartz.CGBitmapContextGetWidth(context), Quartz.CGBitmapContextGetHeight(context)
        enlarged = max(1.0, max(width, height) / scan_px) if scan_px else 1.0
        return _recognise(context, height / enlarged, budget)


def draw_image(path: Path, width: int, height: int, orientation: int):
    """An image file, turned upright. The caller has already checked its size and EXIF orientation."""
    source = Quartz.CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(str(path)), None)
    image = Quartz.CGImageSourceCreateImageAtIndex(source, 0, None) if source else None
    if image is None:
        raise OCRError("image not readable")
    upright = (height, width) if orientation > 4 else (width, height)
    context = _canvas(*upright)
    Quartz.CGContextSaveGState(context)
    if orientation > 1:
        Quartz.CGContextConcatCTM(context, Quartz.CGAffineTransformMake(*_UPRIGHT[orientation](width, height)))
    Quartz.CGContextDrawImage(context, Quartz.CGRectMake(0, 0, width, height), image)
    Quartz.CGContextRestoreGState(context)
    return context


def read_image(path: Path, width: int, height: int, orientation: int, budget: tables.Budget) -> Scan:
    context = draw_image(path, width, height, orientation)
    return _recognise(context, Quartz.CGBitmapContextGetHeight(context), budget)


def to_pil(context):
    from PIL import Image
    image = Quartz.CGBitmapContextCreateImage(context)
    size = Quartz.CGImageGetWidth(image), Quartz.CGImageGetHeight(image)
    return Image.frombuffer("RGB", size, Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(image)),
                            "raw", "RGBX", Quartz.CGImageGetBytesPerRow(image), 1)


def _dark_runs(grey) -> list[tuple[int, int, int]]:
    """Thin horizontal lines as (row, start, end). A slightly tilted line gives several runs in neighbouring rows."""
    width, height = grey.size
    data = grey.tobytes()
    long_run = re.compile(rb"[\x00-\xa0]{%d,}" % max(LINE_PX, int(width * LINE_SHARE)))
    runs = []
    for y in range(height):
        for m in long_run.finditer(data, y * width, (y + 1) * width):
            # Measured at five places, and again beside each one, because a crossing line can hit one of the two.
            # A dark area can be thin at one place, but not at most of them.
            places = [m.start() + int(len(m[0]) * share) for share in (0.1, 0.3, 0.5, 0.7, 0.9)]
            beside = [at + (LINE_THICKNESS + 1) * (1 if at < m.start() + len(m[0]) / 2 else -1) for at in places]
            if sum(_thin(data, width, a, y) or _thin(data, width, b, y) for a, b in zip(places, beside)) > 2:
                runs.append((y, m.start() - y * width, m.end() - y * width))
    return runs


def _thin(data: bytes, width: int, at: int, y: int) -> bool:
    above = min(y, LINE_THICKNESS)
    column = data[at - above * width:at + (LINE_THICKNESS + 1) * width:width]
    up = next((i for i, v in enumerate(reversed(column[:above])) if v > 160), above)
    down = next((i for i, v in enumerate(column[above + 1:]) if v > 160), len(column) - above - 1)
    return up + down < LINE_THICKNESS


def _rules(across: list[tuple[int, int, int]], near: float) -> set[tuple[int, int, int]]:
    """Horizontal lines that start and end at the same places, as in a table without vertical lines."""
    groups = defaultdict(list)
    for line in across:
        for a, b in product((0, near / 2), repeat=2):  # shifted as well, so that a group is not cut at a border
            groups[a, b, (line[1] + a) // near, (line[2] + b) // near].append(line)
    return {line for group in groups.values() for line in group
            if 1 + sum(lower[0] - upper[0] > LINE_THICKNESS for upper, lower in pairwise(group)) >= TABLE_LINES}


def _take_grids(context, budget: tables.Budget) -> tuple[list[list[tuple]], object, bool]:
    """Find the ruled tables and erase their lines. Return the cells of each grid, the picture in grey, and whether
    the time was enough.

    In our tests Vision missed 5% of the cells of a ruled table, and 0.3% after its lines were erased.
    A picture without such a table is left as it is.
    """
    from PIL import Image, ImageDraw
    grey = to_pil(context).convert("L")
    width, height = grey.size
    step = 2 if min(width, height) > 1500 else 1  # half the size is enough for large pictures, and four times as fast
    near = tables.SNAP * width
    lines, grids, in_time = {}, [], True
    try:  # reading the text matters more than the grid
        with budget.spend(GRID_S):
            small = grey.reduce(step)
            across, down = _dark_runs(small), _dark_runs(small.transpose(Image.Transpose.TRANSPOSE))
            rules = _rules(across, near / step)
            lines = {(a * step, y * step, b * step, (y + 1) * step): (y, a, b) in rules for y, a, b in across}
            lines |= {(x * step, a * step, (x + 1) * step, b * step): False for x, a, b in down}
            grids = tables.grids(list(lines), width)
    except tables.OutOfTime:
        in_time = False
    except Exception:
        pass
    areas = [(min(c[0] for c in cells) - near, min(c[1] for c in cells) - near,
              max(c[2] for c in cells) + near, max(c[3] for c in cells) + near) for cells in grids]
    Quartz.CGContextSetRGBFillColor(context, 1, 1, 1, 1)
    draw = ImageDraw.Draw(grey)
    for (x0, y0, x1, y1), rule in lines.items():
        if rule or any(left <= x0 and top <= y0 and x1 <= right and y1 <= bottom for left, top, right, bottom in areas):
            Quartz.CGContextFillRect(context, Quartz.CGRectMake(x0, height - y1, x1 - x0, y1 - y0))
            draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=255)
    return grids, grey, in_time


def _has_ink(grey, box: tuple, tall: bool = False) -> bool:
    """Whether something is printed there, read or not. `tall` leaves out dots and dashes."""
    inner = [max(0, round(v)) for v in (box[0] + 4, box[1] + 4, min(box[2], grey.width) - 4, min(box[3], grey.height) - 4)]
    if inner[2] <= inner[0] or inner[3] <= inner[1]:  # 4 pixels off the edge, where remains of a line can be
        return False
    ink = grey.crop(inner).point([255] * 128 + [0] * 128)
    dark, area = ink.histogram()[255], (inner[2] - inner[0]) * (inner[3] - inner[1])
    if not 20 <= dark <= area / 2:  # more than specks, less than a filled cell
        return False
    _, top, _, bottom = ink.getbbox()
    return not tall or bottom - top >= (inner[3] - inner[1]) / 2


def _recognise(context, height: float, budget: tables.Budget) -> Scan:
    """`height` is the height in pixels of the original, for the text height of each region.

    Once the budget is used up, only the regions are returned, which saves up to a fifth of the time.
    """
    size = Quartz.CGBitmapContextGetWidth(context), Quartz.CGBitmapContextGetHeight(context)
    if min(size) < 3:
        return Scan([])  # Vision refuses images this small
    find_tables = budget.left() > 0
    grids, grey, in_time = _take_grids(context, budget) if find_tables else ([], None, False)
    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setRecognitionLanguages_(languages())
    request.setUsesLanguageCorrection_(False)  # correction swaps in likelier words; report what is on the page
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(
        Quartz.CGBitmapContextCreateImage(context), None)
    ok, _ = handler.performRequests_error_([request], None)
    if not ok:
        raise OCRError("recognition failed")
    regions, texts = [], []
    for observation in request.results() or ():
        best = next(iter(observation.topCandidates_(1)), None)
        rect = observation.boundingBox()
        x, y = (min(1.0, max(0.0, v)) for v in (rect.origin.x, rect.origin.y))
        box = [x, y, min(1.0 - x, rect.size.width), min(1.0 - y, rect.size.height)]
        regions.append((str(best.string()) if best else None, float(best.confidence()) if best else 0.0,
                        [round(v, 5) for v in box], rect.size.height * height))
        texts.append((best, box))
    if not find_tables:
        return Scan(regions, in_time=False)

    def words() -> list[tuple]:
        return [(n, word, x0 * size[0], (1 - box[1] - box[3]) * size[1], x1 * size[0], (1 - box[1]) * size[1])
                for n, (best, box) in enumerate(texts) for word, x0, x1 in _words(best, box)]
    return Scan(regions, words, grids, size, partial(_has_ink, grey), in_time)


def _words(best, box: list[float]) -> list[tuple[str, float, float]]:
    """Each word of a region with its left and right edge. Vision can read two table cells as one region."""
    if best is None:
        return [(tables.UNREADABLE, box[0], box[0] + box[2])]
    text, out = str(best.string()), []
    for m in re.finditer(r"\S+", text):
        start, length = (len(part.encode("utf-16-le")) // 2 for part in (text[:m.start()], m[0]))
        found, _ = best.boundingBoxForRange_error_((start, length), None)
        rect = found.boundingBox() if found else None
        out.append((m[0], rect.origin.x, rect.origin.x + rect.size.width) if rect else (m[0], box[0], box[0] + box[2]))
    return out
