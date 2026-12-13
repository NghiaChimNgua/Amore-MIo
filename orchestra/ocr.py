"""Local OCR with Apple Vision. Runs on this Mac only; nothing here opens a connection.

Used by extraction.py inside its child process. Recognised text is untrusted document data.
"""

from __future__ import annotations

import math
import platform
from pathlib import Path

import objc
import Quartz
import Vision
from Foundation import NSURL

LANGUAGES = ("vi-VT", "en-US")  # vi-VT is Apple's code for Vietnamese
DPI = 300  # for PDF pages; Vision takes as long at 200
METHOD = "apple-vision"


class OCRError(Exception):
    pass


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


def read_page(pdf, number: int, max_bytes: int, scan_px: int) -> list[tuple]:
    """OCR one PDF page as displayed: cropped, rotated, at 300 dpi or less if it would exceed max_bytes.

    scan_px is the longest side of the scanned picture, or 0. Enlarging a coarse scan adds no detail,
    so text height is reported in the scan's own pixels.
    """
    page = Quartz.CGPDFDocumentGetPage(pdf, number)
    if page is None:
        raise OCRError("page not readable")
    with objc.autorelease_pool():
        box = Quartz.CGPDFPageGetBoxRect(page, Quartz.kCGPDFCropBox).size
        size = (box.width, box.height)
        if Quartz.CGPDFPageGetRotationAngle(page) % 180:
            size = size[::-1]
        scale = min(DPI / 72, math.sqrt(max_bytes / 4 / (size[0] * size[1])))
        width, height = (max(1, int(side * scale)) for side in size)
        context = _canvas(width, height)
        Quartz.CGContextScaleCTM(context, width / size[0], height / size[1])
        Quartz.CGContextConcatCTM(context, Quartz.CGPDFPageGetDrawingTransform(
            page, Quartz.kCGPDFCropBox, Quartz.CGRectMake(0, 0, *size), 0, True))
        Quartz.CGContextDrawPDFPage(context, page)
        enlarged = max(1.0, max(width, height) / scan_px) if scan_px else 1.0
        return _recognise(Quartz.CGBitmapContextCreateImage(context), 1, height / enlarged)


def read_image(path: Path, width: int, height: int, orientation: int) -> list[tuple]:
    """OCR an image file whose size and EXIF orientation the caller has already checked."""
    source = Quartz.CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(str(path)), None)
    image = Quartz.CGImageSourceCreateImageAtIndex(source, 0, None) if source else None
    if image is None:
        raise OCRError("image not readable")
    context = _canvas(width, height)
    Quartz.CGContextDrawImage(context, Quartz.CGRectMake(0, 0, width, height), image)
    return _recognise(Quartz.CGBitmapContextCreateImage(context), orientation, width if orientation > 4 else height)


def _recognise(image, orientation: int, height: float) -> list[tuple]:
    """Return (text or None, confidence, [x, y, width, height], text height in pixels) per region."""
    if min(Quartz.CGImageGetWidth(image), Quartz.CGImageGetHeight(image)) < 3:
        return []  # Vision refuses images this small
    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setRecognitionLanguages_(languages())
    request.setUsesLanguageCorrection_(False)  # correction swaps in likelier words; report what is on the page
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_orientation_options_(image, orientation, None)
    ok, _ = handler.performRequests_error_([request], None)
    if not ok:
        raise OCRError("recognition failed")
    regions = []
    for observation in request.results() or ():
        best = next(iter(observation.topCandidates_(1)), None)
        rect = observation.boundingBox()
        x, y = (min(1.0, max(0.0, v)) for v in (rect.origin.x, rect.origin.y))
        box = [x, y, min(1.0 - x, rect.size.width), min(1.0 - y, rect.size.height)]
        regions.append((str(best.string()) if best else None, float(best.confidence()) if best else 0.0,
                        [round(v, 5) for v in box], rect.size.height * height))
    return regions
