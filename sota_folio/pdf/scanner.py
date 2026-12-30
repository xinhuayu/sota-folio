"""Scan detection, image cleanup, and offline OCR."""
from sota_folio.cancellation import checkpoint, run_worker

import math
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

from .text import PRINT_LETTERS, normalize, pdf_lines


class OcrLanguageUnavailable(ValueError):
    """The requested local Windows recognizer is missing."""


class OcrFailed(ValueError):
    """Recognition broke on every page. This is different from finding no text."""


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
    if len(counts) >= 3 and sum(counts) >= 60:
        return True
    # Narrow magazine columns can all fall below the normal width cutoff.
    # Require independent bands of sustained prose, to avoid trusting tables or noise.
    if len(lines) >= 18:
        from .layout import several_columns
        prose = [r for r in lines if readable_scan_line(r["text"])
                 and sum(c.isalpha() for c in r["text"]) >= 12]
        return several_columns(prose, page.rect) is not None
    return False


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


def _record(stats, key, p):
    if stats is not None and p not in stats.setdefault(key, []):
        stats[key].append(p)


def line_position(row, scale):
    """One badly measured line should not discard the rest of its page."""
    if not isinstance(row, dict) or not isinstance(row.get("text"), str):
        return None
    try:
        coords = {k: row[k] / scale for k in ("x", "y", "right", "bottom")}
    except (KeyError, TypeError, OverflowError):
        return None
    if (all(map(math.isfinite, coords.values()))
            and coords["right"] > coords["x"] and coords["bottom"] > coords["y"]):
        return coords
    return None


def _ocr_raster(page, p, clean, stats, zoom):
    """Retry one bad raster once at lower resolution without paper filtering."""
    for factor in (zoom, 1.4):
        checkpoint()
        try:
            scale = min(factor, 3200 / max(page.rect.width, page.rect.height))
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False)
            image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
            if clean and factor == zoom:
                image = clean_ocr_image(image, stats, p)
            return image, scale
        except (RuntimeError, ValueError, ArithmeticError, fitz.mupdf.FzErrorBase):
            _record(stats, "raster_retries", p)
    _record(stats, "raster_failed", p)
    return None, None


def _paddle_pages(doc, pages, minimum, clean_background, stats):
    from .paddle_worker import PACK

    recognized = {}
    if not (PACK / "small_det.onnx").is_file():
        stats["paddle_unavailable"] = True
        return recognized
    consecutive_failures = 0
    for first in range(0, len(pages), 16):
        batch = pages[first:first+16]
        with tempfile.TemporaryDirectory(prefix="folio-ocr-") as folder:
            images, output = Path(folder)/"in", Path(folder)/"out"
            images.mkdir()
            output.mkdir()
            scales = {}
            for p in batch:
                checkpoint()
                image, scale = _ocr_raster(doc[p-1], p, clean_background, stats, 2.7)
                if image is None:
                    continue
                scales[p] = scale
                image.save(images / f"{p}.png", compress_level=1)
            if not scales:
                continue
            failed = False
            try:
                run_worker([sys.executable, "-B", "-X", "utf8", "-m",
                                "sota_folio.pdf.paddle_worker", str(images), str(output)],
                               cwd=Path(__file__).resolve().parents[2], timeout=90 + 45*len(batch),
                               capture_output=True, check=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.SubprocessError):
                failed = True
            for p in scales:
                checkpoint()
                try:
                    result = json.loads((output / f"{p}.json").read_text("utf8"))
                    counters = result["stats"]
                    if counters.get("vertical_type_skipped"):
                        _record(stats, "vertical_type_skipped", p)
                    lines = []
                    for row in result["rows"]:
                        coords = line_position(row, scales[p])
                        if coords is None:
                            _record(stats, "lines_skipped", p)
                            continue
                        lines.append(dict(text=row["text"].strip().translate(PRINT_LETTERS), **coords,
                                          size=coords["bottom"] - coords["y"], words=[]))
                        if row.get("print_spans"):
                            lines[-1].update(print_spans=row["print_spans"],print_source=row["print_source"])
                        if row.get("upright"):
                            lines[-1]["upright"] = row["upright"]
                        if row.get("alternatives"):
                            lines[-1]["alternatives"] = row["alternatives"]
                    for key in ("uncertain", "retried", "changed"):
                        stats[key] = stats.get(key, 0) + counters[key]
                    if sum(c.isalnum() for line in lines for c in line["text"]) >= minimum:
                        recognized[p] = lines
                except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
                    _record(stats, "paddle_failed", p)
                    continue
            # One damaged batch should not change engines for the rest of a book.
            consecutive_failures = consecutive_failures + 1 if failed else 0
            if consecutive_failures >= 2:
                stats["paddle_unavailable"] = True
                break
    return recognized


def preferred_engine(doc, engine="auto", *, pages=None):
    """Sample the original PDF, including scans with searchable text layers."""
    if engine in ("windows", "paddle"):
        return engine
    if engine != "auto":
        raise ValueError("ocr_engine must be auto, windows or paddle")
    digital = scans = 0
    numbers = range(1, len(doc)+1) if pages is None else pages
    count = min(15, len(numbers))
    for i in range(count):
        page = doc[numbers[i * (len(numbers) - 1) // max(1, count - 1)] - 1]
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
            if (engine == "auto" or stats.get("auto_fallback")) and preferred == "windows" and supported:
                recognized = _paddle_pages(doc, pending, minimum_characters, clean_background, stats)
                stats["paddle_pages"] = sorted(recognized)
            if not recognized:
                raise
            stats["windows_unavailable"] = True
        else:
            stats["windows_pages"] = sorted(windows)
            recognized.update(windows)
            retry = [p for p in pending if p in stats.get("windows_failed", ()) and p not in recognized]
            if retry and (engine == "auto" or stats.get("auto_fallback")) and preferred == "windows" and supported:
                recovered = _paddle_pages(doc, retry, minimum_characters, clean_background, stats)
                recognized.update(recovered)
                stats["paddle_pages"] = sorted(recovered)
    attempted = set(pages) - set(stats.get("raster_failed", ()))
    if not recognized and attempted and attempted <= set(stats.get("windows_failed", ())):
        raise OcrFailed("Text recognition stopped working and read none of the scanned pages. "
                        "Restart Windows and try again, or choose another Text recognition method under More options.")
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
                image, scale = _ocr_raster(doc[p-1], p, clean_background, stats, 2.5)
                if image is None:
                    continue
                scales[p] = scale
                image.save(images / f"{p}.png", compress_level=1)
            if not scales:
                continue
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
                # Completed sibling pages can still have valid output files.
                if stats is not None:
                    stats["windows_worker_error"] = True
            except subprocess.TimeoutExpired:
                if stats is not None:
                    stats["windows_worker_error"] = True
            for p in scales:
                checkpoint()
                try:
                    rows = json.loads(
                        (output / f"{p}.json").read_text(encoding="utf-8-sig")
                    )
                    lines = []
                    for row in rows:
                        coords = line_position(row, scales[p])
                        if coords is None:
                            _record(stats, "lines_skipped", p)
                            continue
                        raw_words = row.get("words", [])
                        words = []
                        if not isinstance(raw_words, list):
                            _record(stats, "word_positions_skipped", p)
                            raw_words = []
                        for word in raw_words:
                            pos = line_position(word, scales[p])
                            if pos is None:
                                _record(stats, "word_positions_skipped", p)
                            elif readable_scan_line(word["text"]):
                                words.append(dict(text=word["text"], **pos))
                        # Missing word geometry does not invalidate the full line transcript.
                        line_text = row["text"]
                        if not readable_scan_line(line_text) and raw_words:
                            line_text = " ".join(w["text"] for w in raw_words if isinstance(w, dict)
                                                 and isinstance(w.get("text"), str) and readable_scan_line(w["text"]))
                        text = re.sub(rf"(?<={cjk})\s+(?={cjk})", "", line_text).strip().translate(PRINT_LETTERS)
                        if text:
                            lines.append(dict(text=text, **coords, words=words,
                                              size=coords["bottom"] - coords["y"]))
                    if sum(char.isalnum() for line in lines for char in line["text"]) >= minimum_characters:
                        recognized[p] = lines
                except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
                    _record(stats, "windows_failed", p)
    return recognized
