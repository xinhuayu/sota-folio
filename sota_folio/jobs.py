"""Background work for the window. Tk is only touched by the caller's poll loop."""

import multiprocessing
import os
import queue
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import nullcontext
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


def _conversion_worker(pipe, cancel, workers, source, target, config, defer):
    """Run native PDF libraries and importer globals in a private process."""
    os.environ["SOTA_BATCH_SIZE"] = str(workers)
    os.environ["RAYON_NUM_THREADS"] = str(max(1, (os.cpu_count() or 2) // workers))
    with pipe:
        try:
            from sota_folio.convert.pipeline import convert_book
            with cancellable(cancel):
                report = convert_book(source, target, config, defer_report=defer,
                                      progress=lambda text: pipe.send(("stage", text)))
        except ConversionCancelled:
            pipe.send(("cancelled", None))
        except Exception as error:
            pipe.send(("failed", failure_message(error)))
        else:
            pipe.send(("saved", report))


def failure_message(error):
    message = str(error) or type(error).__name__
    if path := getattr(error, "conversion_report", None):
        message += "\nConversion report · " + str(path)
    return message


def isolated_conversion(source, target, config, defer, workers, cancel, progress=None):
    """Drain the result before joining so even a large OCR report fits."""
    ctx = multiprocessing.get_context("spawn")
    reader, writer = ctx.Pipe(duplex=False)
    child = ctx.Process(target=_conversion_worker,
                        args=(writer, cancel, workers, source, target, config, defer))
    with reader, writer:
        child.start()
        writer.close()
        try:
            while True:
                state, result = reader.recv()
                if state != "stage":
                    break
                if progress:
                    progress(result)
        except EOFError:
            child.join()
            raise RuntimeError(f"Conversion process exited unexpectedly ({child.exitcode}). "
                               "Try one book at a time in Settings.") from None
        finally:
            child.join()
            child.close()
    if state == "cancelled":
        raise ConversionCancelled()
    if state == "failed":
        raise RuntimeError(result)
    return result


class Job:
    """Only isolated conversions may run concurrently. Other jobs share PDF_LOCK."""

    def __init__(self, items, process, workers=1):
        self.items = tuple(items)
        self.process = process
        self.auto = workers == 0
        self.workers = max(1, min(workers or 4, 4, len(self.items)))
        self.events = queue.SimpleQueue()
        self.stop = threading.Event()
        self.cancel = (multiprocessing.get_context("spawn").Event()
                       if self.workers > 1 else threading.Event())
        self.done = 0
        self.active = 0
        self.finalize = None

    def start(self):
        threading.Thread(target=self._run).start()

    def _process(self, item):
        try:
            with (PDF_LOCK if self.workers == 1 else nullcontext()), cancellable(self.cancel):
                report = self.process(item)
            self.events.put(("saved", item, report))
        except ConversionCancelled:
            self.events.put(("cancelled", item, None))
        except Exception as error:
            self.events.put(("failed", item, failure_message(error)))

    def _run(self):
        remaining = list(self.items)
        try:
            if self.workers == 1:
                while remaining and not (self.stop.is_set() or self.cancel.is_set()):
                    item = remaining.pop(0)
                    self.events.put(("started", item, None))
                    self._process(item)
                return
            running = {}
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                while remaining or running:
                    while remaining and not (self.stop.is_set() or self.cancel.is_set()):
                        idx = next_book(remaining, running.values(), self.auto, self.workers)
                        if idx is None:
                            break
                        item = remaining.pop(idx)
                        self.events.put(("started", item, None))
                        running[pool.submit(self._process, item)] = item
                    if not running:
                        break
                    finished, _ = wait(running, return_when=FIRST_COMPLETED)
                    for task in finished:
                        del running[task]
                        task.result()
        finally:
            try:
                if self.finalize:
                    self.finalize()
            finally:
                for item in remaining:
                    self.events.put(("not run", item, None))
                self.events.put(("finished", None, None))


def next_book(waiting, active, auto, limit):
    """Start long PDF jobs early, leaving at least two slots for other formats."""
    if not waiting or len(active) >= limit:
        return None
    if not auto:
        return 0
    pdfs = sum(book.is_pdf for book in active)
    if pdfs < 2:
        return next((i for i, book in enumerate(waiting) if book.is_pdf), 0)
    # Skip queued PDFs until a PDF finishes, preserving order within each group.
    return next((i for i, book in enumerate(waiting) if not book.is_pdf), None)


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
