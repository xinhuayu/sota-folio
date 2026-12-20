"""Conservative PDF cleanup for conversion. Manual choices live in cleaner.gui."""
from contextlib import contextmanager
from pathlib import Path
import re
import shutil
import tempfile

from sota_folio.cancellation import checkpoint, ConversionCancelled
from sota_folio.marks import SITE_LINE


OPENING_PAGES = 8       # where the window looks for a mark when a PDF is added


def automatic_candidate(c):
    """Keep ordinary headers, untagged artwork and repeated headings for review."""
    if "mixed appearance" in c.hints:
        return False
    hints = set(c.hints)
    tagged = "tagged as watermark" in hints
    if c.kind != "text":
        return tagged
    text = c.text.strip()
    if not text or len(text) > 100:
        return False
    if tagged:
        return True
    if len(c.pages) < 3:
        return False
    if SITE_LINE.fullmatch(text):
        return True
    return (bool(hints & {"transparent", "pale colour"})
            and bool(hints & {"large", "rotated"})
            and bool(re.fullmatch(r"draft|confidential|sample|watermark|do not (?:copy|distribute)|草稿|机密|水印", text, re.I)))


@contextmanager
def prepared_pdf(source, cfg):
    """Only yield a verified temporary PDF. Never catch errors from conversion.

    remove_marks and keep_marks hold the signatures a person ticked or cleared.
    Anything they did not decide follows the automatic rule. save_cleaned_pdf is a
    path that receives a copy of the cleaned PDF.
    """
    chosen = {tuple(s) for s in cfg.get("remove_marks", ())}
    kept = {tuple(s) for s in cfg.get("keep_marks", ())}
    automatic = cfg.get("remove_watermark", True)
    # Look up default ticks too, but let the full scan veto automatic removal.
    requested = chosen | ({tuple(s) for s in cfg.get("preview_marks", ())} if automatic else set())
    keep_copy = cfg.get("save_cleaned_pdf")
    if keep_copy:
        if keep_copy is True:
            keep_copy = Path(source).with_suffix(".cleaned.pdf")
        if not isinstance(keep_copy, (str, Path)) or Path(keep_copy).suffix.lower() != ".pdf":
            raise ValueError("Choose a new PDF path for the cleaned copy.")
        keep_copy = Path(keep_copy)
        if keep_copy.exists():
            raise FileExistsError(f"Cleaned PDF already exists: {keep_copy}")
    info = dict(status="disabled", removed_pages=[], retained_pages=[], candidates=0)
    if not automatic and not chosen:
        yield source, info
        return
    with tempfile.TemporaryDirectory(prefix="folio-pdf-") as folder:
        working = source
        try:
            checkpoint()
            from .cleaner.core import find_watermarks, remove_watermarks, IntegrityError
            marks = find_watermarks(source, also=(requested, OPENING_PAGES) if requested else ())
            selected = [c for c in marks if c.signature in chosen
                        or automatic and c.signature not in kept and automatic_candidate(c)]
            info.update(status="unchanged", candidates=len(marks),
                        declined=sum(c.signature in kept for c in marks),
                        not_found=len(requested - {c.signature for c in marks}))
            first, last = cfg.get("start_page", 1), cfg.get("end_page", float("inf"))
            pages = {p for c in selected for p in c.pages}
            # A copy to keep is cleaned throughout, not only on the pages being converted.
            exclude = set() if keep_copy else (
                {p for p in pages if not first <= p <= last} | set(cfg.get("skip_pages", ())))
            if pages - exclude:
                dest = Path(folder) / "verified.pdf"
                try:
                    result = remove_watermarks(source, selected, dest, exclude=exclude)
                except IntegrityError as error:
                    info["retained_pages"] = sorted(error.pages)
                    exclude.update(error.pages)
                    if not pages - exclude:
                        raise
                    result = remove_watermarks(source, selected, dest, exclude=exclude)
                working = dest
                info.update(status="verified", removed_pages=result.removed_pages,
                            retained_pages=sorted(set(info["retained_pages"]) | set(result.retained_pages)),
                            selected=[dict(kind=c.kind, pages=sorted(set(c.pages).intersection(result.removed_pages)),
                                           evidence=c.hints) for c in selected])
        except ConversionCancelled:
            raise
        except Exception as error:
            info.update(status="original", reason=str(error)[:400])
        checkpoint()
        yield working, info
        if keep_copy and info["status"] == "verified":
            from sota_folio.files import staged_book
            try:
                with staged_book(keep_copy, False, []) as stage:
                    shutil.copyfile(working, stage)
            except OSError:
                info["copy_failed"] = True
