"""Find text that simple page rules lose: edge lines, extra columns and tables without lines."""

from collections import Counter, defaultdict
import re
import unicodedata

import pymupdf as fitz

from .scanner import scan_background
from .text import Rich, append, pdf_lines


def gutters(gutter):
    """A page has no gutter, one gutter, or a tuple of them."""
    if gutter is None:
        return ()
    return gutter if isinstance(gutter, tuple) else (gutter,)


def several_columns(lines, rect):
    """Gutters of a page set in three to five prose columns, otherwise None."""
    width = rect.width
    body = [l for l in lines if width * .11 <= l["right"] - l["x"] <= width * .34
            and sum(c.isalpha() for c in l["text"]) >= 8]
    if len(body) < 18:
        return None
    steps = [rect.x0 + width * n / 200 for n in range(201)]
    allowed = len(body) * .04
    bands, start = [], None
    for x in steps:
        covered = sum(l["x"] < x < l["right"] for l in body) > allowed
        if covered and start is None:
            start = x
        elif not covered and start is not None:
            bands.append((start, x))
            start = None
    if start is not None:
        bands.append((start, rect.x1))
    if not 3 <= len(bands) <= 5:
        return None
    widths = [b - a for a, b in bands]
    if min(widths) < .55 * max(widths):
        return None
    groups = [[l for l in body if a - 3 <= l["x"] and l["right"] <= b + 3] for a, b in bands]
    if min(map(len, groups)) < 5:
        return None
    shared = min(max(l["bottom"] for l in g) for g in groups) - max(min(l["y"] for l in g) for g in groups)
    if shared < rect.height * .1:
        return None
    # A table also has bands, but its cells are short or mostly figures.
    for group in groups:
        words = sorted(len(l["text"].split()) for l in group)[len(group) // 2]
        han = sum(len(re.findall(r"[\u3400-\u9fff]", l["text"])) for l in group) / len(group)
        digits = sum(c.isdigit() for l in group for c in l["text"])
        letters = sum(c.isalpha() for l in group for c in l["text"])
        if (words < 3 and han < 6) or digits > letters * .4:
            return None
    return tuple((left[1] + right[0]) / 2 for left, right in zip(bands, bands[1:]))


def _label(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def edge_text(doc, pages, cfg, ignored):
    """Separate body lines near the page edge from headers, footers and page numbers.

    Returns the lines to keep and, by page, other words that will be left out.
    """
    if "top_margin" in cfg or "bottom_margin" in cfg:
        return {}, {}
    rows, exact, numbered = {}, defaultdict(set), defaultdict(set)
    for p in sorted(pages):
        page = doc[p - 1]
        height = page.rect.height
        raw = cfg.get("_ocr_lines", {}).get(p, cfg.get("_scan_rows", {}).get(p))
        lines = [l for l in (pdf_lines(page) if raw is None else raw) if l["text"] and not ignored(l, page)]
        rows[p] = lines
        for line in lines:
            edge = "top" if line["y"] < height * .1 else "bottom" if line["y"] > height * .85 else None
            if edge:
                exact[edge, _label(line["text"])].add(p)
                numbered[edge, re.sub(r"\d+", "#", _label(line["text"]))].add(p)
    keep, omitted = defaultdict(set), {}
    for p, lines in rows.items():
        page = doc[p - 1]
        width, height = page.rect.width, page.rect.height
        inside = [l for l in lines if height * .025 <= l["y"] <= height * .93]
        outside = {"top": [l for l in lines if l["y"] < height * .025],
                   "bottom": [l for l in lines if l["y"] > height * .93]}
        scanned = None
        for edge, group in outside.items():
            # Work outwards, so each accepted line can support the next one.
            for line in sorted(group, key=lambda l: l["y"], reverse=edge == "top"):
                size = line["size"]
                label = _label(line["text"])
                wide = line["right"] - line["x"] >= width * .45
                repeated = len(exact[edge, label]) > 1 or (
                    not wide and len(numbered[edge, re.sub(r"\d+", "#", label)]) > 1)
                beside = [l for l in inside if (l["y"] > line["y"] if edge == "top" else l["y"] < line["y"])
                          and min(l["right"], line["right"]) - max(l["x"], line["x"])
                          >= .3 * min(l["right"] - l["x"], line["right"] - line["x"])]
                nearest = min(beside, key=lambda l: abs(l["y"] - line["y"]), default=None)
                # A recovered line must not pull a distant footer or account stamp
                # at the same height back into the reading order.
                same_row = any(abs(l["y"] - line["y"]) < .3 * size
                               and max(line["x"] - l["right"], l["x"] - line["right"]) <= 3 * size
                               and (l["x"], l["y"], l["text"]) in keep[p] for l in inside)
                follows = nearest is not None and (
                    abs(nearest["size"] - size) <= .12 * size
                    and abs(nearest["y"] - line["y"]) <= 1.65 * size)
                # A unique display heading can sit above the top inset. On a
                # poster, the first line may instead align with the line below.
                heading = (edge == "top" and line["bottom"] > height * .025
                           and sum(c.isalpha() for c in line["text"]) >= 3
                           and (size >= .029 * height or (
                               nearest and size >= .014 * height and line["text"].isupper()
                               and abs(nearest["right"] - line["right"]) <= size
                               and .65 * size <= nearest["size"] <= 1.4 * size
                               and nearest["y"] - line["y"] < 2.5 * size)))
                imprint = (edge == "bottom" and nearest and line["text"].isupper()
                           and nearest["text"].isupper() and not any(c.isdigit() for c in line["text"])
                           and sum(c.isalpha() for c in line["text"]) >= 6
                           and size >= .012 * height and abs(line["right"] - nearest["right"]) <= size
                           and .55 * nearest["size"] <= size <= 1.4 * nearest["size"]
                           and abs(line["y"] - nearest["bottom"]) <= .55 * size)
                # Series headings on scanned covers may be offset from the subtitle.
                series = (edge == "top" and line["bottom"] > .025 * height
                          and size >= .014 * height and len(label) >= 6
                          and re.search(r"(?:教材|丛书|叢書|系列|文库|文庫)$", line["text"])
                          and any(0 <= row["y"] - line["bottom"] <= 1.5 * size
                                  and re.search(r"教材|系列|丛书|叢書", row["text"]) for row in inside))
                if not repeated and (follows or same_row or heading or imprint or series):
                    keep[p].add((line["x"], line["y"], line["text"]))
                    inside.append(line)
                elif not repeated:
                    if scanned is None:
                        scanned = any(scan_background(page, image) for image in page.get_image_info())
                    # Recognition specks at a scan's edge are not missing words.
                    if sum(c.isalpha() for c in line["text"]) >= (12 if scanned else 3):
                        omitted.setdefault(p, []).append(line["text"])
    return dict(keep), omitted


def _rows(page):
    rows = []
    for line in sorted(pdf_lines(page), key=lambda l: (l["order_y"], l["x"])):
        if not line["text"]:
            continue
        if rows and abs(line["order_y"] - rows[-1][0]["order_y"]) < .36 * min(line["size"], rows[-1][0]["size"]):
            rows[-1].append(line)
        else:
            rows.append([line])
    for row in rows:
        row.sort(key=lambda l: l["x"])
        cells = []
        for line in row:
            if cells and line["x"] - cells[-1]["right"] < .8 * line["size"]:
                cells[-1] = dict(cells[-1], right=max(cells[-1]["right"], line["right"]),
                                 bottom=max(cells[-1]["bottom"], line["bottom"]),
                                 text=cells[-1]["text"] + " " + line["text"])
            else:
                cells.append(line)
        yield cells


def _contents(rows):
    """A contents list also has aligned columns, but it reads well as text."""
    last = [row[-1]["text"].strip() for row in rows]
    if not all(re.fullmatch(r"\d+|[ivxlc]+", text) for text in last):
        return False
    numbers = [int(text) for text in last if text.isdigit()]
    return numbers == sorted(numbers) and sum(
        bool(re.match(r"(?:\d+(?:\.\d+)*\.?|[IVX]+\.?|chapter\b.*|part\b.*)$", row[0]["text"].strip(), re.I))
        for row in rows) >= .6 * len(rows)


def unruled_tables(page):
    """Boxes around aligned rows of short cells that have no ruled grid."""
    width = page.rect.width
    rows = list(_rows(page))

    def short(row, least):
        return len(row) >= least and all(
            len(c["text"].split()) <= 6 and c["right"] - c["x"] <= width * .35 for c in row)

    runs, run = [], []
    for row in rows:
        near = run and row[0]["y"] - run[-1][0]["bottom"] <= 1.8 * row[0]["size"]
        if short(row, 3) and (near or not run):
            run.append(row)
            continue
        if run:
            runs.append(run)
        run = [row] if short(row, 3) else []
    if run:
        runs.append(run)
    for run in runs:
        count, frequency = Counter(map(len, run)).most_common(1)[0]
        regular = [row for row in run if len(row) == count]
        if frequency < max(3, .6 * len(run)) or _contents(regular):
            continue
        aligned = True
        for column in zip(*regular):
            tolerance = .8 * column[0]["size"]
            edges = ([c["x"] for c in column], [c["right"] for c in column],
                     [(c["x"] + c["right"]) / 2 for c in column])
            aligned &= any(sum(abs(v - sorted(values)[len(values) // 2]) <= tolerance for v in values)
                           >= .75 * len(values) for values in edges)
        cells = [c["text"] for row in regular for c in row[1:]]
        figures = sum(bool(re.search(r"\d", text)) for text in cells) / len(cells)
        brief = sum(len(text.split()) for text in cells) / len(cells)
        if not aligned or brief > 4 or not (figures >= .3 or brief <= 2):
            continue
        box = fitz.Rect()
        for row in run:
            for cell in row:
                box |= fitz.Rect(cell["x"], cell["y"], cell["right"], cell["bottom"])
        # Headings above the columns belong to the table.
        first = rows.index(run[0])
        for row in reversed(rows[max(0, first - 3):first]):
            size = row[0]["size"]
            if not short(row, 2) or box.y0 - max(c["bottom"] for c in row) > 1.2 * size:
                break
            for cell in row:
                box |= fitz.Rect(cell["x"], cell["y"], cell["right"], cell["bottom"])
        yield (box + (-4, -3, 4, 3)) & page.rect


def add_links(page, lines):
    """Mark the words that a web or mail link covers."""
    try:
        links = [l for l in page.get_links() if l["kind"] == fitz.LINK_URI
                 and re.match(r"(?:https?://|mailto:)\S+$", l.get("uri", ""), re.I)]
    except (RuntimeError, ValueError):
        return
    if not links or not lines:
        return
    words = page.get_text("words")
    for link in links:
        area = fitz.Rect(link["from"])
        covered = [w for w in words if fitz.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2) in area]
        for line in lines:
            here = sorted((w for w in covered if line["y"] <= (w[1] + w[3]) / 2 <= line["bottom"]
                           and line["x"] - 1 <= (w[0] + w[2]) / 2 <= line["right"] + 1), key=lambda w: w[0])
            phrase = [w[4] for w in here]
            if not phrase:
                continue
            phrase[-1] = phrase[-1].rstrip(".,;:") or phrase[-1]
            found = list(re.finditer(r"\s*".join(map(re.escape, phrase)), str(line["text"])))
            if not found:
                continue
            share = (here[0][0] - line["x"]) / max(1, line["right"] - line["x"])
            best = min(found, key=lambda m: abs(m.start() / len(line["text"]) - share))
            marks = getattr(line["text"], "marks", ())
            if not any(tag == "a" and a < best.end() and b > best.start() for a, b, tag, _ in marks):
                line["text"] = Rich(line["text"], (*marks, (best.start(), best.end(), "a", link["uri"])))


def attach_script(left, right):
    """Join a raised or lowered fragment that the PDF stores as its own line, or return None."""
    text = right["text"].strip()
    gap = right["x"] - left["right"]
    if not (1 <= len(text) <= 4 and right["size"] <= .8 * left["size"] and -2 <= gap <= .3 * left["size"]
            and left["text"][-1:].strip()):
        return None
    rise = (left.get("order_y", left["y"]) - right.get("order_y", right["y"])) / left["size"]
    tag = "sup" if rise >= .12 else "sub" if rise <= -.06 else None
    return append(left["text"], Rich(text, [(0, len(text), tag, "")])) if tag else None


STOPWORDS = {
    "en": "the and of to in is was that for with as on are by from this which were not his have it be",
    "fr": "le les des et est dans une pour que qui sur avec pas ce il elle sont par au du la un cette",
    "es": "el los las y es en una para que del con por no se su como más pero está son un fue",
    "de": "der die das und ist in den dem zu mit für nicht ein eine auf von sich auch des im werden",
    "it": "il gli e è di che per una con non sono del della nel si come più anche alla un dei",
    "pt": "o os as e é de que para uma com não do da em se por mais como dos ao foi são",
    "nl": "de het een en van is in dat op te zijn met voor niet aan er ook als bij naar",
}


def latin_language(text):
    """Name the language of Latin-script prose from its commonest small words, or None."""
    words = Counter(re.findall(r"[^\W\d_]+", text[:400_000].lower()))
    total = sum(words.values())
    if total < 40:
        return None
    scores = sorted(((sum(words[w] for w in set(listed.split())), tag) for tag, listed in STOPWORDS.items()),
                    reverse=True)
    (best, tag), (second, _) = scores[:2]
    return tag if best >= .12 * total and best >= 1.15 * second else None


def other_script(text):
    """Language tag for a book printed mainly in Cyrillic, Greek or Korean."""
    counts = {"ru": len(re.findall(r"[\u0400-\u04ff]", text)), "el": len(re.findall(r"[\u0370-\u03ff]", text)),
              "ko": len(re.findall(r"[\uac00-\ud7a3]", text))}
    tag = max(counts, key=counts.get)
    if counts[tag] < 60 or counts[tag] < .6 * sum(c.isalpha() for c in text):
        return None
    if tag == "ru" and len(re.findall(r"[іїєґ]", text.lower())) > .01 * counts[tag]:
        return "uk"
    return tag
