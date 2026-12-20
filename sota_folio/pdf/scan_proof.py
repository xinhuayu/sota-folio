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


def reviewed_fragments(crops, profile):
    """Apply only exact, small, uncaptioned crop matches after reviewed_lines verifies the PDF."""
    requested = profile.get("omit_fragments", [])
    if not isinstance(requested, list):
        raise ValueError("Expected a list of reviewed fragments.")
    removed, unmatched = [], []
    for item in requested:
        if (not isinstance(item, dict) or type(item.get("page")) is not int or item["page"] < 1
                or not isinstance(item.get("box"), list) or len(item["box"]) != 4
                or not all(type(n) in (int, float) and math.isfinite(n) for n in item["box"])):
            raise ValueError("Expected a physical page and four coordinates per fragment.")
        page, box = item["page"], fitz.Rect(item["box"])
        boxes = crops.get(page, [])
        if box.is_empty or box.get_area() > 3000 or boxes.count(box) != 1:
            unmatched.append(page)
            continue
        boxes.remove(box)
        removed.append(page)
    return removed, sorted(set(unmatched))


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

def hidden_scan(page):
    """Only treat a PDF text layer as OCR when all its text is invisible."""
    spans = page.get_texttrace()
    return bool(spans) and all(s["type"] == 3 for s in spans)


def faint_fragments(page, rows):
    """Keep the scan as a picture when faint show-through produces word salad."""
    if (len(rows) < 20 or sum(len(r["text"]) < 14 for r in rows) < .70 * len(rows)
            or sum(bool(re.search(r"\d{2,}", r["text"])) for r in rows) > len(rows) * .08
            or any(re.search(r"[^\x00-\x7F]{4,}", r["text"]) for r in rows)
            or sum(len(re.findall(r"[A-Za-z]{3,}", r["text"])) >= 5 for r in rows) > len(rows)*.08
            or not hidden_scan(page)):
        return False
    scale = min(1, 900 / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False)
    from PIL import Image
    hist = Image.frombytes("L", (pix.width, pix.height), pix.samples).histogram()
    return sum(hist[:165]) < max(4, pix.width * pix.height // 20000)


def clean_prose(rows, width, number, log):
    """Repair English scan debris only within a well-established prose column."""
    from statistics import median
    if not all(all(k in r for k in ("x", "right", "bottom", "y", "size")) for r in rows):
        return rows
    body = [r for r in rows if r["right"] - r["x"] > .65 * width
            and len(re.findall(r"\b[a-zA-Z]{2,}\b", r["text"])) >= 6]
    if len(body) < 5:
        return rows
    left, right, size = (median(r[k] for r in body) for k in ("x", "right", "size"))
    if size <= 0:
        return rows
    # Clusters below a completed paragraph, made up of broken strokes rather
    # than lines. Leave numbers, footnotes and coherent short phrases alone.
    end = max(r["bottom"] for r in body)
    tail = [r for r in rows if r["y"] > end + size and not r["text"].isdigit()]
    debris = set()
    if (len(tail) >= 18
            and not any(re.search(r"\d{2,}", a["text"]) for a in tail)
            and max(r["y"] for r in tail) - end < 12*size
            and sum(len(r["text"]) <= 3 for r in tail) >= len(tail)*.55
            and sum(bool(re.search(r"[\\|{}<>~]", r["text"])) for r in tail) >= 3
            and all(re.fullmatch(r"[a-zA-Z .,;'%(){}<>~|\\\x22—0-9]+", r["text"])
                    and len(r["text"]) < 36 and not re.search(r"\b[a-z]{3,} [a-z]{3,} [a-z]{3,}\b|[.!?]$", r["text"])
                    for r in tail)):
        debris.update(map(id, tail))
    out = []
    for i, r in enumerate(rows):
        t = original = r["text"]
        outside = r["right"] <= left or r["x"] >= right
        if id(r) in debris or (outside and re.fullmatch(r"[\\|~_{}<>°]{1,4}", t)):
            t = ""
        elif len(re.findall(r"[a-zA-Z]{2,}", t)) >= 4 and not re.search(r"[=@#^]|://", t):
            # An OCR C for '(' needs a matching ')' in the same sentence.
            following = " ".join(a["text"] for a in rows[i+1:i+3])
            for m in reversed(list(re.finditer(r"(?<!\S)C(?=(?:which|if|and|in|or|If)\b)", t))):
                context = t[m.end():] + " " + following
                if re.match(r"[^().!?]{1,165}\)", context) and "(" not in t[:m.start()]:
                    t = t[:m.start()] + "(" + t[m.end():]
            if re.match(r"C (?:Among|After|Before|When|While|The|This|These|During|In) ", t):
                # A pen bracket beside a new paragraph. Require a handwritten
                # closing mark and a separate margin stroke on the same page.
                if (out and re.search(r"[.!?] +\)$", out[-1]["text"])
                        and any(a["x"] >= right and re.fullmatch(r"[\\|<>~]+", a["text"]) for a in rows)):
                    t = t[2:]
            t = re.sub(r"\b(\d+)o{1,2}(?= (?:per cent\b|million\b|tons\b))",
                       lambda m: m[0].replace("o", "0"), t)
            t = re.sub(r"(?<=\bfrom)_(?=[a-z]{3,}\b)|(?<=\bto)_(?=[a-z]{3,}\b)", " ", t)
            t = re.sub(r"(?<=[a-z])\.\\(?=[A-Z][a-z])", ". ", t)
            t = re.sub(r"(?<=[a-z]) \|$", "", t)
        if t != original:
            record_change(log, number, "Scan annotation", original, t)
        if t:
            out.append(r if t == original else dict(r, text=t))
    return out

def repair_scan_folios(pages, doc, log):
    """Recognize short corrupt folios from consecutive numbers on nearby leaves."""
    from statistics import median
    anchors = {}
    for p, rows in pages.items():
        height = doc[p-1].rect.height
        for r in rows:
            if r["y"] > .84*height and re.fullmatch(r"[0-9]{1,4}", r["text"]):
                anchors[p] = (p-int(r["text"]), r)
    for p, rows in pages.items():
        if p in anchors or len(rows) < 6:
            continue
        nearby = [anchors[n] for n in range(p-12, p+13, 2) if n in anchors]
        if len(nearby) < 4:
            continue
        offset, count = Counter(v for v, _ in nearby).most_common(1)[0]
        if count < max(4, .75*len(nearby)) or p <= offset:
            continue
        peers = [r for v, r in nearby if v == offset]
        x, y, size = (median(r[k] for r in peers) for k in ("x", "y", "size"))
        last = max(rows, key=lambda r: r["y"])
        t = last["text"]
        digits = t.translate(str.maketrans("Iil!oOgGrt°", "11110099110"))
        expected = str(p-offset)
        if (digits != expected and not (len(digits) == len(expected)+1
                                        and digits.replace("11", "1", 1) == expected)):
            continue
        if (not 1 <= len(t) <= 5
                or abs(last["x"]-x) > size*1.6 or abs(last["y"]-y) > size*2
                or last["y"] < .84*doc[p-1].rect.height
                or last["right"]-last["x"] > 3*size
                or any(r is not last and r["bottom"] > last["y"]-.5*size for r in rows)):
            continue
        record_change(log, p, "Scan folio", t, "")
        pages[p] = [r for r in rows if r is not last]
