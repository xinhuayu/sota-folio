"""Text extraction and paragraph joining for PDF pages."""

import re
from statistics import median

import pymupdf as fitz


# Preserve confirmed compound spellings even when the book only prints them
# across a line break. Recognize whole words so selfish and twentyfold still join.
HYPHENATED_COMPOUNDS = frozenset((
    "half-hearted half-life self-aware self-conscious self-contained self-control "
    "self-employed self-esteem self-evident self-interest self-reliant").split())
TENS = frozenset("twenty thirty forty fifty sixty seventy eighty ninety".split())
UNITS = frozenset("one two three four five six seven eight nine".split())
WORD = re.compile(r"[A-Za-z]+(?:-[A-Za-z]+)*")


def book_vocabulary(texts):
    """Lowercase words and hyphenated compounds that appear within lines."""
    words = set()
    for text in texts:
        words.update(word.lower() for word in WORD.findall(text))
    return words


def join_text(left, right, english=False, vocabulary=None):
    if english and left and right:
        if left.endswith(("¬", "\u00ad")) and right[0].isalpha():
            return left[:-1] + right
        # A lowercase continuation after a line-ending alphabetic fragment is
        # usually a typesetting hyphen. Preserve it when the book or a known
        # spelling confirms the whole compound.
        head = re.search(r"([A-Za-z]{2,})-$", left)
        tail = re.match(r"[a-z]+", right)
        if head and tail:
            head, tail = head.group(1).lower(), tail.group()
            if vocabulary:
                if head + tail in vocabulary:
                    return left[:-1] + right
                if f"{head}-{tail}" in vocabulary:
                    return left + right
            if f"{head}-{tail}" in HYPHENATED_COMPOUNDS or (head in TENS and tail in UNITS):
                return left + right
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
