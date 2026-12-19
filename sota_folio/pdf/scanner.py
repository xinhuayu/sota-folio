"""Scan detection, image cleanup, and offline OCR."""
from sota_folio.cancellation import checkpoint, run_worker

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path
from statistics import median

import pymupdf as fitz
from PIL import Image, ImageChops, ImageFilter, ImageOps

from .text import normalize, pdf_lines


class OcrLanguageUnavailable(ValueError):
    """The requested local Windows recognizer is missing."""


def scan_background(page, image):
    return scan_sized_region(page, fitz.Rect(image["bbox"]))


def scan_sized_region(page, rect):
    return (rect & page.rect).get_area() >= page.rect.get_area() * 0.7


def readable_scan_line(text):
    return bool(text.strip()) and "\ufffd" not in text and not any(
        unicodedata.category(char) == "Co" for char in text
    )


def usable_scan_text(page, lines):
    # A folio, running title, or figure label is insufficient to replace a scan.
    counts = []
    for line in lines:
        text = line["text"]
        letters = sum(char.isalnum() for char in text)
        if (
            line["right"] - line["x"] >= page.rect.width * 0.3
            and readable_scan_line(text)
            and letters >= 12
            and letters >= len(text) * 0.5
        ):
            counts.append(letters)
    return len(counts) >= 3 and sum(counts) >= 60


def ocr_candidate(page):
    checkpoint()
    if not any(scan_background(page, image) for image in page.get_image_info()):
        return False
    # Old OCR can contain hundreds of noise characters on a blank scan. A raw
    # character count alone is not evidence of a usable text layer.
    return not usable_scan_text(page, list(pdf_lines(page)))


def layout_sensitive_scan(page):
    """Do not flatten dense scanned tables or sideways numeric layouts into prose."""
    checkpoint()
    if not any(scan_background(page, image) for image in page.get_image_info()):
        return False
    rows = list(pdf_lines(page))
    if not rows:
        return False
    short = [r for r in rows if len(normalize(r["text"])) <= 24]
    numeric = sum(bool(re.search(r"\d", r["text"])) and
                  sum(c.isalpha() for c in r["text"]) <= 2 for r in short)
    table_caption = any(re.match(r"^Table\s+[A-Z0-9]\b", r["text"], re.I) for r in rows)
    rotated = sum(abs(line.get("dir", (1, 0))[1]) > 0.8
        for block in page.get_text("dict", flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)["blocks"]
        if block["type"] == 0 for line in block["lines"])
    return (table_caption and numeric >= 12 and len(short) >= len(rows) * 0.45
            or rotated >= 2 and len(short) >= len(rows) * 0.35)


def scan_table_rotation(page):
    """Rotate only a table with dominant, long vertical rules into landscape."""
    scale = min(1, 900 / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY)
    image = Image.frombytes('L', (pix.width, pix.height), pix.samples)
    inset = max(1, round(min(image.size) * 0.02))
    image = image.crop((inset, inset, image.width-inset, image.height-inset))
    columns = [0] * image.width
    max_row = 0
    data = image.tobytes()
    for y in range(image.height):
        count = 0
        for x, value in enumerate(data[y*image.width:(y+1)*image.width]):
            if value < 200:
                columns[x] += 1
                count += 1
        max_row = max(max_row, count)
    vertical, horizontal = max(columns) / image.height, max_row / image.width
    return 90 if vertical > 0.55 and vertical > horizontal * 1.25 else 0


def clean_ocr_image(gray, stats=None, page=None):
    """Whiten only the OCR raster. Never replace the page used for illustrations."""
    try:
        from .cleaner.background import whiten
        cleaned = whiten(gray, "light")
        if cleaned is not None:
            # Preserve faint strokes when the paper estimate is uncertain.
            import numpy as np
            before, after = np.asarray(gray), np.asarray(cleaned)
            dark = before < 128
            if not np.any(dark & (after > 190)) and cleaned.size == gray.size:
                if stats is not None and page is not None:
                    pages = stats.setdefault("paper_whitened_pages", [])
                    if page not in pages:
                        pages.append(page)
                return cleaned
    except (ImportError, OSError, ValueError, RuntimeError, ArithmeticError):
        if stats is not None:
            stats["paper_cleanup_fallback"] = True
    return _level_ocr_image(gray)


def _level_ocr_image(gray):
    """Flatten slow paper shading for recognition only; preserve image geometry."""
    background = gray.filter(ImageFilter.GaussianBlur(max(8, min(gray.size) / 60)))
    leveled = ImageChops.subtract(gray, background, scale=1, offset=255)
    return ImageOps.autocontrast(leveled, cutoff=(0, 1))


def confident_blank_scan(page):
    """Omit only nearly featureless scanned sheets, never image/blank guesses by OCR."""
    scale = min(1, 900 / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False)
    gray = Image.frombytes('L', (pix.width, pix.height), pix.samples)
    if median(gray.resize((16, 16)).get_flattened_data()) < 190:
        return False
    background = gray.filter(ImageFilter.GaussianBlur(max(8, min(gray.size) / 60)))
    leveled = ImageChops.subtract(gray, background, scale=1, offset=255)
    # Ignore only the outer 1%; preserve stamps, tiny folios and faint marks.
    inset = max(1, round(min(gray.size) * 0.01))
    leveled = leveled.crop((inset, inset, gray.width-inset, gray.height-inset))
    histogram = leveled.histogram()
    return sum(histogram[:235]) < max(12, leveled.width * leveled.height * 0.00002)


def _paddle_pages(doc, pages, minimum, clean_background, stats):
    from .paddle_worker import PACK

    recognized = {}
    if not (PACK / "small_det.onnx").is_file():
        stats["paddle_unavailable"] = True
        return recognized
    for first in range(0, len(pages), 16):
        batch = pages[first:first+16]
        with tempfile.TemporaryDirectory(prefix="folio-ocr-") as folder:
            images, output = Path(folder)/"in", Path(folder)/"out"
            images.mkdir()
            output.mkdir()
            scales = {}
            for p in batch:
                checkpoint()
                page = doc[p-1]
                scale = min(2.7, 3200 / max(page.rect.width, page.rect.height))
                scales[p] = scale
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False)
                image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
                if clean_background:
                    image = clean_ocr_image(image, stats, p)
                image.save(images / f"{p}.png", compress_level=1)
            failed = False
            try:
                run_worker([sys.executable, "-B", "-X", "utf8", "-m",
                                "sota_folio.pdf.paddle_worker", str(images), str(output)],
                               cwd=Path(__file__).resolve().parents[2], timeout=90 + 45*len(batch),
                               capture_output=True, check=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.SubprocessError):
                failed = True
            for p in batch:
                checkpoint()
                try:
                    result = json.loads((output / f"{p}.json").read_text("utf8"))
                    counters = result["stats"]
                    lines = []
                    for row in result["rows"]:
                        coords = {k: row[k]/scales[p] for k in ("x", "y", "right", "bottom")}
                        if not (coords["right"] > coords["x"] and coords["bottom"] > coords["y"]):
                            continue
                        lines.append(dict(text=row["text"].strip(), **coords,
                                          size=coords["bottom"] - coords["y"], words=[]))
                    for key in ("uncertain", "retried", "changed"):
                        stats[key] = stats.get(key, 0) + counters[key]
                    if sum(c.isalnum() for line in lines for c in line["text"]) >= minimum:
                        recognized[p] = lines
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    continue
            if failed:
                stats["paddle_unavailable"] = True
                break
    return recognized


def preferred_engine(doc, engine="auto"):
    """Sample the original PDF, including scans with searchable text layers."""
    if engine in ("windows", "paddle"):
        return engine
    if engine != "auto":
        raise ValueError("ocr_engine must be auto, windows or paddle")
    digital = scans = 0
    count = min(15, len(doc))
    for i in range(count):
        page = doc[i * (len(doc) - 1) // max(1, count - 1)]
        if any(scan_background(page, image) for image in page.get_image_info()):
            scans += 1
        elif sum(c.isalnum() for c in page.get_text()) >= 40:
            digital += 1
    return "windows" if digital > scans else "paddle"


def local_ocr(doc, pages, language, *, minimum_characters=12, clean_background=True,
              engine="auto", stats=None):
    """Retain successful pages if a native worker fails partway through a book."""
    if not pages:
        return {}
    if stats is None:
        stats = {}
    recognized = {}
    preferred = preferred_engine(doc, engine)
    supported = language.lower().split("-")[0] in {"zh", "en", "ja"}
    stats["preferred_engine"] = preferred if supported else "windows"
    if preferred == "paddle" and supported:
        recognized = _paddle_pages(doc, pages, minimum_characters, clean_background, stats)
    stats["paddle_pages"] = sorted(recognized)
    pending = [p for p in pages if p not in recognized]
    stats["windows_attempted"] = pending
    if pending:
        try:
            windows = _windows_ocr(doc, pending, language, minimum_characters=minimum_characters,
                                   clean_background=clean_background, stats=stats)
        except (OSError, ValueError):
            if engine == "auto" and preferred == "windows" and supported:
                recognized = _paddle_pages(doc, pending, minimum_characters, clean_background, stats)
                stats["paddle_pages"] = sorted(recognized)
            if not recognized:
                raise
            stats["windows_unavailable"] = True
        else:
            stats["windows_pages"] = sorted(windows)
            recognized.update(windows)
    return recognized


def _windows_ocr(doc, pages, language, *, minimum_characters=12, clean_background=True, stats=None):
    if not pages:
        return {}
    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    system_powershell = (
        system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    )
    powershell = str(system_powershell) if system_powershell.is_file() else shutil.which("powershell.exe")
    if not powershell:
        raise ValueError(
            "Local OCR requires Windows PowerShell and an installed OCR language."
        )
    worker = Path(__file__).with_name("local_ocr.ps1")
    if not worker.is_file():
        raise ValueError(f"Local OCR worker missing: {worker}")
    recognized = {}
    cjk = r"[\u3400-\u9fff、，。；：！？《》（）「」『』【】]"
    for first in range(0, len(pages), 32):
        batch = pages[first : first + 32]
        with tempfile.TemporaryDirectory(prefix="pdf-epub-ocr-") as folder:
            images = Path(folder) / "images"
            output = Path(folder) / "text"
            images.mkdir()
            scales = {}
            for p in batch:
                checkpoint()
                page = doc[p - 1]
                scale = min(2.5, 3200 / max(page.rect.width, page.rect.height))
                scales[p] = scale
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False)
                if clean_background:
                    image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
                    clean_ocr_image(image, stats, p).save(images / f"{p}.png")
                else:
                    pix.save(images / f"{p}.png")
            try:
                run_worker(
                    [
                        powershell,
                        "-NoProfile",
                        "-NonInteractive",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(worker),
                        str(images),
                        str(output),
                        language,
                    ],
                    check=True,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=300,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except subprocess.CalledProcessError as error:
                diagnostic = (error.stderr or error.stdout or "").strip()
                if "Local Windows OCR language unavailable:" in diagnostic:
                    raise OcrLanguageUnavailable(
                        f"Windows OCR language {language} is unavailable. Install its Windows language pack or choose an installed language."
                    ) from error
                raise ValueError(
                    f"Local OCR failed for {language}. Check the installed Windows OCR language or set ocr to off. "
                    f"{diagnostic[:350]}"
                ) from error
            except subprocess.TimeoutExpired as error:
                raise ValueError(
                    f"Local OCR timed out on PDF pages {batch[0]}–{batch[-1]}."
                ) from error
            for p in batch:
                checkpoint()
                rows = json.loads(
                    (output / f"{p}.json").read_text(encoding="utf-8-sig")
                )
                lines = []
                for row in rows:
                    words = row.get("words", [])
                    line_text = row["text"]
                    if words and any(not readable_scan_line(word["text"]) for word in words):
                        line_text = " ".join(
                            word["text"] for word in words if readable_scan_line(word["text"])
                        )
                    text = re.sub(rf"(?<={cjk})\s+(?={cjk})", "", line_text).strip()
                    if not text:
                        continue
                    x, y, right, bottom = (
                        row[k] / scales[p] for k in ("x", "y", "right", "bottom")
                    )
                    lines.append(
                        dict(
                            text=text,
                            x=x,
                            y=y,
                            right=right,
                            bottom=bottom,
                            size=bottom - y,
                            words=[
                                dict(
                                    text=word["text"],
                                    **{key: word[key] / scales[p]
                                       for key in ("x", "y", "right", "bottom")},
                                )
                                for word in words
                            ],
                        )
                    )
                if sum(char.isalnum() for line in lines for char in line["text"]) >= minimum_characters:
                    recognized[p] = lines
    return recognized
