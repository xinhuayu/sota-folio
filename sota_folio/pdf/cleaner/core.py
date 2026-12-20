"""Find, preview, remove and check repeated text and images, and whiten paper."""
from __future__ import annotations

from sota_folio.cancellation import checkpoint
from sota_folio.files import staged_book
import io
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
import pikepdf
import pymupdf

from .background import STRENGTHS, clean_page
from .content import scan, without

SUFFIX = "_no-watermark"
PAPER_SUFFIX = "_white-background"  # when only the background was cleaned
WORDS = re.compile(
    r"\bdraft\b|confidential|\bsample\b|specimen|do not (copy|distribute)|watermark|download|"
    r"\bpreview\b|evaluation|unregistered|水印|小红书|机密|草稿", re.I)
LINK = re.compile(r"https?:|www\.|\w@\w|\w\.(com|net|org|top|cn|io|info|cc|me|xyz)\b", re.I)


class WatermarkError(Exception):
    """A problem the user can act on."""


@dataclass
class Candidate:
    """Text or an image drawn at the same place on many pages."""

    id: int
    kind: str  # "text", "image" or "graphic"
    text: str  # the text itself, or a description of the image
    pages: list[int]  # 1-based
    boxes: list[tuple]  # where it is on pages[0], in points
    hints: list[str]  # why it may be a watermark
    keys: set = field(repr=False, default_factory=set)
    chars: dict = field(repr=False, default_factory=dict)  # key -> letters it draws
    signature: tuple = field(repr=False, default=())  # same item in another file

    @property
    def likely(self) -> bool:
        return "tagged as watermark" in self.hints or len(self.hints) >= 2

    @property
    def named(self) -> bool:
        """The words themselves say it is a mark. A web address alone is often a journal footer."""
        return self.kind == "text" and "typical wording" in self.hints

    @property
    def label(self) -> str:
        text = self.text if len(self.text) <= 70 else self.text[:67] + "..."
        return f'"{text}"' if self.kind == "text" else text


@dataclass
class Report:
    output: Path
    removed: list[Candidate]
    removed_pages: list[int] = field(default_factory=list)
    retained_pages: list[int] = field(default_factory=list)
    pages_changed_outside: list[int] = field(default_factory=list)
    pages_text_changed: list[int] = field(default_factory=list)
    pages_remaining: list[int] = field(default_factory=list)  # a chosen image is still there
    pages_whitened: list[int] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    @property
    def problems(self) -> str:
        found = (("something else changed", self.pages_changed_outside),
                 ("other text changed", self.pages_text_changed),
                 ("the item is still there", self.pages_remaining))
        return "; ".join(f"{what} on pages {pages}" for what, pages in found if pages)


@dataclass
class _Char:
    c: str
    origin: tuple
    bbox: tuple
    size: float
    color: int
    alpha: int
    angle: int
    space: bool  # preceded by a space or line break


def _open(path):
    path = Path(path)
    if not path.is_file():
        raise WatermarkError(f"file not found: {path}")
    try:
        view = pymupdf.open(path)
    except Exception as exc:
        raise WatermarkError(f"cannot open {path}: {exc}") from exc
    if not view.is_pdf:
        view.close()
        raise WatermarkError(f"not a PDF: {path}")
    if view.needs_pass or (view.metadata or {}).get("encryption"):
        view.close()
        raise WatermarkError("encrypted or restricted PDFs are not supported")
    if view.get_sigflags() > 0:
        view.close()
        raise WatermarkError("Signed PDFs are left unchanged")
    try:
        return view, pikepdf.open(path)
    except Exception as exc:
        view.close()
        raise WatermarkError(f"cannot open {path}: {exc}") from exc


def _chars(page) -> list[_Char]:
    out = []
    for block in page.get_text("rawdict", flags=pymupdf.TEXT_PRESERVE_LIGATURES)["blocks"]:
        for line in block.get("lines", []):
            angle = round(math.degrees(math.atan2(-line["dir"][1], line["dir"][0])))
            space = True
            for span in line["spans"]:
                for ch in span["chars"]:
                    if ch["c"].isspace():
                        space = True
                        continue
                    out.append(_Char(ch["c"], tuple(round(v, 1) for v in ch["origin"]),
                                     ch["bbox"], span["size"], span["color"],
                                     span.get("alpha", 255), angle, space))
                    space = False
    return out


def _missing(before, after) -> list[_Char]:
    left = Counter((c.c, c.origin) for c in after)
    gone = []
    for c in before:
        if left[(c.c, c.origin)]:
            left[(c.c, c.origin)] -= 1
        else:
            gone.append(c)
    return gone


class _Trial:
    """Delete units from one page in memory to see exactly which text disappears."""

    def __init__(self, view, pdf, pno, memo):
        self.view, self.pno = view, pno
        self.instrs, self.units = scan(pdf.pages[pno], memo)
        self.before = _chars(view[pno])

    def gone(self, keys) -> list[_Char]:
        xref = self.view[self.pno].xref
        old = self.view.xref_get_key(xref, "Contents")[1]
        new = self.view.get_new_xref()
        self.view.update_object(new, "<<>>")
        self.view.update_stream(new, without(self.instrs, self.units, keys))
        self.view.xref_set_key(xref, "Contents", f"{new} 0 R")
        try:
            return _missing(self.before, _chars(self.view[self.pno]))
        finally:
            self.view.xref_set_key(xref, "Contents", old)


def _text(chars) -> str:
    return "".join((" " if c.space else "") + c.c for c in chars).strip()


def _text_hints(chars, text) -> list[str]:
    first = chars[0]
    hints = []
    if first.angle % 360:
        hints.append("rotated")
    if first.alpha < 230:
        hints.append("transparent")
    if min((first.color >> s) & 255 for s in (16, 8, 0)) >= 150:
        hints.append("pale colour")
    if first.size >= 30:
        hints.append("large")
    if WORDS.search(text):
        hints.append("typical wording")
    if LINK.search(text):
        hints.append("link or address")
    return hints


def _view_box(page, box) -> tuple:
    """PDF coordinates to PyMuPDF's unrotated page coordinates."""
    r = (pymupdf.Rect(box) * page.transformation_matrix).normalize()
    return tuple(r)


def _find(view, pdf, min_share) -> list[Candidate]:
    memo = {}
    pages_of, tagged, untagged = defaultdict(list), set(), set()
    spread, members = defaultdict(set), defaultdict(set)  # group of like units -> pages, keys
    for pno, page in enumerate(pdf.pages):
        checkpoint()
        # A 1 x 1 image is a blank left by an earlier cleaning, not a mark.
        units = [u for u in scan(page, memo)[1]
                 if u.key[0] != "image" or u.info["size"] != (1, 1)]
        for key in dict.fromkeys(u.key for u in units):
            pages_of[key].append(pno)
        tagged.update(u.key for u in units if u.tagged)
        untagged.update(u.key for u in units if not u.tagged)
        for u in units:
            # Text must also keep its size, direction and distance from some corner.
            groups = [u.key[:6] + a for a in u.anchors] if u.key[0] == "text" else [u.key[:2]]
            for group in groups:
                spread[group].add(pno)
                members[group].add(u.key)
    need = max(2, min_share * len(pdf.pages))
    # An identical image is the same item wherever it is, and a few pages are enough.
    need_image = min(need, max(3, 0.05 * len(pdf.pages)))
    wanted = set(tagged)
    for group, pages in spread.items():
        if len(pages) >= (need_image if group[0] == "image" else need):
            wanted |= members[group]
    by_page = defaultdict(list)
    for key, pages in pages_of.items():
        if key in wanted:
            by_page[pages[0]].append(key)

    merged = {}

    def add(kind, text, signature, group, boxes, hints, chars=()):
        # The same item at another place (tiles, left/right pages) is listed once.
        pages = sorted({p + 1 for k in group for p in pages_of[k]})
        cand = merged.get(signature)
        if cand is None:
            if set(group) <= tagged and not untagged.intersection(group):
                hints = ["tagged as watermark"] + hints
            cand = merged[signature] = Candidate(0, kind, text, pages, [], hints, signature=signature)
        # A reused logo or phrase can be marked in one place but genuine elsewhere.
        if "tagged as watermark" in cand.hints and (untagged.intersection(group) or not set(group) <= tagged):
            cand.hints.remove("tagged as watermark")
        if pages[0] == cand.pages[0]:
            cand.boxes += boxes
        cand.pages = sorted({*cand.pages, *pages})
        cand.keys.update(group)
        cand.chars[group[0]] = Counter(c.c for c in chars)

    for pno, keys in sorted(by_page.items()):
        checkpoint()
        trial = _Trial(view, pdf, pno, memo)
        page = view[pno]
        groups = []  # join pieces of one line that were drawn separately
        for key in keys:
            checkpoint()
            mine = [u for u in trial.units if u.key == key]
            boxes = [_view_box(page, u.box) for u in mine if u.box]
            if key[0] == "image":
                w, h = mine[0].info["size"]
                hints = ["transparent"] if mine[0].info["mask"] else []
                if trial.units[-1].key == key:
                    hints.append("drawn last, on top")
                add("image", f"image, {w} x {h} pixels", key[:2], [key], boxes, hints)
                continue
            gone = trial.gone({key})
            if not gone:
                if key[0] == "form":
                    hints = ["drawn last, on top"] if trial.units[-1].key == key else []
                    add("graphic", "graphic without text", key[:2], [key], boxes, hints)
                continue
            if groups:
                last_keys, last = groups[-1]
                a, b = last[-1], gone[0]
                if (pages_of[last_keys[-1]] == pages_of[key] and a.angle == b.angle
                        and abs(a.size - b.size) < 0.1 and a.color == b.color
                        and math.dist(a.origin, b.origin) <= 3 * a.size):
                    groups[-1] = (last_keys + [key], gone)
                    continue
            groups.append(([key], gone))
        for group, gone in groups:
            if len(group) > 1:
                gone = trial.gone(set(group))
            text = _text(gone)
            xs0, ys0, xs1, ys1 = zip(*(c.bbox for c in gone))
            box = (min(xs0), min(ys0), max(xs1), max(ys1))
            add("text", text, ("text", text, round(gone[0].size), gone[0].angle, gone[0].color, gone[0].alpha, round(gone[0].size, 1)),
                group, [box], _text_hints(gone, text), gone)

    # A drawing key omits ink colour, opacity and font encoding. A trial on
    # the first page alone cannot authorize deleting every matching run.
    from ..preprocess import automatic_candidate
    for candidate in merged.values():
        if candidate.kind != "text" or not automatic_candidate(candidate):
            continue
        appearance = None
        for number in candidate.pages:
            checkpoint()
            removed = _Trial(view, pdf, number - 1, memo).gone(candidate.keys)
            styles = {(ch.color, ch.alpha, ch.angle, round(ch.size, 1)) for ch in removed}
            if (len(styles) != 1 or _text(removed) != candidate.text
                    or (appearance is not None and appearance != styles)):
                candidate.hints.append("mixed appearance")
                break
            appearance = styles

    found = sorted(merged.values(), key=lambda c: (-c.likely, -len(c.hints), -len(c.pages), c.text))
    for n, cand in enumerate(found, 1):
        cand.id = n
    return found


def find_watermarks(path, min_share: float = 0.3, first=None, also=()) -> list[Candidate]:
    """List text and images repeated at one place on at least ``min_share`` of pages.

    Likely watermarks come first. Running headers, footers and logos are listed too.
    ``first`` looks at that many opening pages only. ``also`` = (signatures, opening pages)
    adds marks chosen from a look at the opening pages that are too rare in the whole file.
    """
    view, pdf = _open(path)
    with view, pdf:
        if first and len(pdf.pages) > first:
            del pdf.pages[first:]       # in memory only
        found = _find(view, pdf, min_share)
        if also:
            signatures, opening = also
            missing = set(signatures) - {c.signature for c in found}
            if missing:
                memo, drawn = {}, defaultdict(set)
                for number, page in enumerate(pdf.pages, 1):
                    checkpoint()
                    for unit in scan(page, memo)[1]:
                        drawn[unit.key].add(number)
                del pdf.pages[opening:]
                for cand in _find(view, pdf, min_share):
                    if cand.signature in missing:
                        cand.keys |= {key for key in drawn if key[:2] == cand.signature}
                        cand.pages = sorted(set().union(*(drawn[key] for key in cand.keys)))
                        found.append(cand)
        return found


def _apply(view, pdf, keys, background, progress=None, exclude=()):
    """Edit ``pdf`` in place; return each page's removed units and the whitened pages."""
    memo, done, hits, whitened = {}, {}, {}, []
    for pno, page in enumerate(pdf.pages):
        checkpoint()
        if pno + 1 in exclude:
            hits[pno] = []
            continue
        instrs, units = scan(page, memo)
        # Operator keys alone cannot distinguish a pale overlay from real
        # text printed in the same place. Check manual choices in previews too.
        local = {u.key for u in units if u.key in keys}
        trial = None
        for candidate in {id(keys[k]): keys[k] for k in local}.values():
            if candidate.kind != "text":
                continue
            trial = trial or _Trial(view, pdf, pno, memo)
            gone = trial.gone(candidate.keys)
            styles = {(ch.angle, ch.color, ch.alpha, round(ch.size, 1)) for ch in gone}
            if _text(gone) != candidate.text or styles != {candidate.signature[3:]}:
                local.difference_update(candidate.keys)
                keys.retained.add(pno + 1)
        hits[pno] = [u for u in units if u.key in local]
        if hits[pno]:
            page.obj.Contents = pdf.make_stream(without(instrs, units, local))
        if background and clean_page(view, page, units, background, done):
            whitened.append(pno + 1)
        if progress:
            progress("cleaning", pno + 1, len(pdf.pages))
    return hits, whitened


class _Selection(dict):
    def __init__(self, chosen):
        super().__init__((key, c) for c in chosen for key in c.keys)
        self.retained = set()


def preview(path, page: int, width: int, height: int, candidate=None, result=None):
    """Render one page (1-based) to fit.

    ``candidate`` is boxed if it is on the page. ``result`` = (chosen, background)
    shows the page as it would be saved. Returns PNG bytes, boxes and page count.
    """
    view, pdf = _open(path)
    with view, pdf:
        count, pno, boxes = len(view), page - 1, []
        if candidate is not None:
            trial = _Trial(view, pdf, pno, {})
            boxes = [_view_box(view[pno], u.box) for u in trial.units
                     if u.key in candidate.keys and u.box]
            if candidate.kind == "text":
                gone = trial.gone(candidate.keys)
                boxes = candidate.boxes if page == candidate.pages[0] else [c.bbox for c in gone]
        if result is None:
            png, zoom, rotation = _render(view[pno], width, height)
        else:
            chosen, background = result
            with pikepdf.new() as one:
                one.pages.append(pdf.pages[pno])
                data = io.BytesIO()
                one.save(data, compress_streams=False)   # the same bytes keep the same key
            with pymupdf.open("pdf", data.getvalue()) as single, \
                    pikepdf.open(io.BytesIO(data.getvalue())) as edit:
                _apply(single, edit, _Selection(chosen), background)
                data = io.BytesIO()
                edit.save(data)
            with pymupdf.open("pdf", data.getvalue()) as single:
                png, zoom, rotation = _render(single[0], width, height)
    return png, [tuple(pymupdf.Rect(b) * rotation * zoom) for b in boxes], count


def mark_preview(path, candidate, page: int, size: int = 1700):
    """One page for a quick look: (page picture, boxes, the same page without the mark, page count)."""
    if candidate.kind != "text":
        # The opening pages may not show every place where the same picture is drawn.
        with pikepdf.open(path) as pdf:
            here = {u.key for u in scan(pdf.pages[page - 1], {})[1] if u.key[:2] == candidate.signature}
        candidate = replace(candidate, keys=candidate.keys | here)
    before, boxes, count = preview(path, page, size, size, candidate)
    after = preview(path, page, size, size, result=([candidate], None))[0] if boxes else None
    return before, boxes, after, count


def _render(page, width, height):
    zoom = min(width / page.rect.width, height / page.rect.height)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    return pix.tobytes("png"), zoom, pymupdf.Matrix(page.rotation_matrix)


def _pixels(page):
    scale = min(1, 2200 / max(1, page.rect.width, page.rect.height))
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
    arr = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.stride)
    return arr[:, : pix.w * pix.n].reshape(pix.h, pix.w, pix.n).astype(np.int16), pix


def _destinations(page):
    return [(link.get("kind"), link.get("page"), link.get("uri"), link.get("to"))
            for link in page.get_links()]


def _check(src, out, report, hits, progress=None) -> None:
    letters = {}
    for cand in report.removed:
        letters.update(cand.chars)
    if src.get_toc() != out.get_toc():
        raise WatermarkError("PDF bookmarks changed")
    if len(src) != len(out):
        raise WatermarkError("Page count changed")
    for pno in range(len(src)):
        checkpoint()
        a, b = src[pno], out[pno]
        if a.rect != b.rect or a.rotation != b.rotation or _destinations(a) != _destinations(b):
            report.pages_changed_outside.append(pno + 1)
            continue
        before, after = _chars(a), _chars(b)
        gone = _missing(before, after)
        expected = sum((letters.get(u.key, Counter()) for u in hits[pno]), Counter())
        if _missing(after, before) or Counter(c.c for c in gone) != expected:
            report.pages_text_changed.append(pno + 1)
        pa, pix = _pixels(a)
        pb, _ = _pixels(b)
        diff = np.abs(pa - pb).max(axis=2)
        allowed = 0
        if pno + 1 in report.pages_whitened:
            # The paper is meant to change. Dark print is not, apart from stray pixels.
            level = pa.mean(axis=2)
            dark = level < 0.4 * np.percentile(level, 90)
            diff = np.where(dark & (diff > 60), diff, 0)
            allowed = 0.01 * dark.sum()
        boxes = [c.bbox for c in gone] + [_view_box(a, u.box) for u in hits[pno] if u.box and not letters.get(u.key)]
        for box in boxes:
            r = pymupdf.Rect(box) * a.rotation_matrix * min(1, 2200 / max(1, a.rect.width, a.rect.height))
            y0, y1 = int(r.y0) - pix.y - 3, int(r.y1) - pix.y + 4
            x0, x1 = int(r.x0) - pix.x - 3, int(r.x1) - pix.x + 4
            diff[max(0, y0) : max(0, y1), max(0, x0) : max(0, x1)] = 0
        if (diff > 8).sum() > allowed:
            report.pages_changed_outside.append(pno + 1)
        if progress:
            progress("checking", pno + 1, len(src))


def _still_there(pdf, chosen) -> list[int]:
    """Pages of the saved file that still draw a chosen image or form."""
    content = {key[:2] for c in chosen for key in c.keys if key[0] != "text"}
    if not content:
        return []
    memo = {}
    return [n for n, page in enumerate(pdf.pages, 1)
            if any(u.key[:2] in content for u in scan(page, memo)[1])]


def default_output(path, folder=None, suffix=SUFFIX) -> Path:
    """<name>_no-watermark.pdf, or -2, -3, ... if that name is taken."""
    path = Path(path)
    folder = Path(folder) if folder else path.parent
    out, n = folder / f"{path.stem}{suffix}.pdf", 2
    while out.exists():
        out, n = folder / f"{path.stem}{suffix}-{n}.pdf", n + 1
    return out


def remove_watermarks(path, chosen=(), output=None, background=None, progress=None, *, exclude=()) -> Report:
    """Write a copy of ``path`` without the chosen candidates, then check it.

    ``chosen`` are Candidate objects from ``find_watermarks`` on the same file.
    ``background`` ("light", "normal" or "strong") also whitens scanned paper.
    ``progress`` is called with ("cleaning" or "checking", page, pages). Existing files are never overwritten.
    """
    chosen = list(chosen)
    if not chosen and not background:
        raise WatermarkError("nothing chosen")
    if background and background not in STRENGTHS:
        raise WatermarkError(f"background must be one of {', '.join(STRENGTHS)}")
    if output is None:
        output = default_output(path, suffix=SUFFIX if chosen else PAPER_SUFFIX)
    output = Path(output)
    if output.exists():
        raise WatermarkError(f"output already exists: {output}")
    view, pdf = _open(path)
    with view, pdf, staged_book(output, False, []) as stage:
        selection = _Selection(chosen)
        hits, whitened = _apply(view, pdf, selection, background, progress, exclude)
        if not chosen and not whitened:
            raise WatermarkError("no scanned page with a grey or yellow background was found")
        pdf.remove_unreferenced_resources()  # so the mark is not left behind unseen
        pdf.save(stage)
        report = Report(output, chosen, pages_whitened=whitened,
                        removed_pages=[n + 1 for n, units in hits.items() if units],
                        retained_pages=sorted(selection.retained))
        if chosen and not any(hits.values()):
            raise WatermarkError("Selection no longer matches. Inspect the PDF again.")
        with pymupdf.open(stage) as out, pikepdf.open(stage) as saved:
            _check(view, out, report, hits, progress)
            report.pages_remaining = [p for p in _still_there(saved, chosen) if p not in exclude]
        checkpoint()
        if not report.ok:
            raise IntegrityError(report)
    return report


class IntegrityError(WatermarkError):
    """A staged copy failed verification and has been discarded."""

    def __init__(self, report):
        self.pages = set(report.pages_changed_outside + report.pages_text_changed + report.pages_remaining)
        super().__init__("No file saved. " + report.problems)
