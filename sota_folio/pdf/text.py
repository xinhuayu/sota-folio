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

# PDF symbol fonts often move their byte codes into U+F000–U+F0FF.
# These Wingdings list markers have portable equivalents. Apply the mapping
# only to Wingdings; the same private codes mean different things in other fonts.
WINGDINGS_MARKERS = {
    "\uf07a": "●",
    "\uf099": "•",  # Decorative bud used as a list bullet.
    "\uf0a7": "▪",  # Small solid square.
    "\uf0d8": "▸",  # Right-facing arrowhead.
}
LIST_MARKERS = frozenset(WINGDINGS_MARKERS.values())
WINGDINGS_TRANSLATION = str.maketrans(WINGDINGS_MARKERS)
FONT_SUBSET_PREFIX = re.compile(r"^[A-Z]{6}\+")
SCALA_SPACE = re.compile(r"scala(?:sans)?lf-(?:regular|bold|italic|bolditalic)\Z")


SIMSUN_CODES = str.maketrans({"\ue82d":"㭎", "\ue837":"䌷", "\ue844":"䜣", "\ue796":"⋮"})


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


def pdf_author(value):
    """Clean a repeated copy of a final name in extracted PDF metadata."""
    name = re.sub(r"^(?:https?://)?(?:[\w-]+\.)+(?:cc|com|org|net|cn)(?:/\S*)?(?:\s+|$)", "", value.strip(), flags=re.I)
    name = re.sub(r"^\[(?:美|英|日|德|法|俄|加|澳)(?:国)?\]\s*(?=[\u3400-\u9fff])", "", name)
    name = name.replace("﹒", "·")
    duplicate = re.fullmatch(r"(.+\s)([A-Z][a-z]{2,})\2", name)
    return duplicate.group(1) + duplicate.group(2) if duplicate else name


def _span_text(spans):
    parts = []
    replacements = spacing = comparisons = 0
    for span in spans:
        text = span["text"]
        font = FONT_SUBSET_PREFIX.sub("", span.get("font", "")).casefold()
        if font in {"simsun", "nsimsun", "宋体"}:
            if any(chr(c) in text for c in SIMSUN_CODES):
                spacing += sum(text.count(chr(c)) for c in SIMSUN_CODES)
                text = text.translate(SIMSUN_CODES)
        if font in {"symbol", "symbolmt"} and text.strip() == "\uf0b7":
            text = "•"
            replacements += 1
        if font == "wingdings-nk" and text.strip() == "n":
            text = "▪"
            replacements += 1
        if font in {"wingdings", "wingdings-regular"}:
            if text.strip() == "z":  # Wingdings 0x7A, solid circle
                text = text.replace("z", "•")
                replacements += 1
            replacements += sum(char in WINGDINGS_MARKERS for char in text)
            text = text.translate(WINGDINGS_TRANSLATION)
        if "⁜" in text and SCALA_SPACE.fullmatch(font):
            spacing += text.count("⁜")
            text = text.replace("⁜", " ")
        if text.strip() == "v" and font == "scala-boldexpert":
            text = text.replace("v", "≥")
            comparisons += 1
        parts.append(text)
    text = "".join(parts).strip().replace("\uf02d", "–")
    # Some PDFs emit a standalone NUL row at each line break. Keep
    # embedded NULs for XML repair because they can represent lost glyphs.
    if "\x00" in text and not text.replace("\x00", "").strip():
        text = ""
    # Legacy PDF font 00 uses a private separator in decimal numbers and initials.
    # Preserve unknown symbols for review rather than dropping meaningful text.
    if "\ue010" in text and all(
            FONT_SUBSET_PREFIX.sub("", s.get("font", "")) == "00"
            for s in spans if "\ue010" in s["text"]):
        text, count = re.subn(r'(?<=[“「])3\s*\ue010\s*15(?=[”」])', "3·15", text)
        spacing += count
        text, count = re.subn(r"(?<=\d)\s*\ue010\s*(?=\d)|(?<=[A-Z])\s*\ue010\s*(?=[A-Z])", ".", text)
        spacing += count
    if "\ue011" in text and any(s["text"] == "\ue011" and
            FONT_SUBSET_PREFIX.sub("", s.get("font", "")).casefold() == "segoeuisymbol" for s in spans):
        text, count = re.subn(r"(?<=\d)\ue011(?=[е-яЕ-Я])", "-", text)
        spacing += count
    if replacements and text[:1] in LIST_MARKERS and len(text) > 1:
        text = f"{text[0]} {text[1:].lstrip()}"
    return text, replacements, spacing + comparisons


def pdf_lines(page, clip=None):
    blocks = page.get_text(
        "dict", clip=clip, flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
    )["blocks"]
    for block in blocks:
        if block["type"] != 0:
            continue
        for line in block["lines"]:
            spans = line["spans"]
            x, y, right, bottom = line["bbox"]
            text, replacements, font_repairs = _span_text(spans)
            size = max((s["size"] for s in spans), default=12)
            row = dict(text=text, x=x, y=y, right=right, bottom=bottom, size=size,
                       order_y=median(span.get("origin", (x, y))[1] for span in spans))
            if spans and spans[-1].get("flags", 0) & 1 and spans[-1]["text"].isdigit():
                row["superscript"] = spans[-1]["text"]
            if replacements:
                row["wingdings_markers_replaced"] = replacements
            if font_repairs:
                row["pdf_font_codes_repaired"] = font_repairs
            yield row
