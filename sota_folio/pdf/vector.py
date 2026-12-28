"""Recognize vector structures that lose meaning when read as rows of text."""

from collections import defaultdict

import pymupdf as fitz

from .illustrations import line_rect


def segments(drawings):
    for drawing in drawings:
        if drawing.get("type") == "f":
            continue
        for item in drawing["items"]:
            if item[0] == "l":
                left, right = sorted(item[1:], key=lambda point: point.x)
                yield left, right


def _bounds(first, second):
    return fitz.Rect(first.x, min(first.y, second.y), second.x, max(first.y, second.y))


def _merge(boxes, gap_x, gap_y):
    merged = []
    for item in boxes:
        box = fitz.Rect(item)
        index = 0
        while index < len(merged):
            other = merged[index]
            if (box + (-gap_x, -gap_y, gap_x, gap_y)).intersects(other):
                box |= merged.pop(index)
                index = 0
            else:
                index += 1
        merged.append(box)
    return merged


def decision_trees(page_rect, lines, strokes):
    """Find forks with left-to-right diverging branches and retain their labels."""
    starts = defaultdict(list)
    forks = []
    arms = []
    for start, end in strokes:
        dx, dy = end.x - start.x, end.y - start.y
        if abs(dy) < 1 and dx >= 16:
            arms.append((start, end))
        if dx < 12 or abs(dy) < 7:
            continue
        key = round(start.x / 3)
        for neighbor in (key - 1, key, key + 1):
            for prior, tip in starts[neighbor]:
                if abs(prior.x - start.x) > 3 or abs(prior.y - start.y) > 22:
                    continue
                if (tip.y - prior.y) * dy < 0:
                    forks.append(_bounds(start, end) | _bounds(prior, tip))
        starts[key].append((start, end))
    if not forks:
        return []

    result = []
    for tree in _merge(forks, min(52, page_rect.width * .14), 12):
        for start, end in arms:
            if tree.x0 - 2 <= start.x <= tree.x1 + 2 and tree.y0 - 3 <= start.y <= tree.y1 + 3:
                tree.x1 = max(tree.x1, end.x)
        limit = tree + (-22, -14, 66, 14)
        labels = []
        for line in lines:
            box = line_rect(line)
            if box in limit and box.width <= min(page_rect.width * .35, 150) and len(line["text"]) <= 38:
                labels.append(box)
        if len(labels) < 2:
            continue
        for box in labels:
            tree |= box
        if tree.width >= 42 and tree.height >= 22:
            result.append((tree + (-3, -3, 3, 3)) & page_rect)
    return result


def stacked_fractions(page, strokes):
    """Locate fraction bars with a number above and below the same short rule."""
    bars = [(left, right) for left, right in strokes
            if 3 <= right.x - left.x <= 25 and abs(left.y - right.y) < .6]
    if not bars:
        return []
    # Short underlines on linked citation numbers can look like fraction bars.
    try:
        links = [link["from"] for link in page.get_links() if link.get("from")]
    except (RuntimeError, ValueError):
        links = []
    if links:
        bars = [(a,b) for a,b in bars if not any((a+b)*.5 in box for box in links)]
        if not bars:
            return []
    blocks = page.get_text("rawdict", flags=fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES)["blocks"]
    numbers = [fitz.Rect(char["bbox"]) for block in blocks for line in block.get("lines", ())
               for span in line["spans"] for char in span["chars"]
               if char["c"].isdigit() and span["size"] <= 12]
    if not numbers:
        return []
    fractions = []
    for left, right in bars:
        y = (left.y + right.y) / 2
        mid = (left.x + right.x) / 2
        above, below = [], []
        for box in numbers:
            if (abs((box.x0 + box.x1) / 2 - mid) > max(2, (right.x - left.x) * .38)
                    or box.x0 < left.x - 2 or box.x1 > right.x + 2):
                continue
            cy = (box.y0 + box.y1) / 2
            if y - 9 <= cy < y - .5 and y - 5 <= box.y1 <= y + 3:
                above.append(box)
            elif y + .5 < cy <= y + 9 and y - 3 <= box.y0 <= y + 5:
                below.append(box)
        if above and below:
            box = fitz.Rect(left.x, y - .8, right.x, y + .8)
            for number in (*above, *below):
                box |= number
            fractions.append(box)
    return fractions


def fraction_crops(page_rect, lines, fractions):
    """Keep the fraction and its complete expression, while leaving adjacent rows alone."""
    crops = []
    for fraction in _merge(fractions, 65, 1.5):
        # Only text crossing the fraction's central baseline belongs to it.
        # The tallest numerator and denominator boxes can touch nearby lines.
        middle = (fraction.y0 + fraction.y1) / 2
        line_boxes = [line_rect(line) for line in lines]
        crop = fitz.Rect(fraction)
        for box in line_boxes:
            if box.y0 - 1 <= middle <= box.y1 + 1 and abs(box.y0 + box.y1 - 2 * middle) <= 17:
                if box.x0 <= fraction.x1 + 66 and box.x1 >= fraction.x0 - 66:
                    crop |= box
        crops.append((crop + (-2, -1.5, 2, 1.5)) & page_rect)
    return _merge(crops, 2, 0)


def symbol_crops(page, lines):
    """Keep equations containing extensible Symbol delimiters as complete images."""
    pieces = [line_rect(row) for row in lines
              if any("\uf8eb" <= char <= "\uf8fe" for char in row["text"])]
    crops = []
    for bounds in _merge(pieces, 65, 2):
        crop = fitz.Rect(bounds)
        for row in lines:
            box = line_rect(row)
            if bounds.y0 <= (box.y0 + box.y1) / 2 <= bounds.y1:
                crop |= box
        crops.append((crop + (-2, -2, 2, 2)) & page.rect)
    return _merge(crops, 2, 0)
