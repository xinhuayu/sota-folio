"""Fit vertical OCR glyphs to printed type and adjacent rules inside the local OCR process."""

import re


def analyse(n, r, im):
    import numpy as np
    import cv2

    # Normalize each strip to a 52-pixel grid before fitting character centres.
    x = round((r["x"] + r["right"]) / 2)
    h = r["bottom"] - r["y"]
    if not 10 <= n <= 200 or h / n > 95 or h / n < 4:
        return
    y = max(0, round(r["y"] - n * 0.18))
    raw = im[
        y : round(r["bottom"] + n * 0.28),
        max(0, round(x - n * 0.83)) : round(x + n * 0.83),
    ]
    if raw.shape[1] < n * 1.55 or raw.shape[0] < 10:
        return
    a = cv2.resize(raw, (88, round(len(raw) * 52 / n)))
    ink = (a < 186).astype("uint8")
    _, lab, boxes, _ = cv2.connectedComponentsWithStats(ink)
    side = []
    for j, (u, v, b, h, size) in enumerate(boxes[1:].tolist(), 1):
        c = u + b / 2 - 44
        if h >= 38 and b <= 15 and c < -18:
            side.append((v, v + h, b))
            ink[lab == j] = 0

    base = 52
    raw = r["text"]
    parts = re.split("([一-鿿0-9A-Za-z〇])", raw)
    chars = parts[1::2]
    marks = parts[::2]
    L = len(chars)
    if L < 4 or not 0.64 * base < len(a) / L < 2.2 * base:
        return
    pr = ink[:, 25:63].sum(axis=1).astype(float)

    # Fit character centers on a two-pixel lattice. Reward dark interiors and clear cell boundaries.
    def total(a, b):
        s = np.r_[0, np.cumsum(pr)]
        return s[np.clip(b, 0, len(pr))] - s[np.clip(a, 0, len(pr))]

    pos = np.arange(12, len(a) - 9, 2)
    mass = total(pos - 20, pos + 21)
    cst = 6 * np.maximum(0, 1 - mass / 205) + 0.012 * (
        abs(total(pos - 19, pos) - total(pos, pos + 19)) ** 0.72
    )

    def edge(j):
        return total(j - 2, j + 3) / 19.0

    def boundaries(k):
        return np.minimum.reduce(
            [edge(k * (base // 2 + t) + pos) + abs(t) * 0.07 for t in (-4, -2, 0, 2, 4)]
        )

    cst += boundaries(-1) + boundaries(1)
    cst += (total(pos - 15, pos - 6) < 6) * 0.6 + (total(pos + 6, pos + 15) < 6) * 0.6
    # Permit space for punctuation and changes in type size.
    steps = np.arange(base // 2 - 5, base + 27)
    delta = 2 * steps
    trans = np.minimum.reduce(
        [
            ((delta - base) / 4.4) ** 2,
            0.8 + ((delta - base * 1.5) / 6) ** 2,
            1.6 + ((delta - base * 2) / 7) ** 2,
            2.2 + ((delta - base * 2.5) / 8) ** 2,
            3.3 + ((delta - base * 3) / 10) ** 2,
        ]
    )
    trans = np.minimum(
        trans,
        np.minimum(0.38 + ((delta - 63) / 4.5) ** 2, 1.25 + ((delta - 93) / 5) ** 2),
    )
    prev = np.maximum(0, np.arange(len(pos))[:, None] - steps)
    strength = np.maximum(0, pr - 3)
    integral = np.r_[0, np.cumsum(strength)]
    skip = (
        integral[np.maximum(0, pos - 27)][:, None]
        - integral[np.minimum(len(pr), pos[prev] + 28)]
    )
    cost = np.maximum(0, skip) / 27 + trans[None, :] + ((prev == 0) * 1000.0)
    single = (
        12 * (1 - np.minimum(1, total(pos - 6, pos + 7) / 76))
        + total(pos - 18, pos + 19) / 110
        + np.maximum(0, (total(pos - 18, pos + 19) - total(pos - 6, pos + 7))) / 10
    )
    # A corner bracket has one horizontal cross stroke and a distinct vertical tip.
    for u, v, b, h, size in boxes[1:].tolist():
        if (
            31 <= b <= 63
            and 10 <= h <= 23
            and 48 < size < 245
            and abs(u + b / 2 - 44) < 9
        ):
            mask = ink[v : v + h, u : u + b]
            if (
                mask.sum(1).max() > 0.65 * b
                and max(mask[:, :6].sum(0).max(), mask[:, -6:].sum(0).max()) > 0.69 * h
            ):
                single[abs(pos - v - h / 2) < 16] += 10
                cst[abs(pos - v - h / 2) < 16] += 7
    # Supplemental penalties for mistaken centers on small punctuation
    cst += np.maximum(0, 125 - mass) / 16
    v = (
        integral[np.maximum(0, pos - 28)] / 18
        + (single if chars[0] == "一" else cst)
        + np.maximum(0, pos - 61) * 0.18
    )
    bt = []
    for k in range(1, L):
        b = v[prev] + cost
        if marks[k] and marks[k] != " ":
            b[:, delta < 65] += 2
        if ")" in marks[k]:
            b[:, delta >= 93] -= 4
        if chars[k] in "二三":
            b[:, delta >= 70] -= 1
        idx = b.argmin(1)
        v = (single if chars[k] == "一" else cst) + b[np.arange(len(pos)), idx]
        bt.append(idx)
    last = np.argmin(
        v
        + (integral[-1] - integral[np.minimum(len(pr), pos + 28)]) / 18
        + np.maximum(0, len(a) - pos - 62) * 0.18
    )
    centers = [pos[last]]
    for b in bt[::-1]:
        last -= steps[b[last]]
        centers.append(pos[last])
    centers = centers[::-1]
    if min(centers) < 0 or len(set(centers)) != len(chars):
        return
    offsets = [m.start() for m in re.finditer("[一-鿿0-9A-Za-z〇]", raw)]
    spans = []
    for v, end, b in side:
        ix = [k for k, p in enumerate(centers) if v <= p <= end]
        if (
            not ix
            or abs(centers[ix[0]] - v - 25) > 14
            or abs(end - centers[ix[-1]] - 25) > 14
        ):
            continue
        if any(marks[k] for k in ix[1:]):
            continue
        tag = "u"
        if b >= 5:
            lines = a[v:end, :26] < 186
            xs = lines.argmax(axis=1)[lines.any(axis=1)]
            if (
                len(xs) > 30
                and np.std(np.diff(xs.astype(float))) > 0.31
                and np.ptp(xs) >= 2
            ):
                tag = "cite"
        spans.append((offsets[ix[0]], offsets[ix[-1]] + 1, tag))
    widths = []
    for p in centers:
        ix = np.flatnonzero(ink[max(p - 27, 0) : p + 28, 8:80].sum(axis=0) > 1)
        width = int(ix[-1] - ix[0] + 1) if len(ix) else 0
        widths.append(width)
    return offsets, widths, spans, centers


def annotate(rows, image):
    import numpy as np
    import cv2

    candidates = [
        r
        for r in rows
        if r["bottom"] - r["y"] > 4 * (r["right"] - r["x"])
        and len(re.findall("[一-鿿]", r["text"])) >= 6
    ]
    if len(candidates) < 3:
        return
    pitch = np.percentile(
        [(r["bottom"] - r["y"]) / len(r["text"]) for r in candidates], 20
    )
    if not 10 <= pitch <= 200:
        return
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    data = []
    for r in candidates:
        z = analyse(float(pitch), r, gray)
        if z:
            data.append((r, *z))
    widths = [v for r, offs, ww, spans, centers in data for v in ww if 25 < v < 70]
    if len(widths) < 20:
        return
    typical = float(np.percentile(widths, 42))
    for r, offs, ww, spans, centers in data:
        # Several consecutive wider glyphs signal main type in smaller commentary.
        # Exclude narrow punctuation, marginal rules and isolated wide glyphs.
        wide = "".join("1" if typical * 1.17 <= v < 69 else "0" for v in ww)
        # Use larger character pitch to bridge narrow glyphs within a run.
        flags = list(wide)
        for k, gap in enumerate(np.diff(centers)):
            if 58 <= gap <= 70 and offs[k + 1] == offs[k] + 1:
                flags[k] = flags[k + 1] = "1"
        # A slightly narrower penultimate glyph can interrupt an otherwise
        # continuous large run. Require a wide neighbour on either side.
        for k in range(1, len(ww) - 1):
            if (
                wide[k - 1 : k + 2] == "101"
                and ww[k] >= typical * 1.08
                and offs[k + 1] == offs[k - 1] + 2
            ):
                flags[k] = "1"
        for run in re.finditer("1{3,}(?:01{2,})*", "".join(flags)):
            i, j = run.span()
            if (
                j - i >= 4
                and wide[i:j].count("1") >= max(3, (j - i) * 0.45)
                and np.median(ww[i:j]) >= typical * 1.17
            ):
                spans.append((offs[i], offs[j - 1] + 1, "strong"))
        if spans:
            r["print_spans"] = spans
            r["print_source"] = r["text"]
