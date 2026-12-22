"""Vertical Chinese scan geometry. Keep physical boxes for source review."""

import re
import sys
from collections import Counter
from statistics import median

import pymupdf as fitz
from PIL import Image

HAN = re.compile(r"[\u3400-\u9fff]")
MARK = re.compile(r"[，。？！、；：]")
FOLIO = re.compile(r"[○〇一二三四五六七八九十百零0-9]{1,6}")


def is_vertical(rows):
    """Require several separated Han columns, not a rotated caption or axis."""
    columns = []
    total = support = 0
    for row in rows:
        text = row["text"]
        han = len(HAN.findall(text))
        total += sum(c.isalpha() for c in text)
        w, h = row["right"] - row["x"], row["bottom"] - row["y"]
        if han >= 4 and han >= len(text) * 0.45 and h >= 2.8 * w and w > 0:
            columns.append(((row["x"] + row["right"]) / 2, w))
            support += han
    if len(columns) < 3 or support < max(24, total * 0.62):
        return False
    width = median(w for _, w in columns)
    centers = []
    for center, _ in sorted(columns):
        if not centers or center - centers[-1] > 0.65 * width:
            centers.append(center)
    return len(centers) >= 3


def ordered(rows):
    groups = []
    for row in sorted(rows, key=lambda r: -(r["x"] + r["right"])):
        center = (row["x"] + row["right"]) / 2
        width = row["right"] - row["x"]
        if not groups or groups[-1][0] - center > 0.5 * min(groups[-1][1], width):
            groups.append((center, width, []))
        groups[-1][2].append(row)
    return [row for _, _, group in groups for row in sorted(group, key=lambda r: r["y"])]


def _dot(cell):
    # Normalized 27-pixel em. A printed full stop encloses clear paper.
    box = cell.getbbox()
    if not box:
        return None
    x, y, right, bottom = box
    if not (3 <= right - x <= 14 and 4 <= bottom - y <= 15 and 15 <= x + right <= 40):
        return None
    mark = cell.crop(box)
    if not 9 <= mark.histogram()[255] <= 88:
        return None
    for j in range(2, mark.height - 2) if mark.width >= 8 else ():
        for i in range(2, mark.width - 2):
            if (
                not mark.getpixel((i, j))
                and not mark.getpixel((i + 1, j))
                and any(mark.getpixel((k, j)) for k in range(i))
                and any(mark.getpixel((k, j)) for k in range(i + 2, mark.width))
                and any(mark.getpixel((i, k)) for k in range(j))
                and any(mark.getpixel((i, k)) for k in range(j + 1, mark.height))
            ):
                return "。"
    return "，" if mark.width <= 13 else None


def recover(image, row, scale, pitch):
    """Fit cell boundaries to whitespace. Reject unaccounted cells or glyphs."""
    text = row["text"]
    if not 5 <= len(text) <= 96 or any(not (HAN.match(c) or MARK.match(c)) for c in text):
        return text
    height = row["bottom"] - row["y"]
    width = row["right"] - row["x"]
    if not (0.75 * pitch < width < 1.95 * pitch and len(text) < height / pitch + 1 < 112):
        return text
    center = (row["x"] + row["right"]) / 2
    box = (center - pitch / 2, row["y"], center + pitch / 2, row["bottom"])
    if box[0] < 0 or box[1] < 0 or box[2] * scale > image.width or box[3] * scale > image.height:
        return text
    strip = image.crop(tuple(round(x * scale) for x in box))
    if strip.width < 14 or strip.height < 60:
        return text
    size = round(height * 27 / pitch)
    strip = strip.resize((27, size), Image.Resampling.BILINEAR)
    lo, hi = strip.getextrema()
    if hi - lo < 55:
        return text
    ink = strip.point(lambda v: 255 if v < lo + (hi - lo) * 0.55 else 0)
    data = ink.tobytes()
    projection = [data.count(b"\xff", j, j + 27) for j in range(0, len(data), 27)]
    best = None
    for count in range(max(len(text) + 1, round(size / 27) - 4), min(106, round(size / 27) + 7)):
        for start in range(0, 11, 2):
            for tail in range(0, 11, 2):
                step = (size - start - tail) / count
                if not 22.5 <= step <= 30:
                    continue
                edges = [round(start + i * step) for i in range(count + 1)]
                cost = sum(projection[j] for j in edges[1:-1]) / (count - 1) + 0.12 * abs(step - 27)
                if best is None or cost < best[0]:
                    best = cost, edges
    if not best or best[0] > 6:
        return text
    edges = best[1]
    marks = {}
    for i, (start, end) in enumerate(zip(edges, edges[1:])):
        if sum(projection[start + 3 : end - 3]) <= 88:
            symbol = _dot(ink.crop((0, start + 3, 27, end - 3)))
            if symbol:
                marks[i] = symbol
    if len(marks) < len(edges) - 1 - len(text):
        return text
    result = []
    pos = 0
    for i in range(len(edges) - 1):
        if i in marks and (pos == len(text) or not MARK.match(text[pos])):
            if not result or MARK.match(result[-1]):
                return text
            result.append(marks[i])
        elif pos < len(text):
            result.append(text[pos])
            pos += 1
        else:
            return text
    return "".join(result) if pos == len(text) else text


def prepare(page, rows, stats):
    """Annotate reading order and paragraph starts without rotating the scan."""
    rows = ordered(rows)
    body = [
        r
        for r in rows
        if len(HAN.findall(r["text"])) >= 10 and r["bottom"] - r["y"] > 5 * (r["right"] - r["x"])
    ]
    if not body:
        body = rows
    widths = [r["right"] - r["x"] for r in body]
    ratios = sorted((r["bottom"] - r["y"]) / len(r["text"]) for r in body if r["text"])
    pitch = min(median(widths), ratios[len(ratios) // 6]) if ratios else median(widths)
    top = sorted(r["y"] for r in body)[len(body) // 6]
    bottom = max(r["bottom"] for r in body)
    scale = min(2.7, 3200 / max(page.rect.width, page.rect.height))
    image = None
    if 14 <= pitch * scale <= 256:
        try:
            pm = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False)
            image = Image.frombytes("L", (pm.width, pm.height), pm.samples)
        except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
            stats.setdefault("vertical_punctuation_skipped", []).append(page.number + 1)
    previous = None
    for i, row in enumerate(rows):
        row["order_y"] = i
        row["size"] = row["right"] - row["x"]
        row["vertical_start"] = (
            row["y"] > top + pitch * 1.2
            or bool(
                previous and previous["y"] > top + pitch * 4 and row["y"] < previous["y"] - pitch * 2
            )
            or bool(previous and previous["bottom"] < bottom - pitch * 1.6)
        )
        row["vertical_short"] = row["bottom"] < bottom - pitch * 1.6
        if image is not None and row["bottom"] > row["y"] and row["size"] > 0:
            original = row["text"]
            restored = recover(image, row, scale, pitch)
            if (
                restored == original
                and len(original) >= 8
                and row["bottom"] - row["y"] > pitch * len(original)
            ):
                restored = recover(image, row, scale, pitch * 0.93)
            if restored.endswith("一") and len(restored) >= 5 and row["bottom"] < page.rect.height:
                # An upright exclamation can be recognized as the horizontal
                # digit one when the column is rotated for recognition.
                mid = (row["x"] + row["right"]) / 2
                end = row["bottom"]
                box = (mid - pitch * 0.48, end - pitch, mid + pitch * 0.48, end)
                cell = image.crop(tuple(round(k * scale) for k in box)).resize((27, 27))
                mask = cell.point(lambda v: 255 if v < 150 else 0)
                # Ignore the bottom edge of the preceding character.
                mask = mask.crop((0, 4, 27, 27))
                bounds = mask.getbbox()
                if bounds:
                    x, y, r, b = bounds
                    if 3 <= r - x <= 7 and b - y >= 17 and 19 <= x + r <= 35:
                        widths = [mask.crop((x, j, r, j + 1)).histogram()[255] for j in range(y, b)]
                        if max(widths[:7]) > min(widths[-9:-4]) and max(widths[-4:]) > max(widths[:7]):
                            restored = restored[:-1] + "！"
                            stats["vertical_exclamations"] = stats.get("vertical_exclamations", 0) + 1
            if restored != original:
                row["text"] = restored
                stats["vertical_marks_added"] = (
                    stats.get("vertical_marks_added", 0) + len(restored) - len(original)
                )
        previous = row
    return rows


def consensus(rows, counts, log, number):
    from .scan_proof import record_change

    for row in rows:
        options = row.pop("upright", ())
        text = row["text"]
        if len(options) != 2 or any(len(s) != len(text) for s in options):
            continue
        updated = list(text)
        for i, (original, first, second) in enumerate(zip(text, *options)):
            if first != second or first == original or not HAN.fullmatch(original):
                continue
            # A pair must recur outside the disputed position. Never guess
            # changes to numbers or replace a spelling already common here.
            if original in "零一二三四五六七八九十百千萬万":
                continue

            def score(char):
                return max(
                    counts[text[i - 1] + char] if i else 0,
                    counts[char + text[i + 1]] if i + 1 < len(text) else 0,
                )

            if score(first) >= 3 and score(original) <= 1:
                updated[i] = first
        fixed = "".join(updated)
        if fixed != text:
            record_change(log, number, "Upright OCR consensus", text, fixed)
            row["text"] = fixed


def direction(config):
    value = config.get("text_direction", "auto")
    if value not in ("auto", "vertical", "horizontal"):
        raise ValueError("text_direction must be auto, vertical or horizontal")
    return value


def identify(doc, pages, stats, log, checked, *, forced=False):
    selected = {n for n, rows in pages.items() if rows and (forced or is_vertical(rows))}
    if not selected:
        return set()
    counts = Counter()
    for n in selected:
        for row in pages[n]:
            value = row["text"]
            counts.update(value[i : i + 2] for i in range(len(value) - 1))
    for n in checked(sorted(selected)):
        consensus(pages[n], counts, log, n)
        pages[n] = prepare(doc[n - 1], pages[n], stats)
    stats["vertical_pages"] = sorted(selected)
    return selected


def margins(rows, rect, titles):
    """Paired running title and page number outside the main type area."""
    removed = set()
    main = [
        r
        for r in rows
        if len(HAN.findall(r["text"])) >= 10 and r["bottom"] - r["y"] > 0.50 * rect.height
    ]
    if not main:
        main = [
            r
            for r in rows
            if len(HAN.findall(r["text"])) >= 7
            and r["bottom"] - r["y"] > 0.16 * rect.height
            and titles[r["text"]] < 3
        ]
    if not main:
        return removed
    size = median(r["size"] for r in main)
    left, right = min(r["x"] for r in main), max(r["right"] for r in main)
    for row in rows:
        if (row["right"] > left and row["x"] < right) or row["size"] > 1.1 * size:
            continue
        if row["x"] > 0.28 * rect.width and row["right"] < 0.72 * rect.width:
            continue
        if not 0.125 * rect.height < row["y"] < 0.29 * rect.height or row["bottom"] > rect.height * 0.62:
            continue
        paired = [
            r
            for r in rows
            if abs(r["x"] - row["x"]) < size * 0.55
            and 0.62 * rect.height < r["y"] < 0.86 * rect.height
            and FOLIO.fullmatch(r["text"])
        ]
        similar = any(
            other["size"] > row["size"] * 1.5
            and len(other["text"]) == len(row["text"]) >= 3
            and sum(a != b for a, b in zip(other["text"], row["text"])) <= 1
            for other in rows
        )
        if "…" in row["text"] or "..." in row["text"]:
            continue
        if paired or similar or (titles[row["text"]] >= 3 and row["size"] < 0.91 * size):
            removed.add(id(row))
            removed.update(map(id, paired))
    return removed


def match_heading(lines, title, key):
    """Only repair a unique numbered heading at the bookmarked destination."""
    match = re.fullmatch(r"[（(](\d+)[）)]\s*(.+)", title)
    if not match:
        return None
    number, label = match.groups()
    wanted = key(label)
    candidates = []
    for i, row in enumerate(lines):
        printed = re.fullmatch(r"[（(](\d+|∞)[）)]\s*(.+)", row["text"])
        if not printed:
            continue
        actual = key(printed[2])
        if actual == wanted and len(wanted) >= 4 and printed[1] == "∞" and number == "8":
            candidates.append(i)
        elif printed[1] == number and len(wanted) == len(actual) and len(actual) >= 4:
            if sum(a != b for a, b in zip(actual, wanted)) <= 1:
                candidates.append(i)
        elif printed[1] == number and len(actual) == 1 and len(wanted) == 2:
            from sota_folio.convert.epub.chinese import simplify

            if actual == wanted[0] or (
                sys.platform == "win32" and simplify(actual) == simplify(wanted[0])
            ):
                candidates.append(i)
    if len(candidates) == 1:
        return candidates[0], candidates[0] + 1
    return None


def contents_pages(headings, selected, pages, key):
    """Rebuild only dedicated contents leaves whose entries match the outline."""
    result = set()
    for index, h in enumerate(headings):
        if h["page"] not in selected or key(h["title"]) not in {"目次", "目錄", "目录"}:
            continue
        targets = {key(item["title"]) for item in headings[index + 1 :]}
        if len(targets) < 4:
            continue
        for number in range(h["page"], min(h["page"] + 6, headings[index + 1]["page"])):
            if number not in selected:
                break
            rows = [r["text"] for r in pages[number] if r["bottom"] - r["y"] > r["size"] * 2]
            entries = [t for t in rows if len(HAN.findall(t)) >= 3]
            if any(len(HAN.findall(r["text"])) >= 3 and r["text"] not in entries for r in pages[number]):
                break
            # Never erase a paragraph merely because it shares a leaf with a list.
            if (
                any(
                    key(t) not in targets
                    and not (
                        ("…" in t or "..." in t)
                        and len(key(t)) >= 3
                        and any(
                            key(t).lstrip("0123456789") == label.lstrip("0123456789")
                            for label in targets
                        )
                    )
                    for t in entries
                )
                or sum(key(t) in targets for t in entries) < max(3, 0.65 * len(entries))
                or sum("…" in t or "..." in t for t in entries) < 2
                or any(len(HAN.findall(t)) > 25 or "。" in t for t in entries)
            ):
                break
            result.add(number)
    return result
