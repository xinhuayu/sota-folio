"""Background work for the window. Tk is only touched by the caller's poll loop."""

import queue
import threading
from time import monotonic
from types import SimpleNamespace

from sota_folio.cancellation import ConversionCancelled, cancellable

# PyMuPDF is not safe to use from two threads, so every PDF task takes this lock.
PDF_LOCK = threading.Lock()


class Background:
    """Run short tasks in order on one thread and hand results to poll()."""

    def __init__(self):
        self.tasks = queue.SimpleQueue()
        self.results = queue.SimpleQueue()
        threading.Thread(target=self._work, daemon=True).start()

    def submit(self, task, callback):
        """callback(value, error) runs later on the thread that calls poll()."""
        self.tasks.put((task, callback))

    def post(self, callback, value):
        """Hand something that happened on another thread to poll()."""
        self.results.put((callback, value, None))

    def _work(self):
        while True:
            task, callback = self.tasks.get()
            try:
                with PDF_LOCK:
                    value = task()
                self.results.put((callback, value, None))
            except Exception as error:
                self.results.put((callback, None, error))

    def poll(self):
        while True:
            try:
                callback, value, error = self.results.get_nowait()
            except queue.Empty:
                return
            callback(value, error)


class Job:
    """Process items one by one. One failure does not stop the others."""

    def __init__(self, items, process):
        self.items = tuple(items)
        self.process = process
        self.events = queue.SimpleQueue()
        self.stop = threading.Event()
        self.cancel = threading.Event()
        self.done = 0

    def start(self):
        threading.Thread(target=self._run).start()

    def _run(self):
        try:
            for index, item in enumerate(self.items):
                if self.stop.is_set() or self.cancel.is_set():
                    for rest in self.items[index:]:
                        self.events.put(("not run", rest, None))
                    return
                self.events.put(("started", item, None))
                try:
                    with PDF_LOCK, cancellable(self.cancel):
                        report = self.process(item)
                    self.events.put(("saved", item, report))
                except ConversionCancelled:
                    self.events.put(("cancelled", item, None))
                except Exception as error:
                    message = str(error) or type(error).__name__
                    if path := getattr(error, "conversion_report", None):
                        message += "\nConversion report · " + path
                    self.events.put(("failed", item, message))
        finally:
            self.events.put(("finished", None, None))


def inspect_pdf(path):
    """Page count and whether most sampled pages are scans."""
    import pymupdf
    from sota_folio.pdf.scanner import scan_background

    with pymupdf.open(path) as document:
        if document.needs_pass:
            raise ValueError("This PDF has a password. Save an unlocked copy first.")
        count = len(document)
        if not count:
            raise ValueError("This PDF has no pages.")
        sample = sorted({round(i * (count - 1) / 6) for i in range(7)})
        scans = sum(any(scan_background(document[n], image) for image in document[n].get_image_info())
                    for n in sample)
        risks = []
        if any(document[n].rotation for n in sample):
            risks.append("rotated text")
        if any(len(document[n].get_drawings()) > 15 for n in sample):
            risks.append("complex graphics")
        summary = "Check pages with " + " and ".join(risks) + "." if risks else ""
        return count, scans * 2 > len(sample), summary


def early_watermarks(path, stop=None, seconds=15):
    """Likely watermarks on the first pages, or None when stop ended the look.

    This is a quick notice. Conversion and the PDF cleaner still check the whole file.
    """
    from sota_folio.books import Mark
    from sota_folio.pdf.cleaner.core import WatermarkError, find_watermarks
    from sota_folio.pdf.preprocess import OPENING_PAGES, automatic_candidate

    end = monotonic() + seconds
    late = SimpleNamespace(is_set=lambda: monotonic() > end or bool(stop and stop.is_set()))
    try:
        with cancellable(late):
            marks = find_watermarks(path, first=OPENING_PAGES)
    except (ConversionCancelled, WatermarkError):
        # Too slow, signed or restricted, unless other work needed the turn.
        return None if stop and stop.is_set() else ()
    return tuple(Mark(mark.text if mark.kind == "text" else "", automatic_candidate(mark), mark) for mark in marks
                 if automatic_candidate(mark) or mark.likely or mark.named)


def mark_pictures(path, mark, number, page_size, part_size):
    """A page with its mark boxed, and the mark close up before and after removal."""
    from io import BytesIO
    from PIL import Image, ImageDraw
    from sota_folio.pdf.cleaner.core import mark_preview

    before, boxes, after, count = mark_preview(path, mark.found, number)
    page = Image.open(BytesIO(before)).convert("RGB")
    small = page.copy()
    small.thumbnail(page_size, Image.Resampling.LANCZOS)
    parts = None
    if boxes:
        left, top = min(b[0] for b in boxes), min(b[1] for b in boxes)
        right, bottom = max(b[2] for b in boxes), max(b[3] for b in boxes)
        scale = small.width / page.width
        ImageDraw.Draw(small).rectangle([max(0, left * scale - 4), max(0, top * scale - 4),
                                         min(small.width - 1, right * scale + 4), min(small.height - 1, bottom * scale + 4)],
                                        outline="#D02020", width=3)
        # Show some of the page around the mark, in the shape of the space available.
        width = max((right - left) * 1.5, (bottom - top) * 1.5 * part_size[0] / part_size[1], 60)
        width = min(width, page.width, page.height * part_size[0] / part_size[1])
        height = width * part_size[1] / part_size[0]
        x = min(max(0, (left + right - width) / 2), page.width - width)
        y = min(max(0, (top + bottom - height) / 2), page.height - height)
        area = (x, y, x + width, y + height)
        clean = Image.open(BytesIO(after)).convert("RGB")
        parts = tuple(picture.resize(part_size, Image.Resampling.LANCZOS, box=area) for picture in (page, clean))
    return small, parts, count


def page_comparison(source, output, number, width=900):
    """Original page as PNG, with the converted text when the saved book records it."""
    import json
    import pymupdf
    from zipfile import BadZipFile, ZipFile

    with pymupdf.open(source) as document:
        page = document[number - 1]
        zoom = min(3, width / max(1, page.rect.width))
        picture = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).tobytes("png")
    text = None
    if output and str(output).lower().endswith(".epub"):
        try:
            with ZipFile(output) as book:
                name = next(n for n in book.namelist() if n.endswith("source-map.json"))
                text = json.loads(book.read(name))["pages"].get(str(number), {}).get("text", "")
        except (OSError, BadZipFile, StopIteration, KeyError, ValueError):
            text = None
    return picture, text
