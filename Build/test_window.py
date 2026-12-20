"""Book settings, saved choices, results and the real window, with no user files touched."""

import ctypes
import faulthandler
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch
from zipfile import ZipFile

import pymupdf

from sota_folio import books as model
from sota_folio import preferences


def make_pdf(path, pages=3):
    with pymupdf.open() as document:
        for number in range(pages):
            page = document.new_page()
            page.insert_text((72, 90), f"Chapter {number + 1}", fontsize=20)
            page.insert_textbox((72, 120, 520, 500), f"Page {number + 1} has ordinary English sentences about "
                                "the history of the weather and the sea. " * 5)
        document.save(path)


def test_settings(folder):
    first, second = model.Book(folder / "a.pdf", pages=20), model.Book(folder / "b.pdf", pages=20)
    first.change(first_page="1", last_page="12", language="English")
    config = model.conversion_config(first, ".kfx")
    assert (config["start_page"], config["end_page"], config["ocr_language"]) == (1, 12, "en-US")
    # A page range belongs to one book only.
    assert not {"start_page", "end_page", "ocr_language"} & set(model.conversion_config(second, ".kfx"))
    assert "only pages 1–12" in first.details()
    assert not set(model.shared_values(first.settings)) & model.OWN_FIELDS
    for bad in (dict(first_page="9", last_page="2"), dict(first_page="0"), dict(last_page="21"), dict(first_page="x")):
        book = model.Book(folder / "c.pdf", model.Settings(**bad), pages=20)
        try:
            model.conversion_config(book, ".epub")
        except ValueError:
            pass
        else:
            raise AssertionError(bad)
    scan = model.Book(folder / "d.pdf", model.Settings(language="Keep scans without OCR"))
    config = model.conversion_config(scan, ".epub")
    assert config["ocr"] == "off" and config["keep_full_page_scans"] and not config["kfx_grayscale"]
    first.saved.add(".kfx")
    assert not first.needs(".kfx") and first.needs(".epub")
    first.change(last_page="13")
    assert first.needs(".kfx")
    named = model.Book(folder / "e.epub", model.Settings(filename="My book.kfx"))
    assert model.output_stem(named, True) == "My book"


def test_results(folder):
    book = model.Book(folder / "a.pdf")
    book.report = {"output": "a.epub", "warnings": ["Review pages: [3, 4]"],
                   "ocr_details": {"uncertain": 2}}
    book.saved.add(".epub")
    checks = model.things_to_check(book.report)
    assert len(checks) == 2 and checks[1].pages == (3, 4)
    assert model.status_text(book, ".epub") == "Saved · check 2 things"
    for extra, state in ((dict(status="needs review"), "Needs review"), (dict(kindle_error="x"), "Copy failed"),
                         (dict(kindle_skipped="x"), "Copy skipped"), (dict(report_error=True), "Report failed"),
                         (dict(kindle_verified=True), "Copied to Kindle")):
        book.report = dict(output="a.epub", **extra)
        assert model.status_text(book, ".epub") == state
    book.report = {"output": "a.epub"}
    assert model.status_text(book, ".epub") == "Saved"


def test_review_pair(folder):
    converted, other = model.Book(folder / "a.pdf"), model.Book(folder / "b.pdf")
    epub = model.Book(folder / "c.epub")
    converted.report = {"output": str(folder / "a.epub")}
    own = (folder / "a.epub", converted.path)
    assert model.review_pair([other, converted, epub]) == own
    assert model.review_pair([other, converted], converted) == own
    # An unrelated PDF is never offered as the source of an EPUB.
    assert model.review_pair([other, converted, epub], epub) == (epub.path, None)
    other.report = {"output": str(folder / "b.epub")}
    assert model.review_pair([other, converted]) == (None, None)


def test_preferences(folder):
    path = folder / "settings.json"
    chosen = preferences.Preferences(output_format="EPUB", romanize=False, book_defaults={"pictures": "jpeg"})
    assert preferences.save(chosen, path) and preferences.load(path) == chosen
    for damaged in ("{", "[]", '{"output_format": "PDF", "romanize": "no"}'):
        path.write_text(damaged, encoding="utf-8")
        assert preferences.load(path).output_format == "Kindle (KFX)" and preferences.load(path).romanize is True
    assert model.settings_from({"pictures": "bad", "engine": 3, "first_page": "4"}) == model.Settings()


def test_private_reports():
    """Saved reports keep what helps and leave out account and folder names."""
    from sota_folio.convert.checks import without_personal_paths

    home = r"C:\Users\Some.One"
    report = {"source": home + r"\Private\book.pdf", "output": r"D:\Private\book.epub", "pages": (1, 2),
              "kindle_backup": home + r"\Downloads\Backups\book.kfx",
              "warnings": ["Could not read c:/users/some.one/Private/x.", r"C:\Users\Some.Oneself stays"]}
    saved = without_personal_paths(report, home)
    assert saved["source"] == "book.pdf" and saved["output"] == "book.epub" and saved["pages"] == [1, 2]
    assert saved["kindle_backup"] == "book.kfx"
    assert saved["warnings"] == ["Could not read [local path]", "[local path]"]
    assert report["source"].startswith(home)        # the window still needs the real path


def test_plain_clean_page():
    """Built-in site names stay in the code. A blank box uses them."""
    import tkinter as tk
    from unittest.mock import Mock
    from sota_folio.convert.epub.watermarks import clean_document
    from sota_folio.marks import KNOWN_SITES
    from sota_folio.tool_tabs import CleanTab

    root = tk.Tk()
    try:
        root.withdraw()
        tab = CleanTab(root, Mock())
        assert tab.marker.get() == "" == tab.exact.get()
        shown = []

        def visit(widget):
            for child in widget.winfo_children():
                if "text" in child.keys():
                    shown.append(str(child.cget("text")).casefold())
                visit(child)
        visit(tab)
        assert shown and not any(site in text for site in KNOWN_SITES for text in shown)
    finally:
        root.destroy()
    page = f"<html><body><p>Kept.</p><div>{KNOWN_SITES[0]}</div><div>Other line</div></body></html>".encode()
    assert clean_document(page, "")[0] == b"<html><body><p>Kept.</p><div>Other line</div></body></html>"
    assert clean_document(page, "other line")[0].count(b"<div>") == 1


def test_cleaned_copy(folder):
    book = model.Book(folder / "book.pdf", model.Settings(last_page="5"), pages=9)
    book.saved.add(".epub")
    book.report = {"output": "book.epub"}
    stamp, draft = book.marks = (model.Mark("", False), model.Mark("DRAFT", True))
    # Clear marks go by default, others only when ticked. A person's choice wins.
    assert book.removes(draft) and not book.removes(stamp) and "removing watermark" in book.details()
    book.choose_mark(stamp, True)
    assert "will remove it" in model.watermark_note(book) and book.needs(".epub")
    book.change(remove_ads=False)
    assert book.removes(stamp) and not book.removes(draft)
    config = model.conversion_config(book, ".epub")
    assert config["remove_marks"] == [stamp.signature] and not config["keep_marks"]
    copy = folder / "elsewhere" / "book_no-watermark-2.pdf"
    book.state = "working"
    assert not book.use_file(copy) and book.path.name == "book.pdf"
    book.state = "ready"
    assert book.use_file(copy)
    # The copy keeps the settings, the original's name and the original's folder.
    assert book.needs(".epub") and book.report is None and book.settings.last_page == "5"
    assert model.output_stem(book, False) == "book" and book.folder == folder
    assert "cleaned copy" in book.details()
    assert book.use_file(book.original) and book.original is None and book.path.name == "book.pdf"


def pump(root, done, seconds=90):
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "The window did not finish in time."
        root.update()
        time.sleep(.01)


def test_wrapped_width():
    """The requested width must not depend on the text or on the present wrapping."""
    import tkinter as tk
    from sota_folio.widgets import wrapped

    root = tk.Tk()
    try:
        root.withdraw()
        label = wrapped(root, "A long sentence that needs to wrap in a narrow window. " * 5)
        widths = set()
        for wrap in (60, 89, 400, 848):
            label.configure(wraplength=wrap)
            root.update_idletasks()
            widths.add(label.winfo_reqwidth())
        assert len(widths) == 1 and widths.pop() < 60
    finally:
        root.destroy()


def test_scroll_width():
    """Text must not re-wrap when the bar appears, or the two can alternate forever."""
    import tkinter as tk
    from sota_folio.widgets import ScrollFrame

    root = tk.Tk()
    try:
        panel = ScrollFrame(root)
        panel.pack(fill="both", expand=True)
        filler = tk.Frame(panel.body, height=50)
        filler.grid(sticky="ew")
        root.geometry("300x300")
        root.update()
        hidden, width = panel.bar.winfo_ismapped(), panel.canvas.winfo_width()
        filler.configure(height=900)
        root.update()
        assert not hidden and panel.bar.winfo_ismapped()
        assert panel.canvas.winfo_width() == width
    finally:
        root.destroy()


def test_early_watermark(folder):
    """A mark is announced when the file is added, and a cleaned copy can take its place."""
    import tkinter as tk
    from types import SimpleNamespace
    from sota_folio import app as window
    from sota_folio.jobs import early_watermarks
    from sota_folio.pdf.cleaner import gui
    from sota_folio.pdf.cleaner.core import find_watermarks, remove_watermarks

    plain, marked = folder / "plain.pdf", folder / "marked.pdf"
    make_pdf(plain, 12)
    with pymupdf.open(plain) as document:
        for page in document:
            page.insert_text((150, 500), "CONFIDENTIAL", fontsize=48, color=(.8, .8, .8))
        document.save(marked)
    assert early_watermarks(plain) == () and [(m.text, m.automatic) for m in early_watermarks(marked)] == [("CONFIDENTIAL", True)]
    assert early_watermarks(marked, SimpleNamespace(is_set=lambda: True)) is None

    root = tk.Tk()
    errors = []
    root.report_callback_exception = lambda kind, value, trace: errors.append(value)

    def texts(widget):
        found = []
        for child in widget.winfo_children():
            if child.winfo_class() in ("TLabel", "TButton"):
                found.append(str(child.cget("text")))
            found += texts(child)
        return found

    def find(widget, kind, text):
        for child in widget.winfo_children():
            if child.winfo_class() == kind and child.cget("text") == text:
                return child
            if found := find(child, kind, text):
                return found

    def button(widget, text):
        return find(widget, "TButton", text)

    with patch.object(window.messagebox, "showerror", lambda *a, **k: errors.append(a)):
        app = window.App(root)
        app.add_books([marked, plain])
        book = app.books[0]
        pump(root, lambda: book.marks)
        assert "watermark" in app.tree.item(str(id(book)))["text"]
        assert any("will remove it" in text for text in texts(app.result_area))
        assert find(app.result_area, "TCheckbutton", "Remove “CONFIDENTIAL”").instate(["selected"])
        # The page and the mark before and after appear, and pages can be turned.
        pump(root, lambda: app.pictures)
        page, parts = next(iter(app.pictures.values()))
        assert page.height() > 50 and len(parts) == 2
        button(app.result_area, "›").invoke()
        pump(root, lambda: len(app.pictures) == 2)
        assert "Page 2 of 12" in texts(app.result_area)
        # Redrawing the panel must also redirect a pending preview failure.
        with patch.object(app.background, "submit") as submit:
            app.view_mark(book, 0, 3)
            finished = submit.call_args.args[1]
            app.fill_result()
            submit.assert_called_once()
            finished(None, OSError())
            assert find(app.result_area, "Label", "No preview")
        assert "Save new file beside each book" in app.folder_button.cget("text")
        assert app.more_button.cget("text") == "▶  More options"
        app.more_button.invoke()
        assert app.more_button.cget("text") == "▼  Fewer options"

        # The message the cleaner prints reaches the list through the real reader.
        copy = folder / "marked_no-watermark.pdf"
        remove_watermarks(marked, find_watermarks(marked), copy)
        book.change(last_page="2")
        import io
        def said(kind):
            out = io.StringIO()
            with patch("sys.stdout", out):
                gui.tell_folio(kind, [(marked, copy)])
            child = io.BytesIO(b"unrelated output\r\n" + out.getvalue().encode())
            class Child:
                stdout = child
                def __enter__(self): return self
                def __exit__(self, *a): pass
            app.clean_tab._listen(Child())
        said("saved")
        pump(root, lambda: book.cleaned)
        assert book.path == marked and button(app.result_area, "Use cleaned copy")
        said("use")
        pump(root, lambda: book.path == copy and book.pages)
        assert len(app.books) == 2 and book.settings.last_page == "2"
        app.output_format.set("EPUB")
        app.format_changed()
        app.books[1].saved.add(".epub")
        app.convert()
        pump(root, lambda: app.job is None)
        assert (folder / "marked.epub").is_file(), book.error
        with ZipFile(folder / "marked.epub") as saved:
            assert b"no-watermark" not in saved.read("OEBPS/content.opf")
        button(app.result_area, "Use original again").invoke()
        assert book.path == marked and not book.saved
        pump(root, lambda: book.marks)
        with patch.object(app.background, "submit") as submit:
            app.view_mark(book, 0, 4)
            finished = submit.call_args.args[1]
            app.show(book)
            app.remove()
            finished((window.Image.new("RGB", (10, 10)), None, 12), None)
            assert book not in app.viewing and not app.pictures
            app.inspected(book, marked, (12, False, ""), None)
            submit.assert_called_once()
        pump(root, lambda: app.background.tasks.empty() and app.background.results.empty(), 20)
        assert not errors, errors
        app.close()


def test_preview_defaults(folder):
    """A tick from the opening pages still counts when the mark is rare in the full PDF."""
    from sota_folio.convert.pipeline import convert_book
    from sota_folio.jobs import early_watermarks

    source = folder / "opening.pdf"
    with pymupdf.open() as document:
        for n in range(12):
            page = document.new_page()
            page.insert_text((60, 100), f"Ordinary text on page {n + 1} stays in the converted file.")
            if n < 3:
                page.insert_text((80, 320), "DRAFT", fontsize=36, color=(.8,) * 3)
        document.save(source)
    book = model.Book(source, marks=early_watermarks(source))
    mark, = book.marks
    assert book.removes(mark)
    book.change(save_cleaned=True, language="English")
    report = convert_book(source, folder / "opening.epub", model.conversion_config(book, ".epub"))
    assert report["pdf_cleanup"]["removed_pages"] == [1, 2, 3]
    with pymupdf.open(report["pdf_cleanup"]["cleaned_pdf"]) as document:
        assert all("DRAFT" not in page.get_text() for page in document)
    # Failure to stage an optional copy must not discard the converted book.
    import shutil
    copy = shutil.copyfile

    def fail_pdf(src, dst, *args, **kwargs):
        if Path(src).name == "verified.pdf":
            Path(dst).write_bytes(b"incomplete")
            raise OSError("No space left")
        return copy(src, dst, *args, **kwargs)

    with patch.object(shutil, "copyfile", fail_pdf):
        output = folder / "retry.epub"
        report = convert_book(source, output, model.conversion_config(book, ".epub"))
    assert output.is_file() and "cleaned_pdf" not in report["pdf_cleanup"]
    assert any("cleaned PDF could not be saved" in w for w in report["warnings"])
    assert len(list(folder.glob("opening_no*"))) == 1
    book.choose_mark(mark, False)
    config = model.conversion_config(book, ".epub")
    assert not config["preview_marks"] and not config["remove_marks"]

    # Dark text in the same place later in the file rules out automatic removal.
    mixed = folder / "mixed.pdf"
    with pymupdf.open(source) as document:
        for n in range(3, 12):
            document[n].insert_text((80, 320), "DRAFT", fontsize=36, color=(.8,) * 3 if n < 8 else (0,) * 3)
        document.save(mixed)
    book = model.Book(mixed, marks=early_watermarks(mixed))
    book.change(save_cleaned=True, language="English")
    assert book.removes(book.marks[0])
    report = convert_book(mixed, folder / "mixed.epub", model.conversion_config(book, ".epub"))
    assert not report["pdf_cleanup"]["removed_pages"] and not list(folder.glob("mixed_no*"))
    assert any("No cleaned PDF was saved" in w for w in report["warnings"])
    for name, count in (("opening.epub", 0), ("retry.epub", 0), ("mixed.epub", 12)):
        with ZipFile(folder / name) as saved:
            body = b" ".join(saved.read(n) for n in saved.namelist() if n.endswith(".xhtml"))
        assert body.count(b"DRAFT") == count and body.count(b"Ordinary text") == 12


def test_marks_in_conversion(folder):
    """Ticked marks go during conversion, others stay, and a cleaned PDF is saved only on request."""
    from io import BytesIO
    from PIL import Image
    from sota_folio.convert.pipeline import convert_book
    from sota_folio.jobs import early_watermarks, mark_pictures
    from sota_folio.pdf.cleaner.core import find_watermarks

    plain, source = folder / "base.pdf", folder / "stamped.pdf"
    make_pdf(plain, 12)
    picture = BytesIO()
    Image.new("RGBA", (60, 20), (200, 30, 30, 120)).save(picture, "PNG")
    with pymupdf.open(plain) as document:
        for number, page in enumerate(document):
            page.insert_text((150, 500), "CONFIDENTIAL", fontsize=48, color=(.8, .8, .8))
            if number < 3:      # too rare in the whole file to be listed again
                page.insert_text((300, 600), "SAMPLE copy", fontsize=40, color=(.8, .8, .8))
            place = 700 if number == 9 else 760     # moved on a page the first look does not reach
            page.insert_image((450, place, 510, place + 20), stream=picture.getvalue())
        document.save(source)
    original = source.read_bytes()
    book = model.Book(source, pages=12)
    book.marks = early_watermarks(source)
    stamp = next(m for m in book.marks if not m.text)
    words = {m.text: m for m in book.marks if m.text}
    assert set(words) == {"CONFIDENTIAL", "SAMPLE copy"}
    page, parts, count = mark_pictures(source, stamp, 2, (184, 244), (256, 92))
    assert count == 12 and page.height <= 244 and [p.size for p in parts] == [(256, 92)] * 2
    assert parts[0].getpixel((128, 46)) != (255, 255, 255) == parts[1].getpixel((128, 46))

    assert mark_pictures(source, stamp, 10, (184, 244), (256, 92))[1]

    def convert(name):
        return convert_book(source, folder / name, model.conversion_config(book, Path(name).suffix))

    # Only the clear mark goes by default, and no extra file appears.
    book.change(first_page="2", last_page="4")
    report = convert("default.epub")
    assert report["pdf_cleanup"]["removed_pages"] == [2, 3, 4] and not list(folder.glob("stamped_no*"))
    for mark in (stamp, words["SAMPLE copy"]):
        book.choose_mark(mark, True)
    book.choose_mark(words["CONFIDENTIAL"], False)
    book.change(save_cleaned=True)
    report = convert("ticked.kfx")
    cleanup = report["pdf_cleanup"]
    assert cleanup["status"] == "verified" and cleanup["declined"] == 1 and not cleanup["not_found"], report
    copy = folder / "stamped_no-watermark.pdf"
    assert Path(cleanup["cleaned_pdf"]) == copy and source.read_bytes() == original
    # The kept copy is clean on every page, not only on the converted ones.
    with pymupdf.open(copy) as document:
        text = [page.get_text() for page in document]
    assert len(text) == 12 and all("CONFIDENTIAL" in t and "SAMPLE" not in t for t in text)
    assert not [m for m in find_watermarks(copy) if m.kind == "image"]
    assert json.loads(Path(report["report_path"]).read_text("utf8"))["pdf_cleanup"]["cleaned_pdf"] == copy.name
    assert Path(convert("again.epub")["pdf_cleanup"]["cleaned_pdf"]).name == "stamped_no-watermark-2.pdf"
    # A failed conversion leaves no cleaned PDF behind.
    with patch("sota_folio.convert.epub.cleanup.clean_epub", side_effect=ValueError("stop")):
        try:
            convert("failed.epub")
        except ValueError:
            pass
    assert len(list(folder.glob("stamped_no*"))) == 2


def test_window(folder):
    import tkinter as tk
    from sota_folio import app as window

    good, other, broken = folder / "good.pdf", folder / "other.pdf", folder / "broken.pdf"
    make_pdf(good)
    make_pdf(other)
    broken.write_bytes(b"not a pdf")
    root = tk.Tk()
    errors = []
    root.report_callback_exception = lambda kind, value, trace: errors.append(value)
    with patch.object(window.messagebox, "showerror", lambda *a, **k: errors.append(a)), \
            patch.object(window.messagebox, "showinfo", lambda *a, **k: errors.append(a)):
        app = window.App(root)
        root.geometry(f"{window.points(root, 690)}x{window.points(root, 480)}+20+20")
        root.update()
        app.output_format.set("EPUB")
        app.format_changed()
        # Check the actual Windows frame. A Tk default alone leaves WM_GETICON empty.
        hwnd = ctypes.c_void_p(int(root.tk.call("wm", "frame", root._w), 0))
        for kind in (0, 1):  # ICON_SMALL, ICON_BIG
            assert ctypes.windll.user32.SendMessageW(hwnd, 0x007F, kind, 0), "Missing window icon"
        app.receive_drop([str(good), str(good), str(other), str(broken), str(folder)])
        assert len(app.books) == 3 and "Skipped 1" in app.status.get()
        pump(root, lambda: all(b.pages or b.problem for b in app.books))
        assert [b.pages for b in app.books] == [3, 3, None] and app.books[2].problem
        app.show(app.books[0])
        app.books[0].change(first_page="1", last_page="2", language="English")
        app.toggle_more()
        app.fill_panel()
        app.books[1].change(language="English")
        app.convert()
        assert app.job and app.books[0].state == "waiting"
        pump(root, lambda: app.job is None)
        assert (folder / "good.epub").is_file() and (folder / "other.epub").is_file()
        with ZipFile(folder / "good.epub") as book:
            name = next(n for n in book.namelist() if n.endswith("source-map.json"))
            assert set(json.loads(book.read(name))["pages"]) == {"1", "2"}
        assert app.books[0].saved == {".epub"} == app.books[1].saved and not app.pending()
        # A changed choice makes only that book ready again, under a new name.
        app.books[1].change(join_paragraphs=False)
        app.show(app.books[1])
        assert app.pending() == [app.books[1]]
        app.convert()
        pump(root, lambda: app.job is None)
        assert len(list(folder.glob("other*.epub"))) == 2
        app.use_for_all(app.books[1])
        assert not app.books[0].settings.join_paragraphs and app.books[0].settings.last_page == "2"
        for tab in range(4):
            app.tabs.select(tab)
            root.update()
        app.open_settings()
        app.open_guide()
        app.compare(app.books[0], (1, 2))
        pump(root, lambda: app.background.tasks.empty() and app.background.results.empty(), 10)
        app.show(app.books[0])
        app.clear()
        assert not app.books
        assert not errors, errors
        app.close()


def main():
    # A window that never settles is a failure, not a wait. Use real screen scaling.
    faulthandler.dump_traceback_later(240, exit=True)
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp).resolve()
        with patch.dict(os.environ, LOCALAPPDATA=str(folder / "local")):
            test_settings(folder)
            test_results(folder)
            test_review_pair(folder)
            test_preferences(folder)
            test_wrapped_width()
            test_scroll_width()
            test_private_reports()
            test_plain_clean_page()
            test_cleaned_copy(folder)
            test_preview_defaults(folder)
            test_marks_in_conversion(folder)
            test_early_watermark(folder)
            test_window(folder)
    faulthandler.cancel_dump_traceback_later()
    print("Window checks passed.")


if __name__ == "__main__":
    main()
