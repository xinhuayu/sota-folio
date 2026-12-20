"""Reconstruct Chinese navigation from printed contents and corroborated body titles."""
from collections import Counter, defaultdict
import re

from .text import pdf_lines

_LEADERS = r"[.…·⋯•。．_/／]+"
_PART = re.compile(r"^第[一二三四五六七八九十百零〇两\d]+[章节節篇编編]")
_GROUP = re.compile(r"^([\u3400-\u9fff]{2,15})\s*(?:19|20)\d\d[.年/]\d{1,2}月?$")


def grouped(rows):
    """Read a printed line in x order, even when a folio was detected first."""
    groups = []
    for row in sorted(rows, key=lambda r: r["y"]):
        if not groups or row["y"] - groups[-1][0]["y"] > row["size"] * .55:
            groups.append([])
        groups[-1].append(row)
    for group in groups:
        yield " ".join(r["text"].strip() for r in sorted(group, key=lambda r: r["x"])).strip()


def printed_rows(doc, cfg, pages, key):
    entries, contents = [], []
    pending = group = ""
    for n in sorted(pages)[:40]:
        if contents and n != contents[-1] + 1:
            break
        raw = cfg.get("_ocr_lines", {}).get(n)
        rows = list(grouped(raw if raw else pdf_lines(doc[n-1])))
        if not contents and not any(key(t) in {"目录", "目錄"} for t in rows[:5]):
            continue
        local = []
        for text in rows:
            if label := _GROUP.fullmatch(text):
                group = label[1]
                continue
            if text in ("附录", "附錄"):
                pending = text
                continue
            m = re.fullmatch(r"(.+?)(?:\s*" + _LEADERS + r"\s*|\s+)(\d{1,4}|I|Ⅰ)", text)
            if not m or not re.search(r"[\u3400-\u9fff]", m[1]):
                continue
            title = re.sub(r"[\s.…·⋯•。．]+$", "", m[1])
            title = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", title)
            if not 1 < len(key(title)) <= 45 or "。" in title:
                continue
            folio = int(m[2]) if m[2].isdigit() else None
            local.append((pending + title, folio, group))
            pending = group = ""
        if len(local) < 3:
            break
        contents.append(n)
        entries.extend(local)
    return entries, contents


def body_candidates(rows, height, key):
    for k, row in enumerate(rows):
        if row["y"] < .08 * height or not key(row["text"]):
            continue
        text = ""
        for part in rows[k:k+3]:
            text += part["text"]
            if len(text) > 56:
                break
            if text and key(part["text"]):
                yield key(text), text


def restored_glyph(box, rows, headings):
    """A restored two-character heading can leave its second glyph as a crop."""
    if not rows:
        return False
    row = rows[0]
    size = row["bottom"] - row["y"]
    return (any(h.get("match") == row["text"] == h["title"][:1]
                and h["title"] in {"绪论", "緒論", "引言", "前言"} for h in headings)
            and .45*size <= box.width <= 1.5*size and .55*size <= box.height <= 1.5*size
            and abs(box.y0-row["y"]) <= .35*size
            and -.2*size <= box.x0-row["right"] <= 2.5*size)


def recover(doc, cfg, pages, lines, key, warnings):
    entries, toc = printed_rows(doc, cfg, pages, key)
    if len(entries) < 6 or len({n for _, n, _ in entries}) < 5:
        return []
    # Learn offsets separately for successive parts. Blank versos and
    # unnumbered divider pages can change the offset inside a single book.
    wanted = {key(t) for t, _, _ in entries}
    hits, nearby, openings = defaultdict(list), {}, {}
    folios = defaultdict(set)
    for p in sorted(pages):
        if p in toc:
            continue
        page = doc[p-1]
        raw = cfg.get("_ocr_lines", {}).get(p)
        for r in raw if raw else pdf_lines(page):
            if r["y"] > page.rect.height * .84 and re.fullmatch(r"\s*\d{1,4}\s*", r["text"]):
                folios[int(r["text"])].add(p)
        rows = lines(page, cfg)
        openings[p] = [r["text"] for r in rows[:5]]
        nearby[p] = []
        for label, actual in body_candidates(rows, doc[p-1].rect.height, key):
            if label in wanted:
                hits[label].append((p, actual))
            if len(label) <= 46:
                nearby[p].append((label, actual))
    votes = Counter()
    for title, number, _ in entries:
        if number:
            votes.update({p-number for p, _ in hits[key(title)]
                          if p > toc[-1] and 0 <= p-number <= toc[-1]+12})
    if not votes or votes.most_common(1)[0][1] < 3:
        return []
    offsets = {off for off, count in votes.items() if count >= 3}
    results, missing = [], []
    last = 0
    depth = 0
    exact = 0
    for index, (title, number, group) in enumerate(entries):
        label = key(title)
        expected = {number+off for off in offsets} if number else set()
        # Printed folios resolve changes of offset at a part boundary.
        if number and len(folios[number]) == 1:
            physical = next(iter(folios[number]))
            if toc[-1] < physical and 0 <= physical-number <= toc[-1]+12:
                expected = {physical}
        choices = [(p, text) for p, text in hits[label] if p >= last and
                   ((not number and p < toc[0]) or
                    (number and p > toc[-1] and p in expected))]
        # OCR often turns the Roman folio I into 1. A uniquely matching
        # preface before the contents is stronger evidence than that digit.
        if not choices and number == 1 and title.startswith(("代序", "序言", "前言", "自序")):
            choices = [(p, text) for p, text in hits[label] if last <= p < toc[0]]
        choices = list(dict.fromkeys(choices))
        if len(choices) == 1:
            p, match = choices[0]
            exact += 1
        else:
            if not number or choices:
                missing.append(title)
                continue
            # Permit one OCR character difference only on a page supported
            # by other exact matches. Never consume an ordinary body sentence.
            options = []
            for p in expected:
                if p < last or p <= toc[-1]:
                    continue
                # Margin cleanup may have removed the printed folio. The
                # next entry can corroborate it only at a unique body hit.
                sibling = entries[index+1] if index+1 < len(entries) else None
                corroborated = (sibling and sibling[1] == number
                                and len(key(sibling[0])) >= 4
                                and [page for page, _ in hits[key(sibling[0])]] == [p])
                for candidate, text in nearby.get(p, ()):
                    truncated = (label in {"绪论", "緒論", "引言", "前言"} and candidate == label[0]
                                 and openings[p][:1] == [text]
                                 and (p in folios[number] or corroborated))
                    dash = len(label) >= 6 and len(candidate) == len(label)+1 and any(
                        c == "一" and candidate[:j]+candidate[j+1:] == label for j, c in enumerate(candidate))
                    typo = (len(label) >= 5 and len(label) == len(candidate)
                            and sum(a != b for a, b in zip(label, candidate)) == 1)
                    if ((truncated or dash or typo)
                            and not re.search(r"[。；，]", text)
                            and (not _PART.match(label) or candidate.startswith(_PART.match(label)[0]))):
                        options.append((p, text))
            if len(options) != 1:
                missing.append(title)
                continue
            p, match = options[0]
        if group:
            # A dated group label needs an actual divider, not an arbitrary
            # preceding page that might still belong to the previous chapter.
            before = openings.get(p-1, [])
            if p-1 > last and (group in before or
                    {"author", "review"} <= {s.strip().lower() for s in before}):
                results.append(dict(title=group, page=p-1, level=1, group=True))
                depth = 1
        if re.match(r"^(附[录錄]|尾声|尾聲|后记|後記|索引|主要参考|参考文献)", title):
            depth = 0
        level = 1 + depth
        if re.match(r"^第.+?[节節]|^[一二三四五六七八九十]+、|^练习$", title):
            level = 2
        elif re.match(r"^[（(][一二三四五六七八九十]+[）)]", title):
            level = 3
        if results and results[-1]["page"] == p and key(results[-1]["title"]) == label:
            continue
        if label.startswith(("第", "前言", "代序", "附录")):
            title = re.sub(r"^(第[一二三四五六七八九十百零〇两\d]+[章节節篇编編]|前言|代序|附录)(?=\S)", r"\1 ", title)
        results.append(dict(title=title, match=match, page=p, level=level))
        last = p
    if exact < max(5, len(entries)*.6):
        return []
    for p in sorted(pages):
        if p >= toc[0]:
            break
        start = openings.get(p, [])
        if start and key(start[0]) in {"序", "前言", "内容提要", "内容简介"} and not any(h["page"] == p for h in results):
            results.append(dict(title=start[0], page=p, level=1))
    results.append(dict(title="目录", page=toc[0], level=1))
    if missing:
        warnings.append("Unconfirmed printed contents entries: " + " / ".join(missing[:12]))
    cfg["_heading_source"] = "matched_printed_contents"
    return sorted(results, key=lambda h: h["page"])
