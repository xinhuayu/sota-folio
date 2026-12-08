"""Find complete illustration bands on scanned pages with readable text."""

import re
from dataclasses import dataclass
from statistics import median

import pymupdf as fitz
from PIL import Image


NOTE = re.compile(
    r"^(?:\*?\s*(?:sources?|notes?)\s*[:.]|[*†‡]\s*\S|(?:資料|资料|數據|数据|料)?來源[：:]|"
    r"(?:资料|数据|料)?来源[：:]|[注註][：:]|說明[：:]|说明[：:])", re.I,
)
CAPTION = re.compile(
    r"^(?P<kind>fig(?:ure)?\.?|table|[图圖表])\s*"
    r"(?:\d+(?:\s*[-–—－.．]\s*\d+)*|[A-Z]\b)",
    re.I,
)
CHINESE_CAPTION_NUMBER = re.compile(
    r"^[图圖表]\s*(?:\d+|[IlⅠ]{1,3})(?:\s*[-–—－.．一]\s*[0-9IlⅠ]+)+"
)
CAPTION_REFERENCE = re.compile(
    r"^[\d–—－-]|^\s*(?:[)）。，、]|显示|顯示|所示|可见|可見|反映|是|shows?\b|illustrates?\b|presents?\b)",
    re.I,
)
CONTINUED_TABLE = re.compile(r"^(?:(?:續前|续前)表|表[（(]续[）)]|table\s+continued\b)", re.I)


@dataclass
class ScanIllustration:
    rect: fitz.Rect
    caption: str


def line_rect(line):
    return fitz.Rect(line["x"], line["y"], line["right"], line["bottom"])


def caption_kind(text):
    if CONTINUED_TABLE.match(text):
        return "table"
    match = CHINESE_CAPTION_NUMBER.match(text) or CAPTION.match(text)
    if match and not CAPTION_REFERENCE.match(text[match.end():]):
        return "table" if match[0][0] == "表" or match[0].casefold().startswith("table") else "figure"
    return None


def prose_line(line, width):
    """Identify a substantial language line, rather than a row of values."""
    text = line["text"]
    letters = sum(char.isalpha() for char in text)
    digits = sum(char.isdigit() for char in text)
    cjk_sentence = len(re.findall(r"[\u3400-\u9fff]", text)) >= 12 and bool(
        re.search(r"[，。；：！？]", text)
    )
    return (
        line["right"] - line["x"] >= width * (.26 if cjk_sentence else .46)
        and letters >= 14
        and (letters >= 2 * digits or cjk_sentence)
        and not caption_kind(text) and not NOTE.match(text)
    )


def source_notes(lines, rect, *, left=None, right=None, first=None):
    """Find adjoining source credits and their wrapped lines."""
    selected = []
    bottom = rect.y1
    for line in sorted(lines, key=lambda row: (row["y"], row["x"])):
        box = line_rect(line)
        if (left is not None and box.x0 < left) or (right is not None and box.x1 > right):
            continue
        if box.y0 < bottom - 2 or box.x0 >= rect.x1 or box.x1 <= rect.x0:
            continue
        size = max(5, line["size"])
        preceding = selected[-1] if selected else first
        if preceding is None:
            if box.y0 - bottom > max(14, size * 1.35):
                break
            if not NOTE.match(line["text"]):
                break
        elif NOTE.match(line["text"]):
            if box.y0 - bottom > max(8, size):
                break
        else:
            base = first if first is not None else selected[0]
            continued_url = re.search(r"https?\s*[:：/]|www\s*\.", line["text"], re.I) or (
                re.search(r"""[/._-]\s*['"’]?\s*$""", preceding["text"])
                and re.search(r"[\w-]/", line["text"])
            )
            if (box.y0 - bottom > max(5, size * (.9 if continued_url else .7))
                    or size > preceding["size"] * 1.16
                    or box.x0 < base["x"] - max(8, size * 2.3)
                    or box.x0 > base["x"] + max(18, size * 5)
                    or caption_kind(line["text"])
                    or (re.search(r"[。.!?]$", preceding["text"]) and not continued_url
                        and not re.match(r"\d", line["text"]))):
                break
        selected.append(line)
        bottom = box.y1
    return selected


def prose_barriers(lines, scope, notes, components):
    """Protect ordinary text and the last short line of a paragraph."""
    body = []
    for line in lines:
        if id(line) in notes or not prose_line(line, scope.width):
            continue
        bounds = line_rect(line)
        nearby = [
            piece for piece in components
            if not piece.is_empty and (piece & bounds).get_area() >= piece.get_area() * .35
        ]
        # Windows OCR may join the short labels of a horizontal flowchart.
        # Several graphic components aligned with a punctuation-free line
        # are stronger evidence than its combined text width.
        if len(nearby) >= 3 and not re.search(r"[。！？.!?，;；]", line["text"]):
            continue
        body.append(line)
    for line in lines:
        if line in body or id(line) in notes or caption_kind(line["text"]):
            continue
        text = line["text"]
        if not re.search(r"[A-Za-z\u3400-\u9fff]", text):
            continue
        ends_sentence = bool(re.search(r"[。！？.!?][”’」』）)]*$", text))
        if re.search(r"\d.*\d.*\d", text) and not ends_sentence and len(re.findall(r"[\u3400-\u9fff]", text)) < 10:
            continue
        if any(
            -1 <= line["y"] - previous["bottom"] <= max(5, previous["size"] * .9)
            and abs(line["x"] - previous["x"]) <= max(3, previous["size"] * .8)
            and previous["size"] * .8 <= line["size"] <= previous["size"] * 1.2
            and line["right"] - line["x"] >= scope.width * (.045 if ends_sentence else .12)
            for previous in body[:]
        ):
            body.append(line)
    return body


def count_rules(mask):
    if mask.width < 1 or mask.height < 1:
        return 0
    levels = mask.resize((1, mask.height), Image.Resampling.BOX).tobytes()
    return sum(value >= 105 and (i == 0 or levels[i - 1] < 105)
               for i, value in enumerate(levels))


def horizontal_rules(mask, left, top, scale):
    """Locate long, thin contiguous rules, distinct from rows of glyphs."""
    width, height = mask.size
    levels = mask.resize((1, height), Image.Resampling.BOX).tobytes()
    groups = []
    for y, value in enumerate(levels):
        if value < 86:
            continue
        if groups and y <= groups[-1][-1] + 1:
            groups[-1].append(y)
        else:
            groups.append([y])
    result = []
    for group in groups:
        if len(group) > max(4, 3 * scale):
            continue
        y = max(group, key=levels.__getitem__)
        data = mask.crop((0, y, width, y+1)).tobytes()
        runs = re.findall(rb"\xff+", data)
        if not runs:
            continue
        rule = max(runs, key=len)
        if len(rule) < width * .30:
            continue
        start = data.index(rule)
        result.append(fitz.Rect(left + start/scale, top+group[0]/scale,
                                left+(start+len(rule))/scale, top+(group[-1]+1)/scale))
    return result


def match_table_rules(rules, label, limit):
    """Keep text-heavy rows between aligned rules below a printed caption."""
    first = next((
        r for r in rules if -1 <= r.y0-label.y1 <= 28
        and r.x0 <= label.x1 and r.x1 >= label.x0
    ), None)
    if first is None:
        return None
    aligned = [
        r for r in rules if first.y1 < r.y0 < limit
        and abs(r.x0-first.x0) <= 18 and abs(r.x1-first.x1) <= 18
    ]
    if not aligned or aligned[-1].y1-first.y0 < 22:
        return None
    return first | aligned[-1]


def image_band(mask, rect, scale, below):
    """Ignore detached running headers and folios outside the chart's ink."""
    levels = mask.resize((1, mask.height), Image.Resampling.BOX).tobytes()
    groups = []
    for y, value in enumerate(levels):
        if value < 1:
            continue
        if groups and y-groups[-1][1] <= 19 * scale:
            groups[-1][1] = y
        else:
            groups.append([y,y])
    # Prefer the substantial group nearest the caption. Axis and legend
    # components are generally separated by only a few points vertically.
    groups = [g for g in groups if g[1]-g[0] >= 18 * scale]
    if not groups:
        return rect
    y0, y1 = groups[0 if below else -1]
    return fitz.Rect(rect.x0, max(rect.y0, rect.y0+y0/scale-5), rect.x1,
                     min(rect.y1, rect.y0+(y1+1)/scale+5))


def scan_illustrations(page, lines, components, gutter=None):
    """Crop captioned charts/tables to ink between the surrounding text lines.

    A caption alone never removes prose. Require a plot component, rules, or
    numeric table rows. Use the unmasked raster once evidence is established so
    axes, faint labels, captions and notes are included in the same clip.
    """
    anchors = [(line, kind) for line in lines if (kind := caption_kind(line["text"]))]
    if not anchors:
        return []
    page_rect = page.rect
    scale = min(1.5, 1100 / max(page_rect.width, page_rect.height))
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False)
    gray = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    paper = median(gray.resize((12, 12)).get_flattened_data())
    ink = gray.point([255 if n < max(75, min(227, paper - 22)) else 0 for n in range(256)])

    def pixels(rect):
        return ink.crop((
            max(0, round((rect.x0 - page_rect.x0) * scale)),
            max(0, round((rect.y0 - page_rect.y0) * scale)),
            min(pix.width, round((rect.x1 - page_rect.x0) * scale)),
            min(pix.height, round((rect.y1 - page_rect.y0) * scale)),
        ))

    results = []
    for anchor, kind in anchors:
        label = line_rect(anchor)
        scope = page_rect + (10, 8, -10, -8)
        if gutter is not None:
            if label.x1 < gutter - 3:
                scope.x1 = gutter
            elif label.x0 > gutter + 3:
                scope.x0 = gutter
        local = [line for line in lines if scope.x0 - 2 <= line["x"] and line["right"] <= scope.x1 + 2]
        nearby_anchors = [line for line, _ in anchors if line in local and line is not anchor]
        notes = [line for line in local if NOTE.match(line["text"])]
        credited = notes + [tail for line in notes for tail in source_notes(
            [row for row in local if row is not line], line_rect(line), left=scope.x0, right=scope.x1,
            first=line)]
        credited_ids = {id(line) for line in credited}
        barriers = prose_barriers(local, scope, credited_ids, components)
        top = max([scope.y0, label.y0 - page_rect.height * .64] + [
            line["bottom"] + 1 for line in barriers + nearby_anchors + credited
            if line["bottom"] <= label.y0
        ])
        bottom = min([scope.y1, label.y1 + page_rect.height * .64] + [
            line["y"] - 1 for line in barriers + nearby_anchors if line["y"] >= label.y1
        ])
        if kind == "table":
            table_limit = min([scope.y1, label.y1 + page_rect.height * .64] + [
                line["y"] - 2 for line in nearby_anchors if line["y"] >= label.y1
            ])
            probe = fitz.Rect(scope.x0, label.y1, scope.x1, table_limit)
            ruled = match_table_rules(
                horizontal_rules(pixels(probe), probe.x0, probe.y0, scale), label, table_limit
            ) if probe.height >= 22 else None
            if ruled is not None:
                band = fitz.Rect(scope.x0, label.y0, scope.x1, ruled.y1 + 2)
                # Column headers and cell rows can resemble prose. A matching
                # pair of outer rules establishes the table's actual extent.
                barriers = [line for line in barriers if not band.intersects(line_rect(line))]
                bottom = min([table_limit] + [
                    line["y"]-1 for line in barriers if line["y"] >= ruled.y1 + 1
                ])
            else:
                band = None
        else:
            band = None
        choices = []
        for below in (kind == "table", kind != "table") if band is None else ():
            upper = label.y1 + 1 if below else top
            lower = bottom if below else label.y0 - 1
            band = fitz.Rect(scope.x0, upper, scope.x1, lower)
            if band.height < max(24, anchor["size"] * 2.1):
                continue
            mask = pixels(band)
            if not mask.getbbox():
                continue
            rules = count_rules(mask)
            pieces = [box & band for box in components if not box.is_empty
                      and (box & band).get_area() >= box.get_area() * .78]
            substantial = fitz.Rect()
            for piece in pieces:
                substantial |= piece
            graphic = (substantial.width >= scope.width * .16 and substantial.height >= 22) or (
                len(pieces) >= 2 and substantial.width >= scope.width * .34 and substantial.height >= 12)
            numeric_rows = sum(
                bool(re.search(r"\d", row["text"]))
                and (len(re.findall(r"\d+(?:[.,]\d+)?", row["text"])) >= 2
                     or row["right"] - row["x"] < scope.width * .28)
                for row in local
                if upper <= row["y"] and row["bottom"] <= lower and id(row) not in credited_ids
            )
            trusted = (rules >= 2 or numeric_rows >= 5) if kind == "table" else graphic or (
                rules >= 1 and numeric_rows >= 3)
            if trusted:
                band = image_band(mask, band, scale, below)
                mask = pixels(band)
                choices.append((band, mask))
                break
        if not choices and band is not None and kind == "table" and ruled is not None:
            choices.append((band,pixels(band)))
        if not choices:
            continue
        band, mask = choices[0]
        x0, y0, x1, y1 = mask.getbbox()
        box = fitz.Rect(band.x0 + x0/scale, band.y0 + y0/scale,
                        band.x0 + x1/scale, band.y0 + y1/scale)
        for line in local:
            bounds = line_rect(line)
            if band.y0 <= bounds.y0 and bounds.y1 <= band.y1 and id(line) not in credited_ids:
                box |= bounds
        box |= label
        if kind == "figure" and band.y1 < label.y0:
            for line in local:
                bounds = line_rect(line)
                if (0 <= bounds.y0-label.y1 <= 6 and abs(bounds.x0-label.x0) <= 11
                        and bounds.width <= label.width * 1.1 and line not in barriers
                        and not caption_kind(line["text"]) and not NOTE.match(line["text"])):
                    box |= bounds
                    break
        tails = source_notes(
            [line for line in local if id(line) not in {id(anchor)} and line not in barriers],
            box, left=scope.x0, right=scope.x1,
        )
        for line in tails:
            box |= line_rect(line)
        clip = (box + (-4, -3, 4, 3)) & scope
        clip.y0 = max(top, clip.y0)
        clip.y1 = min(bottom, clip.y1)
        if (clip.is_empty or clip.get_area() > page_rect.get_area() * .72
                or any((clip & line_rect(row)).get_area() >= line_rect(row).get_area() * .2
                       for row in barriers if not line_rect(row).is_empty)
                or any((clip & old.rect).get_area() >= min(clip.get_area(), old.rect.get_area()) * .2
                       for old in results)):
            continue
        results.append(ScanIllustration(clip, anchor["text"]))
    return sorted(results, key=lambda item: (item.rect.y0, item.rect.x0))
