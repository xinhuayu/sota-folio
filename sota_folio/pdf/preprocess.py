"""Conservative PDF cleanup for conversion. Manual choices live in cleaner.gui."""
from contextlib import contextmanager
from pathlib import Path
import re
import tempfile

from sota_folio.cancellation import checkpoint, ConversionCancelled


def automatic_candidate(c):
    """Keep ordinary headers, untagged artwork and repeated headings for review."""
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
    if re.fullmatch(r"(?:downloaded from\s+)?(?:https?://)?(?:www\.)?oceanofpdf\.com/?", text, re.I):
        return True
    if re.fullmatch(r"downloaded from\s+https?://\S+", text, re.I):
        return True
    return (bool(hints & {"transparent", "pale colour"})
            and bool(hints & {"large", "rotated"})
            and bool(re.fullmatch(r"draft|confidential|sample|watermark|do not (?:copy|distribute)|草稿|机密|水印", text, re.I)))


@contextmanager
def prepared_pdf(source, cfg):
    """Only yield a verified temporary PDF. Never catch errors from conversion."""
    info = dict(status="disabled", removed_pages=[], retained_pages=[], candidates=0)
    if not cfg.get("remove_watermark", True):
        yield source, info
        return
    with tempfile.TemporaryDirectory(prefix="folio-pdf-") as folder:
        working = source
        try:
            checkpoint()
            from .cleaner.core import find_watermarks, remove_watermarks, IntegrityError
            marks = find_watermarks(source)
            info.update(status="unchanged", candidates=len(marks))
            selected = [c for c in marks if automatic_candidate(c)]
            first, last = cfg.get("start_page", 1), cfg.get("end_page", float("inf"))
            pages = {p for c in selected for p in c.pages}
            exclude = {p for p in pages if not first <= p <= last} | set(cfg.get("skip_pages", ()))
            if pages - exclude:
                dest = Path(folder) / "verified.pdf"
                try:
                    remove_watermarks(source, selected, dest, exclude=exclude)
                except IntegrityError as error:
                    info["retained_pages"] = sorted(error.pages)
                    exclude.update(error.pages)
                    if not pages - exclude:
                        raise
                    remove_watermarks(source, selected, dest, exclude=exclude)
                working = dest
                info.update(status="verified", removed_pages=sorted(pages - exclude),
                            selected=[dict(kind=c.kind, pages=sorted(set(c.pages)-exclude),
                                           evidence=c.hints) for c in selected])
        except ConversionCancelled:
            raise
        except Exception as error:
            info.update(status="original", reason=str(error)[:400])
        checkpoint()
        yield working, info
