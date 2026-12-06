"""Scan detection, image cleanup, and local Windows OCR."""

import json
import os
import re
import shutil
import subprocess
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
    if not any(scan_background(page, image) for image in page.get_image_info()):
        return False
    # Old OCR can contain hundreds of noise characters on a blank scan. A raw
    # character count alone is not evidence of a usable text layer.
    return not usable_scan_text(page, list(pdf_lines(page)))


def layout_sensitive_scan(page):
    """Do not flatten dense scanned tables or sideways numeric layouts into prose."""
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


def clean_ocr_image(gray):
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


def local_ocr(doc, pages, language, *, minimum_characters=12, clean_background=True):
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
                page = doc[p - 1]
                scale = min(2.5, 3200 / max(page.rect.width, page.rect.height))
                scales[p] = scale
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False)
                if clean_background:
                    image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
                    clean_ocr_image(image).save(images / f"{p}.png")
                else:
                    pix.save(images / f"{p}.png")
            try:
                subprocess.run(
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
