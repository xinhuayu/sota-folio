"""Text extraction and paragraph joining for PDF pages."""

import hashlib
import html
import unicodedata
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
WORD = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")
# Endings that normally follow a hyphen: evidence-based, follow-up, long-term.
COMPOUND_TAILS = frozenset((
    "based controlled related term up specific adjusted driven oriented dependent funded "
    "reported centered centred blind aged sized shaped colored coloured looking").split())
COMPOUND_HEADS = frozenset("all far few ill low new old one six ten two top".split())
# These join without a hyphen: interrelated, overcome, everyman, correlated.
JOINING_HEADS = frozenset((
    "inter non mis dis cor sub super over under out with any every some how where there never mean "
    "fore after back down trans para micro macro multi semi anti auto bio geo photo tele hyper "
    "hypo intra extra ultra infra circum contra counter pre pro per con com des res uni").split())
JOINING_TAILS = frozenset((
    "ing age ages ship hood less ful ment able ible ness ward wards wise man men self selves where "
    "thing things one body most fully fulness line lines ever ant ent ate ion ions ally ate land way ways").split())
CLOSED_WORDS = frozenset((
    "backup setup startup makeup pickup highlight highlights shortcut shortfall together forget "
    "forgive however moreover therefore whereas whenever meanwhile landmark framework network "
    "breakthrough throughout worldwide nationwide longhand shorthand midterm handbook textbook "
    "notebook household daylight sunlight moonlight football railroad seaside roadside outside "
    "inside alongside carpet target season reason legend pageant father mother").split())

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


class Rich(str):
    """Plain text that remembers which characters are raised, lowered, styled or linked.

    marks holds (start, end, tag, target). Ordinary string operations return plain
    text, so join with join_text or append, and write it with markup.
    """

    def __new__(cls, text, marks=()):
        value = super().__new__(cls, text)
        value.marks = tuple(marks)
        return value


TAGS = ("a", "strong", "em", "sup", "sub", "icon")


def _marks(text):
    return getattr(text, "marks", ())


def append(left, right, joined=None):
    """Attach right to left. joined may have altered the end of left, never right."""
    if joined is None:
        joined = str(left) + str(right)
    if not (_marks(left) or _marks(right)):
        return joined
    shift = len(joined) - len(right)
    marks = [(start, min(end, shift), tag, target) for start, end, tag, target in _marks(left) if start < shift]
    for start, end, tag, target in _marks(right):
        start, end = start + shift, end + shift
        for i, (first, last, other, url) in enumerate(marks):
            # A phrase or link that wraps onto the next line is still one phrase.
            if (other, url) == (tag, target) and tag in ("a", "em", "strong") and not joined[last:start].strip():
                marks[i] = (first, end, tag, target)
                break
        else:
            marks.append((start, end, tag, target))
    return Rich(joined, marks)


def markup(text, plain=()):
    """Escape text for XHTML and restore its marks, always properly nested."""
    raw = str(text)
    marks = []
    for start, end, tag, target in _marks(text):
        while start < end and raw[start].isspace():
            start += 1
        while end > start and raw[end - 1].isspace():
            end -= 1
        if start < end and tag not in plain:
            marks.append((start, end, tag, target))

    def write(start, end, tags):
        if not tags:
            return html.escape(raw[start:end])
        out, at = [], start
        for first, last, _, target in sorted(m for m in marks if m[2] == tags[0]):
            first, last = max(first, at), min(last, end)
            if first >= last:
                continue
            out.append(write(at, first, tags[1:]))
            if tags[0] == "icon":
                out.append(f'<img src="{html.escape(target)}" alt="" class="inline-marker" style="display:inline!important;height:1em!important;width:auto;vertical-align:middle"/>')
                at = last
                continue
            href = f' href="{html.escape(target)}"' if target else ""
            out.append(f"<{tags[0]}{href}>{write(first, last, tags[1:])}</{tags[0]}>")
            at = last
        out.append(write(at, end, tags[1:]))
        return "".join(out)

    begin, finish = len(raw) - len(raw.lstrip()), len(raw.rstrip())
    return write(begin, finish, TAGS) if begin < finish else ""


def book_vocabulary(texts):
    """Lowercase words and hyphenated compounds that appear within lines.

    The two halves of a word split across lines are not evidence that either half
    is a word, so they are left out.
    """
    words = set()
    broken = False
    for text in texts:
        found = [word.lower() for word in WORD.findall(text)]
        split = bool(re.search(r"[^\W\d_][-\u00ad¬]\s*$", text))
        if broken and found:
            found = found[1:]
        if split and found:
            found = found[:-1]
        words.update(found)
        broken = split
    return words


def keeps_hyphen(head, tail, vocabulary=None):
    """Decide whether a hyphen at a line end belongs to the word."""
    if vocabulary:
        if head + tail in vocabulary:
            return False
        if f"{head}-{tail}" in vocabulary:
            return True
    if f"{head}-{tail}" in HYPHENATED_COMPOUNDS or (head in TENS and tail in UNITS):
        return True
    # The transliterated article takes a hyphen even across a line break.
    if head == "al" and re.search("[āīūḍḥṣṭẓʿ]", tail):
        return True
    if len(head) < 3 or head in JOINING_HEADS or tail in JOINING_TAILS or f"{head}{tail}" in CLOSED_WORDS:
        return False
    if tail in COMPOUND_TAILS:
        return True
    # Both halves are words this book uses on their own, and it never prints them joined.
    # Short words are often only syllables (man-date), unless they commonly start compounds.
    return (bool(vocabulary) and len(tail) >= 4 and (len(head) >= 4 or head in COMPOUND_HEADS)
            and head in vocabulary and tail in vocabulary)


def imprint_spellings(lines):
    """Recover fragmented imprint lettering only with a unique printed counterpart."""
    forms = {}
    for line in lines:
        if re.fullmatch(r"[A-Za-z]{2,}(?: [A-Za-z]{2,}){1,4}", line):
            forms.setdefault(line.replace(" ", "").lower(), set()).add(line.lower())
    fixes = {}
    for line in lines:
        if (re.fullmatch(r"[a-z]{1,6}(?: [a-z]{1,6}){3,9}", line)
                and sum(len(part) <= 2 for part in line.split()) >= 2):
            match = forms.get(line.replace(" ", ""), set())
            if len(match) == 1:
                fixes[line] = next(iter(match))
    return fixes


def repair_scan_text(text, following=""):
    """Correct high-confidence print OCR confusions without reinterpreting ordinary percentages."""
    text = re.sub(r"(?<=\d)[%％]0(?![\d.．])", "‰", text)
    # A year range can wrap immediately after the printed dash.
    boundary = len(text)
    def year(m):
        if m.start() < boundary and int(m[1]) < int(m[2]):
            return m[1] + "—"
        return m[0]
    text = re.sub(r"(?<!\d)([12]\d{3})一(?=\s*([12]\d{3})(?!\d))",
                  year, text + "\n" + following[:5])[:boundary]
    # Restrict missing spaces to parenthesized biographical names with dates.
    def name(m):
        if " " in m[0].strip():
            return m[0]
        return re.sub(r"(?<=[a-z]{3})(?=[A-Z][a-z]{2,})", " ", m[0])
    return re.sub(r"[(（][A-Z][A-Za-z .'-]{4,70}(?=[，,]\s*\d{3,4}[-—–])", name, text)


def join_text(left, right, english=False, vocabulary=None, kept=None):
    """Join two printed lines or fragments. kept collects hyphens retained by judgement."""
    return append(left, right, _join(str(left), str(right), english, vocabulary, kept))


def _join(left, right, english, vocabulary, kept):
    if english and left and right:
        if left.endswith(("¬", "\u00ad")) and right[0].isalpha():
            return left[:-1] + right
        # A lowercase continuation after a line-ending alphabetic fragment is
        # usually a typesetting hyphen. Preserve it when the book, a known
        # spelling or the two halves show that it is a compound.
        head = re.search(r"([^\W\d_]{2,})-$", left)
        tail = re.match(r"[^\W\d_]+", right)
        if head and tail and tail.group()[0].islower():
            head, tail = head.group(1).lower(), tail.group().lower()
            if keeps_hyphen(head, tail, vocabulary):
                if kept is not None and not (vocabulary and f"{head}-{tail}" in vocabulary):
                    kept.add(f"{head}-{tail}")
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


def _span_marks(spans):
    """Find raised, lowered, italic and bold text within one printed line."""
    main = max(spans, key=lambda s: (len(s["text"].strip()) * s["size"] ** 2), default=None)
    if main is None:
        return
    base = main.get("origin", (0, 0))[1]
    at = 0
    for span in spans:
        end = at + len(span["text"])
        content = span["text"].strip()
        flags, font = span.get("flags", 0), span.get("font", "").casefold()
        if content:
            rise = (base - span.get("origin", (0, base))[1]) / max(1, main["size"])
            small = span["size"] <= main["size"] * .86
            if span is not main and len(content) <= 12:
                if rise >= .12 and (small or flags & 1):
                    yield at, end, "sup", ""
                elif rise <= -.06 and small:
                    yield at, end, "sub", ""
            if flags & 2 or "italic" in font or "oblique" in font:
                yield at, end, "em", ""
            if flags & 16 or "bold" in font:
                yield at, end, "strong", ""
        at = end


def _with_marks(text, spans):
    """Attach marks when character repairs have not moved any text."""
    raw = "".join(span["text"] for span in spans)
    if len(text) != len(raw.strip()):
        return text
    shift = len(raw) - len(raw.lstrip())
    marks = [(max(0, a - shift), min(len(text), b - shift), tag, url) for a, b, tag, url in _span_marks(spans)]
    marks = [m for m in marks if m[0] < m[1]]
    return Rich(text, marks) if marks else text


# Unmapped Identity-H codes are local to the embedded subset. Never infer
# these letters from a font family or a low character code alone.
_SUBSET_CODES = {
    "226e23ccbccbf53d77d4625672342572c022519cda7283cd905911d1bd12d617": {8: "\u0300"},
    "dfff52810760ed7aabcc6d76cd1949ee49644a8c9365bcd5a5551e3b18335ad1": {3: "ī", 6: "ḍ", 5: "ū"},
    "904008012359e1d25970f50ed3f0047678dbf9e5b76e0f9d03ffef989adce395": {1: "\u0308"},
}


def _subset_codes(page, font):
    matches = [xref for xref, _, kind, name, _, enc, *_ in page.get_fonts()
               if kind == "Type0" and enc == "Identity-H"
               and FONT_SUBSET_PREFIX.sub("", name) == font + "-Identity-H"]
    if len(matches) != 1:
        return {}
    try:
        data = page.parent.extract_font(matches[0])[3]
    except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
        return {}
    return _SUBSET_CODES.get(hashlib.sha256(data).hexdigest(), {}) if data else {}


def _span_text(spans, page=None, subsets=None):
    if subsets is None:
        subsets = {}
    parts = []
    replacements = spacing = comparisons = 0
    for span in spans:
        text = span["text"]
        font = FONT_SUBSET_PREFIX.sub("", span.get("font", "")).casefold()
        if page is not None and re.search(r"[\x01-\x08\x0b\x0c\x0e-\x1f]", text):
            family = span.get("font", "")
            if family not in subsets:
                subsets[family] = _subset_codes(page, family)
            codes = subsets[family]
            if codes:
                spacing += sum(ord(c) in codes for c in text)
                text = text.translate(codes)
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
    if spacing:
        text = unicodedata.normalize("NFC", text)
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


# Expand only typographic Latin ligatures. Broad compatibility normalization
# would also change mathematical symbols, footnote markers and superscripts.
PRINT_LETTERS = str.maketrans(dict(zip("ﬀﬁﬂﬃﬄﬅﬆ", ("ff", "fi", "fl", "ffi", "ffl", "st", "st"))))


def pdf_lines(page, clip=None, *, split_initial=False):
    subsets = {}
    blocks = page.get_text(
        "dict", clip=clip, flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
    )["blocks"]
    for block in blocks:
        if block["type"] != 0:
            continue
        for line in block["lines"]:
            spans = [dict(span, text=span["text"].translate(PRINT_LETTERS))
                     if re.search("[ﬀ-ﬆ]", span["text"]) else span for span in line["spans"]]
            x, y, right, bottom = line["bbox"]
            # Some PDFs put the decorative initial and heading in one line,
            # with an artificial space. Give both runs their actual geometry.
            if (split_initial and len(spans) > 1 and re.fullmatch("[A-Z]", spans[0]["text"])
                    and spans[0]["size"] >= 22 and spans[0]["size"] >= 1.25 * spans[1]["size"]
                    and spans[1]["size"] >= 16 and abs(line.get("dir", (1, 0))[1]) < .01):
                tail = [s for s in spans[1:] if s["text"].strip()]
                if tail and re.match("[a-z]{2}", tail[0]["text"]):
                    first = spans[0]
                    a, b, c, d = first["bbox"]
                    yield dict(text=first["text"], x=a, y=b, right=c, bottom=d,
                               size=first["size"], order_y=first["origin"][1])
                    spans = spans[spans.index(tail[0]):]
                    bounds = fitz.Rect(tail[0]["bbox"])
                    for span in spans[1:]:
                        bounds.include_rect(span["bbox"])
                    x, y, right, bottom = bounds
            text, replacements, font_repairs = _span_text(spans, page, subsets)
            if abs(line.get("dir", (1, 0))[1]) < .01:
                text = _with_marks(text, spans)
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
