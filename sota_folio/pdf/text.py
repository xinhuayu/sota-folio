"""Text extraction and paragraph joining for PDF pages."""

import re
from statistics import median

import pymupdf as fitz


def join_text(left, right, english=False):
    if english and left and right:
        if left.endswith(("¬", "\u00ad")) and right[0].isalpha():
            return left[:-1] + right
        # A lowercase continuation after a line-ending alphabetic fragment is
        # a discretionary typesetting hyphen. Preserve dashes before capitals/numbers.
        if re.search(r"[A-Za-z]{2,}[-\u00ad]$", left) and re.match(r"[a-z]", right):
            return left[:-1] + right
        return left + ("" if left.endswith("-") else " ") + right
    if (
        left
        and right
        and re.search(r"[A-Za-z0-9,;:]$", left)
        and re.match(r"[A-Za-z0-9]", right)
    ):
        return left + " " + right
    return left + right


def normalize(text):
    return re.sub(r"\s+", "", text)


def pdf_lines(page):
    blocks = page.get_text(
        "dict", flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
    )["blocks"]
    for block in blocks:
        if block["type"] != 0:
            continue
        for line in block["lines"]:
            spans = line["spans"]
            x, y, right, bottom = line["bbox"]
            text = "".join(s["text"] for s in spans).strip().replace("\uf02d", "–")
            size = max((s["size"] for s in spans), default=12)
            yield dict(text=text, x=x, y=y, right=right, bottom=bottom, size=size,
                       order_y=median(span.get("origin", (x, y))[1] for span in spans))
