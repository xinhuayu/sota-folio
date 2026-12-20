"""Conservative OCR corrections using readings and evidence from this book only."""
from collections import Counter
import math

import pymupdf as fitz
import re

from .text import pdf_lines


def circled_marker(page, row, offset):
    """Look for an ink ring at the OCR position, never infer one from 注 alone."""
    text = row["text"]
    widths = [1 if ord(ch) > 255 else .55 for ch in text]
    cell = (row["right"] - row["x"]) / sum(widths)
    if not 4 <= cell <= 60:
        return False
    x = row["x"] + cell * (sum(widths[:offset]) + .5)
    y = (row["y"] + row["bottom"]) / 2
    scale = 32 / cell
    clip = fitz.Rect(x - cell*1.7, y - cell*1.3, x + cell*1.7, y + cell*1.3)
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, colorspace=fitz.csGRAY, alpha=False)
    pixels = pix.samples
    w, h = pix.width, pix.height
    # Compare ink on the circumference with the surrounding paper. Require
    # coverage in almost every direction so a square glyph does not qualify.
    directions = [(math.cos(i*math.pi/16), math.sin(i*math.pi/16)) for i in range(32)]
    for radius in range(13, 24):
        rays = [tuple(round(a*r) + w*round(b*r) for r in (radius-1, radius, radius+1, radius+4))
                for a, b in directions]
        for cy in range(max(radius+5, round(y*scale)-pix.y-10), min(h-radius-4, round(y*scale)-pix.y+11), 2):
            for cx in range(max(radius+5, round(x*scale)-pix.x-20), min(w-radius-4, round(x*scale)-pix.x+21), 2):
                center = cx + cy*w
                misses = 0
                for a,b,c,d in rays:
                    if pixels[center+d] - min(pixels[center+a], pixels[center+b], pixels[center+c]) < 40:
                        misses += 1
                        if misses > 4:
                            break
                else:
                    return True
    return False


def reviewed_lines(pages, profile, digest):
    """Replay explicit corrections only for an identical PDF and a unique OCR line."""
    if not isinstance(profile, dict) or profile.get("pdf_sha256") != digest:
        raise ValueError("Reviewed OCR corrections belong to a different PDF.")
    edits = profile.get("lines")
    if not isinstance(edits, list):
        raise ValueError("Expected a list of reviewed OCR lines.")
    pending, skipped = {}, []
    for edit in edits:
        if not isinstance(edit, dict):
            raise ValueError("Invalid OCR correction.")
        page, before, after = (edit.get(k) for k in ("page", "before", "after"))
        if (type(page) is not int or page < 1 or
                any(not isinstance(s, str) or not s.strip() or not s.isprintable()
                    or len(s) > 2048 for s in (before, after))):
            raise ValueError("A correction requires a PDF page and two nonempty lines.")
        hits = [row for row in pages.get(page, ()) if row["text"] == before]
        if len(hits) != 1:
            skipped.append(page)
            continue
        if (page, before) in pending:
            raise ValueError("Duplicate OCR correction.")
        pending[page, before] = hits[0], after
    for row, after in pending.values():
        row["text"] = after
    return {"applied": len(pending), "skipped_pages": sorted(set(skipped))}


def record_change(log, page, rule, before, after):
    if log is not None and before != after:
        log.append(dict(page=page, rule=rule, before=before, after=after))


def repeated_prose_fixes(pages, log=None):
    """Repair common shape confusions only in prose with strong book evidence."""
    pairs = {"自已": "自己", "间题": "问题"}
    counts = Counter()
    for rows in pages.values():
        for row in rows:
            for token in (*pairs, *pairs.values()):
                counts[token] += row["text"].count(token)
    eligible = {a: b for a, b in pairs.items() if counts[a]
                and counts[b] >= max(30, counts[a] * 20)}
    edits = Counter()
    for page, rows in pages.items():
        for row in rows:
            text = row["text"]
            if (not any(word in text for word in eligible)
                    or len(re.findall("[一-鿿]", text)) < 12):
                continue
            for before, after in eligible.items():
                # Exclude e.g. 自已经, a name followed by 已经, and
                # compound boundaries such as 时间题目.
                pattern = (r"(?<=[与把靠让对为给成映者达高是])自已(?=[的能密必])"
                           if before == "自已" else r"(?<=具体)间题|(?<=解决)间题|(?<=这个)间题")
                text, count = re.subn(pattern, after, text)
                if count:
                    edits[page] += count
            record_change(log, page, "Repeated wording", row["text"], text)
            row["text"] = text
    return dict(edits)


def resolve_lines(pages, log=None):
    # Count only phrases relevant to disputed characters. Do not let changes
    # in one line become evidence for a later edit.
    pending = []
    wanted = set()
    for page, rows in pages.items():
        for row in rows:
            text = row["text"]
            options = [s for s in row.pop("alternatives", ()) if len(s) == len(text)]
            if len(options) < 3:
                continue
            pending.append((page, row, options))
            for s in options:
                wanted.update(s[j:j+3] for j in range(len(s)-2))
    if not pending:
        return {}
    counts = Counter()
    for rows in pages.values():
        for row in rows:
            s = row["text"]
            counts.update(s[j:j+3] for j in range(len(s)-2) if s[j:j+3] in wanted)
    changes = Counter()
    for page, row, options in pending:
        text = row["text"]
        fixed = list(text)
        speaker = SPEAKER.match(text)
        for i, char in enumerate(text):
            if speaker and i < speaker.end():
                continue  # Only the dedicated name check may change attribution.
            votes = Counter(s[i] for s in options)
            if (len(votes) == 1 or not all("一" <= c <= "鿿" for c in votes)
                    or not "一" <= char <= "鿿"
                    or char in "零一二三四五六七八九十百千万亿"):
                continue
            # Strong agreement across the two models and the alternate crops.
            best, support = votes.most_common(1)[0]
            if support >= 3 and support > len(options)/2 and votes[char] <= 1:
                fixed[i] = best
            # Prefer an observed reading supported by repeated local phrases.
            scores = Counter()
            for s in options + [text]:
                score = max((counts[s[j:j+3]] for j in range(max(0, i-2), min(i+1, len(s)-2))), default=0)
                scores[s[i]] = max(scores[s[i]], score)
            leaders = scores.most_common(2)
            if leaders[0][1] >= 4 and leaders[1][1] <= 1:
                fixed[i] = leaders[0][0]
        candidate = "".join(fixed)
        if candidate != text:
            record_change(log, page, "OCR consensus", text, candidate)
            row["text"] = candidate
            changes[page] += 1
    return dict(changes)


SPEAKER = re.compile(r"^([\u3400-\u9fff]{2,3})[：:]")


def speaker_labels(doc, pages, cfg, uncertain=None):
    """Limit corrections to repeated dialogue labels on scanned pages."""
    scans = sorted(pages & cfg.get("_plain_pages", set()))
    if len(scans) < 6:
        return {}
    counts = Counter()
    locations = {}
    credits = [cfg.get("author") or ""]
    for p in scans:
        rows = cfg["_ocr_lines"].get(p)
        for r in rows if rows is not None else pdf_lines(doc[p-1]):
            text = r["text"].strip()
            if p <= 10 and len(text) <= 28 and re.search(r"著|编著|访谈|对谈|谈话", text):
                credits.append(re.sub(r"\s+", "", text))
            if m := SPEAKER.match(text):
                counts[m[1]] += 1
                locations.setdefault(m[1], set()).add(p)
    known = {name for name, n in counts.items() if n >= 10 and any(name in s for s in credits)}
    if len(known) < 2:
        return {}
    mapping = {}
    # Frequency alone cannot distinguish a guest from a recognition error.
    # Only normalize the rare look-alike in this direction. Even visually
    # similar common given names can belong to different people.
    for name in sorted(known):
        variants = [v for v in counts if v[:-1] == name[:-1]]
        if len(variants) < 4 or len(set(variants) & known) != 1:
            continue
        for v in variants:
            if any(v in credit for credit in credits) or counts[v] > counts[name] * .15:
                continue
            if (v[-1], name[-1]) == ("眀", "明"):
                mapping[v] = name
            elif uncertain is not None:
                uncertain[v] = sorted(locations[v])
    return mapping


def doubtful_wraps(pages, *, repairs=None):
    """Flag doubtful joins. Repair only corroborated OCR confusions when requested."""
    # A matching three-character context on both sides is rare. Require the
    # alternate four-character phrase to recur, and only inspect aligned prose.
    windows = []
    for n, rows in pages.items():
        for a, b in zip(rows, rows[1:]):
            size = a.get("size", 0)
            if (not size or not -.4*size <= b["y"]-a["bottom"] <= 1.6*size
                    or abs(a["x"]-b["x"]) > 2.5*size
                    or min(len(a["text"]), len(b["text"])) < 10):
                continue
            for k in (3, 4):
                word = a["text"][-k:] + b["text"][:7-k]
                if re.fullmatch("[一-鿿]{7}", word):
                    windows.append((n, word, a, b, k))
    if not windows:
        return {}
    contexts = {word[:3]+word[4:] for _, word, *_ in windows}
    fragments = {piece for key in contexts for piece in (key[:3], key[3:])}
    candidates = {}
    counts = Counter()
    for rows in pages.values():
        for row in rows:
            text = row["text"]
            for j in range(len(text)-6):
                word = text[j:j+7]
                key = word[:3]+word[4:]
                if key in contexts:
                    candidates.setdefault(key, set()).add(word)
            counts.update(text[j:j+4] for j in range(len(text)-3)
                          if text[j:j+3] in fragments or text[j+1:j+4] in fragments)
    flagged = {}
    for n, word, a, b, k in windows:
        others = candidates.get(word[:3]+word[4:], ())
        if len(others) != 1 or word in others:
            continue
        other = next(iter(others))
        if (re.fullmatch("[一-鿿]{7}", other)
                and max(counts[other[:4]], counts[other[3:]]) >= 6
                and counts[word[:4]] + counts[word[3:]] <= 1):
            # Require both a known misreading and an independent, frequent
            # four-character phrase. Do not generalize to arbitrary synonyms.
            if (repairs is not None and (word[3:5], other[3:5]) in {
                    ("军决", "解决"), ("间题", "问题"), ("坏境", "环境")}
                    and counts[other[3:]] >= 30 and counts[word[3:]] == int(k == 3)
                    and a["text"][-k:] + b["text"][:7-k] == word):
                if k == 4:
                    a["text"] = a["text"][:-1] + other[3]
                else:
                    b["text"] = other[3] + b["text"][1:]
                repairs.setdefault(n, []).append((word, other))
            else:
                flagged.setdefault(n, []).append(word)
    return flagged
