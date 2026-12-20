"""Discover repeated PDF text and remove explicitly selected standalone overlays."""

from collections import defaultdict
import math
from pathlib import Path
import re

import pymupdf as fitz

from sota_folio.convert.epub.watermarks import normalized_marker

TEXT_FLAGS = fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES
DOMAIN = re.compile(r"(?:https?://)?(?:www\.)?[\w-]+\.(?:com|org|net|io|co|cn)(?:/)?", re.I)


def page_lines(page):
    """Return text and per-character positions, excluding image payloads."""
    result = []
    for block in page.get_text("rawdict", flags=TEXT_FLAGS)["blocks"]:
        for line in block.get("lines", []):
            chars = [char for span in line["spans"] for char in span["chars"]]
            result.append((chars, "".join(char["c"] for char in chars), line["bbox"]))
    return result


def find_pdf_watermarks(source):
    from sota_folio.marks import notice
    pages_by_text = defaultdict(set)
    positions = defaultdict(lambda: defaultdict(set))
    labels = {}
    with fitz.open(source) as document:
        if document.needs_pass:
            raise ValueError("This PDF requires a password.")
        total = len(document)
        for number, page in enumerate(document):
            for chars, text, box in page_lines(page):
                label = " ".join(text.split())
                key = normalized_marker(label)
                if not 3 <= len(label) <= 100 or not any(c.isalpha() for c in label):
                    continue
                labels.setdefault(key, label)
                pages_by_text[key].add(number + 1)
                position = (
                    round(box[0] / max(page.rect.width, 1) * 20),
                    round(box[1] / max(page.rect.height, 1) * 20),
                )
                positions[key][position].add(number + 1)
    candidates = []
    for key, pages in pages_by_text.items():
        domain = bool(DOMAIN.fullmatch(labels[key].replace(" ", "")))
        stable = max(len(p) for p in positions[key].values())
        if domain or notice(labels[key], margin=True) or (len(pages) >= max(3, math.ceil(total * .6)) and stable >= len(pages) * .6):
            candidates.append(dict(text=labels[key], pages=sorted(pages),
                                   page_count=total, domain=domain))
    return sorted(candidates, key=lambda item: (-item["domain"], -len(item["pages"]), item["text"]))


def clean_pdf_watermarks(source, destination, marker):
    from sota_folio.files import staged_book

    src, dest = Path(source).resolve(), Path(destination).resolve()
    if src.suffix.lower() != ".pdf" or dest.suffix.lower() != ".pdf":
        raise ValueError("Choose a PDF source and a PDF destination.")
    if src == dest or (dest.exists() and src.samefile(dest)):
        raise ValueError("Choose a separate output file.")
    key = normalized_marker(marker)
    if not key:
        raise ValueError("Enter the watermark text to remove.")
    warnings = []
    removed = 0
    changed_pages = []
    skipped_pages = []
    with staged_book(dest, False, warnings) as output, fitz.open(src) as document:
        if document.needs_pass:
            raise ValueError("This PDF requires a password.")
        for number, page in enumerate(document):
            lines = page_lines(page)
            matches = [i for i, (_, text, _) in enumerate(lines) if normalized_marker(text) == key]
            if not matches:
                continue
            # Applying redactions also applies annotations already in the PDF.
            if any(a.type[0] == fitz.PDF_ANNOT_REDACT for a in page.annots() or ()):
                skipped_pages.append(number + 1)
                continue
            target_chars = [c for i in matches for c in lines[i][0]]
            other_chars = [c for i, (chars, _, _) in enumerate(lines) if i not in matches for c in chars]
            rectangles = []
            for char in target_chars:
                if not char["c"].strip():
                    continue
                rect = fitz.Rect(char["bbox"])
                dx, dy = rect.width * .3, rect.height * .3
                rect = fitz.Rect(rect.x0 + dx, rect.y0 + dy, rect.x1 - dx, rect.y1 - dy)
                if rect.is_empty:
                    break
                if any(c["c"].strip() and rect.intersects(fitz.Rect(c["bbox"])) for c in other_chars):
                    break
                rectangles.append(rect)
            else:
                expected = "".join(c["c"] for c in other_chars if c["c"].strip())
                for rect in rectangles:
                    page.add_redact_annot(rect, fill=False, cross_out=False)
                page.apply_redactions(images=0, graphics=0, text=0)
                actual = "".join(c["c"] for chars, _, _ in page_lines(page)
                                 for c in chars if c["c"].strip())
                if actual != expected:
                    raise ValueError(
                        f"Text preservation check failed on page {number + 1}. "
                        "Choose another watermark or review this PDF manually."
                    )
                removed += len(matches)
                changed_pages.append(number + 1)
                continue
            skipped_pages.append(number + 1)
        document.save(output, garbage=4, deflate=True)
    if not removed:
        warnings.append("No removable standalone text overlay matched. Image watermarks require separate handling.")
    if skipped_pages:
        warnings.append("Kept pages with overlapping book text or existing redactions: "
                        + ", ".join(map(str, skipped_pages)))
    return dict(source=str(src), output=str(dest), output_bytes=dest.stat().st_size,
                pdf_watermarks=removed, watermark_pages=changed_pages, warnings=warnings)
