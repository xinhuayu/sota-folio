"""Books in the conversion list, each with its own settings. No window code here."""

from dataclasses import dataclass, field, fields, replace
from pathlib import Path
import re

LANGUAGES = {
    "Auto": None,
    "Simplified Chinese": "zh-Hans-CN",
    "Traditional Chinese": "zh-TW",
    "English": "en-US",
    "Keep scans without OCR": "und",
}
FORMATS = {
    "Kindle (KFX)": ".kfx",
    "Kindle (AZW3)": ".azw3",
    "EPUB": ".epub",
    "HTML": ".html",
    "Markdown": ".md",
}
KINDLE_COPY = {".kfx", ".azw3", ".epub"}
WRITING_MODES = {"Default": "auto", "Horizontal": "horizontal-tb", "Vertical (right to left)": "vertical-rl"}
TEXT_DIRECTIONS = {"Auto": "auto", "Vertical Chinese": "vertical", "Horizontal": "horizontal"}
ENGINES = {
    "Choose for me": "auto",
    "Windows OCR only": "windows",
    "PaddleOCR with retries": "paddle",
}
PICTURES = {
    "Grayscale, color cover": "grayscale",
    "Keep original": "lossless",
    "High-quality JPEG": "kfx_jpeg",
    "Adaptive Ink for line drawings": "ink",
    "JPEG for older readers": "jpeg",
}
KFX_PICTURES = {"grayscale", "kfx_jpeg", "ink"}


@dataclass(frozen=True)
class Settings:
    # These describe one particular book and are never copied to another.
    first_page: str = ""
    last_page: str = ""
    ocr_start: str = ""
    language: str = "Auto"
    writing_mode: str = "auto"
    simplify_chinese: bool = False
    text_direction: str = "auto"
    filename: str = ""
    exact_watermark: str = ""
    # These are preferences that can be used for every book.
    pictures: str = "grayscale"
    fit_screen: bool = True
    extra_lossless: bool = False
    reader_formatting: bool = True
    keep_embedded_fonts: bool = False
    join_paragraphs: bool = True
    remove_footnotes: bool = False
    remove_ads: bool = True
    save_cleaned: bool = False
    keep_scans: bool = False
    force_ocr: bool = False
    skip_blank: bool = True
    clean_paper: bool = True
    engine: str = "auto"


OWN_FIELDS = frozenset(("first_page", "last_page", "ocr_start", "language", "text_direction", "simplify_chinese", "filename", "exact_watermark"))
SHARED_FIELDS = tuple(f.name for f in fields(Settings) if f.name not in OWN_FIELDS)


def shared_values(settings):
    return {name: getattr(settings, name) for name in SHARED_FIELDS}


def settings_from(values):
    """Build defaults from saved values, ignoring anything damaged or unknown."""
    kept = {}
    for name in SHARED_FIELDS:
        value = values.get(name)
        if type(value) is not type(getattr(Settings, name)):
            continue
        if name == "pictures" and value not in PICTURES.values():
            continue
        if name == "writing_mode" and value not in WRITING_MODES.values():
            continue
        if name == "engine" and value not in ENGINES.values():
            continue
        kept[name] = value
    return Settings(**kept)


def effective_pictures(settings, suffix):
    """KFX-only picture choices fall back to the original images elsewhere."""
    if suffix != ".kfx" and settings.pictures in KFX_PICTURES:
        return "lossless"
    return settings.pictures


@dataclass(frozen=True)
class Mark:
    """A likely watermark seen on the first pages of a PDF."""
    text: str               # blank for a picture
    automatic: bool         # clear enough to remove without asking
    found: object = field(repr=False, compare=False, default=None)      # the cleaner's own record

    @property
    def signature(self):
        return self.found.signature if self.found else (self.text,)

    @property
    def label(self):
        if not self.text:
            return "repeated picture"
        return f"“{self.text if len(self.text) <= 40 else self.text[:37] + '…'}”"


@dataclass(eq=False)
class Book:
    path: Path
    settings: Settings = field(default_factory=Settings)
    pages: int | None = None
    scan: bool | None = None
    problem: str = ""           # why the file could not be opened
    state: str = "ready"        # ready, waiting, working, saved, failed, cancelled
    saved: set = field(default_factory=set)     # formats saved with these settings
    report: dict | None = None
    reports: dict = field(default_factory=dict)
    stage: str = ""
    inspection: str = ""
    last_format: str = ""
    error: str = ""
    equations: tuple | None = None
    marks: tuple | None = None      # likely watermarks, or None before the first pages were checked
    mark_choices: dict = field(default_factory=dict)    # signature -> remove it, when ticked or cleared
    cleaned: Path | None = None     # copy saved by the PDF cleaner
    original: Path | None = None    # the first file, when a cleaned copy is used instead

    @property
    def is_pdf(self):
        return self.path.suffix.lower() == ".pdf"

    @property
    def active(self):
        return self.state in ("waiting", "working", "copying")

    def change(self, **values):
        """A changed setting makes the book ready to convert again."""
        updated = replace(self.settings, **values)
        if updated != self.settings:
            self.settings = updated
            self.reset()

    def report_for(self, suffix):
        if suffix in self.reports:
            return self.reports[suffix]
        if self.report and Path(self.report.get("output", "")).suffix.lower() == suffix:
            return self.report
        return None

    def reset(self, suffix=None):
        if suffix is None:
            self.saved.clear()
            self.reports.clear()
            self.report = None
        else:
            self.saved.discard(suffix)
            if self.report_for(suffix) is self.report:
                self.report = None
            self.reports.pop(suffix, None)
        if not self.active:
            self.state = "ready"

    def removes(self, mark):
        return self.mark_choices.get(mark.signature, mark.automatic and self.settings.remove_ads)

    def choose_mark(self, mark, remove):
        if self.active or self.removes(mark) == remove:
            return
        self.mark_choices[mark.signature] = remove
        self.reset()

    def use_file(self, path):
        """Convert another copy of the same book, with the same settings."""
        if self.active:
            return False
        original = self.original or self.path
        self.path, self.original = path, None if path == original else original
        self.inspection = ""
        self.pages = self.scan = self.report = None
        self.problem, self.error, self.marks = "", "", None
        self.mark_choices.clear()
        self.reset()
        return True

    @property
    def folder(self):
        """Where "beside each book" is, even when a cleaned copy is stored elsewhere."""
        return (self.original or self.path).expanduser().resolve().parent

    def needs(self, suffix):
        return not self.active and suffix not in self.saved

    def details(self):
        kind = self.path.suffix[1:].upper()
        if not self.is_pdf:
            extra = [f"{len(self.equations[1])} equations entered"] if self.equations else []
            return " · ".join([kind, *extra])
        parts = [kind]
        if self.pages:
            parts.append("1 page" if self.pages == 1 else f"{self.pages} pages")
        if self.scan is not None:
            parts.append("scan" if self.scan else "digital text")
        if self.original:
            parts.append("cleaned copy")
        elif self.marks:
            parts.append("removing watermark" if any(map(self.removes, self.marks)) else "possible watermark")
        if self.settings.language != "Auto":
            parts.append(self.settings.language)
        if self.is_pdf and self.settings.text_direction != "auto":
            parts.append("Vertical Chinese" if self.settings.text_direction == "vertical" else "Horizontal")
        first, last = self.settings.first_page.strip(), self.settings.last_page.strip()
        if first or last:
            parts.append(f"only pages {first or 1}–{last or self.pages or 'end'}")
        return " · ".join(parts)


def _page(value, label):
    value = value.strip()
    if not value:
        return None
    if not re.fullmatch(r"[0-9]+", value) or int(value) < 1:
        raise ValueError(f"{label} must be a whole page number, counted from 1.")
    return int(value)


def page_choices(book):
    """Validate the page boxes of one PDF. Returns only the filled ones."""
    s = book.settings
    first = _page(s.first_page, "First page")
    last = _page(s.last_page, "Last page")
    ocr = _page(s.ocr_start, "OCR start page")
    if book.pages:
        for value, label in ((first, "First page"), (last, "Last page"), (ocr, "OCR start page")):
            if value and value > book.pages:
                raise ValueError(f"{label} is {value}, but this PDF has {book.pages} pages.")
    if first and last and first > last:
        raise ValueError("The first page comes after the last page.")
    return {k: v for k, v in (("start_page", first), ("end_page", last), ("ocr_start_page", ocr)) if v}


def conversion_config(book, suffix, *, text_compression="palmdoc"):
    """Translate one book's settings into options for the converter."""
    s = book.settings
    pictures = effective_pictures(s, suffix)
    config = {
        "azw3_text_compression": text_compression,
        "remove_watermark": s.remove_ads,
        "exact_watermark": s.exact_watermark.strip(),
        "writing_mode": s.writing_mode if suffix in {".epub", ".kfx"} else "auto",
        "simplify_chinese": s.simplify_chinese,
        "reader_formatting": s.reader_formatting,
        "keep_embedded_fonts": s.keep_embedded_fonts,
        "join_broken_paragraphs": s.join_paragraphs,
        "jpeg_compatibility": pictures == "jpeg",
        "kfx_high_quality_images": pictures == "kfx_jpeg",
        "kfx_grayscale": pictures == "grayscale",
        "keep_color_cover": True,
        "kfx_adaptive_ink": pictures == "ink",
        "kfx_extra_lossless": suffix == ".kfx" and s.extra_lossless,
        "kfx_fit_screen": suffix == ".kfx" and s.fit_screen and pictures != "lossless",
    }
    if book.equations and suffix == ".kfx":
        config["equation_review"] = book.equations
    if book.is_pdf:
        config.update(page_choices(book), remove_footnotes=s.remove_footnotes)
        config.update(ocr_engine=s.engine, text_direction=s.text_direction, clean_ocr_background=s.clean_paper,
                      skip_blank_pages=s.skip_blank, keep_full_page_scans=s.keep_scans)
        if s.force_ocr:
            config["ocr"] = "force"
        config["save_cleaned_pdf"] = s.save_cleaned
        config["preview_marks"] = [m.signature for m in book.marks or ()
                                   if book.removes(m) and m.signature not in book.mark_choices]
        config["remove_marks"] = [signature for signature, remove in book.mark_choices.items() if remove]
        config["keep_marks"] = [signature for signature, remove in book.mark_choices.items() if not remove]
        tag = LANGUAGES[s.language]
        if tag:
            config["ocr_language"] = tag
        if tag == "und":
            config.update(ocr="off", keep_full_page_scans=True)
    return config


def output_stem(book, romanize):
    from sota_folio.filenames import pinyin_title, source_stem

    name = book.settings.filename.strip()
    for suffix in FORMATS.values():
        if name.lower().endswith(suffix):
            name = name[:-len(suffix)].rstrip()
            break
    if name:
        return name
    stem = source_stem(book.path) if book.is_pdf else book.path.stem
    return pinyin_title(stem) if romanize else stem


def watermark_note(book):
    """What the first pages show, and what conversion will do about it."""
    if not book.marks:
        return ""
    ticked = sum(map(book.removes, book.marks))
    if ticked == len(book.marks):
        return "Watermark found. Conversion will remove it from every page."
    if ticked:
        return "Watermarks found. Conversion will remove the ticked ones from every page."
    return "Possible watermark found. Tick it to remove it from every page during conversion."


@dataclass(frozen=True)
class Check:
    """Something for a person to compare with the original."""
    text: str
    pages: tuple = ()


PAGE_LIST = re.compile(r"pages?:? \[([\d, ]+)\]|\bpages? (\d+)\b", re.I)


def mentioned_pages(text):
    found = []
    for match in PAGE_LIST.finditer(text):
        found.extend(int(n) for n in re.findall(r"\d+", match[1] or match[2]))
    return tuple(dict.fromkeys(found))


def needs_review(report):
    return (report.get("status") == "needs review"
            or report.get("validation", {}).get("status") == "needs review"
            or any(r.get("kind") == "broken_link" and r.get("replacement") is None
                   for r in report.get("repairs", ())))


def things_to_check(report):
    """Everything the converter reported that a person should look at."""
    if not report:
        return []
    found = []
    if needs_review(report) and not report.get("ocr_no_text"):
        found.append(Check("The saved book did not pass every check. Compare it with the original."))
    for name, pages in (report.get("ocr_details") or {}).get("uncertain_speakers", {}).items():
        where = ", ".join(map(str, pages))
        found.append(Check(f"Check speaker {name} on PDF pages {where}. Kept the recognized name.", tuple(pages)))
    cleanup = report.get("pdf_cleanup") or {}
    removed = set(cleanup.get("removed_pages", ())) | {int(p) for p in report.get("download_lines_removed", {})}
    if removed:
        pages = tuple(sorted(removed))
        where = ", ".join(map(str, pages[:6]))
        if len(pages) > 6:
            where += f" and {len(pages) - 6} more"
        found.append(Check(f"Watermarks or download lines removed on PDF page{'s' if len(pages) > 1 else ''} {where}.", pages))
    left = (cleanup.get("candidates") or 0) - len(cleanup.get("selected") or ()) - (cleanup.get("declined") or 0)
    if left > 0 and cleanup.get("status") in ("unchanged", "verified"):
        # A repeated heading is found the same way, so do not call it a watermark.
        found.append(Check(f"{left} repeated mark{'s were' if left != 1 else ' was'} left in place: "
                           "a watermark, or an ordinary page heading. Review under Clean."))
    details = report.get("ocr_details") or {}
    if count := details.get("uncertain"):
        found.append(Check(f"The text recognition was unsure about {count} line{'s' if count != 1 else ''}. "
                           "Compare names and numbers with the scan."))
    for warning in report.get("warnings", []):
        found.append(Check(warning, mentioned_pages(warning)))
    seen = set()
    return [c for c in found if not (c.text in seen or seen.add(c.text))]


def result_state(report):
    """The outcome of one conversion and its Kindle copy, most serious first."""
    if report is None:
        return "Failed"
    if report.get("skipped"):
        return "Skipped"
    if report.get("kindle_error"):
        return "Copy failed"
    if needs_review(report):
        return "Needs review"
    if report.get("kindle_skipped"):
        return "Copy skipped"
    if report.get("kindle_thumbnail_warning"):
        return "Check cover"
    if report.get("report_error"):
        return "Report failed"
    return "Verified copy" if report.get("kindle_verified") else "Done"


def review_pair(books, shown=None):
    """EPUB and PDF for the AI check. Never pair files that did not come from each other."""
    def pair(book):
        output = (book.report_for(".epub") or {}).get("output", "")
        if book.is_pdf and output.lower().endswith(".epub"):
            return Path(output), book.path
        return None

    if shown is not None:
        if shown.path.suffix.lower() == ".epub":
            return shown.path, None
        return pair(shown) or (None, shown.path if shown.is_pdf else None)
    pairs = [found for found in map(pair, books) if found]
    return pairs[0] if len(pairs) == 1 else (None, None)


def status_text(book, suffix):
    if book.state == "waiting":
        return "Waiting"
    if book.state == "copying":
        return "Copying…"
    if book.state == "working":
        return book.stage or "Converting…"
    if book.problem:
        return "Can't open"
    if book.state == "failed" and book.last_format in ("", suffix):
        return "Failed · see why"
    if book.state == "cancelled" and book.last_format in ("", suffix):
        return "Cancelled"
    if suffix in book.saved:
        report = book.report_for(suffix)
        state = result_state(report or {})
        if state not in ("Done", "Verified copy"):
            return state
        if report and report.get("repairs") and not report.get("kindle_verified"):
            return "Saved with repairs"
        count = len(things_to_check(report))
        if count:
            return f"Saved · check {count} thing{'s' if count != 1 else ''}"
        return "Copied to Kindle" if state == "Verified copy" else "Verified" if report and report.get("status") == "passed" else "Saved"
    return "Ready"
