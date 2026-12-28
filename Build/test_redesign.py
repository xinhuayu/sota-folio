"""Conversion and window regressions using only temporary synthetic documents."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import pymupdf

from Build.test_window import make_pdf, pump
from sota_folio import app, books
from sota_folio.convert.checks import without_personal_paths
from sota_folio.convert.epub.cleanup import clean_tree
from sota_folio.convert.pipeline import convert_book
from sota_folio.jobs import early_watermarks
from sota_folio.pdf.preprocess import prepared_pdf
from sota_folio.summary import conversion_summary


def body(path):
    with ZipFile(path) as archive:
        return "\n".join("".join(ET.fromstring(archive.read(n)).itertext())
                         for n in archive.namelist() if n.endswith(".xhtml"))


def buttons(parent, label):
    for child in parent.winfo_children():
        if isinstance(child, ttk.Button) and child.cget("text") == label:
            yield child
        yield from buttons(child, label)


class Redesign(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.source = self.folder / "source.pdf"
        self.output = self.folder / "result.epub"
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=temp.name))

    def marked(self, mixed=False):
        with pymupdf.open() as doc:
            for i in range(11 if mixed else 5):
                page = doc.new_page()
                page.insert_text((62, 140), f"Reading lesson number {i+1} teaches us about everyday events.")
                page.insert_text((60, 240), "DRAFT" if mixed else "oceanofpdf.com",
                                 fontsize=36 if mixed else 12, color=(.8,)*3 if i < 8 else (0,)*3)
            doc.save(self.source)
        return books.Book(self.source, marks=early_watermarks(self.source))

    def test_explicit_ink(self):
        book = self.marked(True)
        mark, = book.marks
        book.choose_mark(mark, False)
        book.choose_mark(mark, True)
        with prepared_pdf(self.source, books.conversion_config(book, ".epub")) as (path, info):
            self.assertEqual(info["removed_pages"], list(range(1, 9)), info)
            self.assertEqual(info["retained_pages"], [9, 10, 11])
            with pymupdf.open(path) as doc:
                self.assertEqual(["DRAFT" in p.get_text() for p in doc], [False]*8 + [True]*3)

    def test_cleaned_copy_no_overwrite(self):
        self.marked()
        other = self.folder / "other.pdf"
        other.write_bytes(b"reserved")
        for target in [self.source, other]:
            before = target.read_bytes()
            with self.assertRaises(FileExistsError):
                with prepared_pdf(self.source, {"save_cleaned_pdf": str(target)}):
                    pass
            self.assertEqual(target.read_bytes(), before)

    def test_declined_mark_survives_epub(self):
        book = self.marked()
        mark, = book.marks
        book.choose_mark(mark, False)
        convert_book(self.source, self.output, books.conversion_config(book, ".epub"))
        self.assertEqual(body(self.output).count("oceanofpdf.com"), 5)

    def test_private_paths(self):
        raw = {r"D:\Private Folder\secret.txt": [r"Failed at \\Host\Private Share\File.docx",
               "/home/private/data", "See https://example.org/path", "Lost D:/Secret Path/one.txt"]}
        saved = json.dumps(without_personal_paths(raw)).lower()
        for term in ("private", "secret", "host", "home"):
            self.assertNotIn(term, saved)
        self.assertIn("https://example.org/path", saved)
        self.assertEqual(without_personal_paths("../chapter.xhtml"), "../chapter.xhtml")
        for title in ("War / Peace, and other essays", "either/or", "/ˈfəʊlɪəʊ/ is how to say it"):
            self.assertEqual(without_personal_paths(title), title)
        for path in ("/c/Users/someone/book.pdf", "/Users/someone/book.pdf"):
            self.assertEqual(without_personal_paths("Failed at " + path), "Failed at [local path]")

    def test_page_cleanup(self):
        with pymupdf.open() as doc:
            for i in range(3):
                p = doc.new_page()
                p.insert_text((72, 65), "Running title", fontsize=9)
                p.insert_text((72, 140), "The actual chapter" if not i else "ndently of other factors.", fontsize=12)
                p.insert_text((72, 158), "We study ordinary examples in which the results depend on the reader.", fontsize=12)
                p.insert_text((72, 176), "The experiment proceeds indepe-" if not i else "This is the last line.", fontsize=12)
                p.insert_text((72, 702), "[1] A small footnote.", fontsize=8)
                p.insert_text((72, 766), f"Page {i+1} of 3", fontsize=10)
            doc.save(self.source)
        report = convert_book(self.source, self.output, {"ocr_language":"en-US", "remove_footnotes": True})
        self.assertEqual(report["removed_footnote_lines"], 3)
        self.assertEqual(report["removed_footnotes"], {n: ["[1] A small footnote."] for n in (1, 2, 3)})
        self.assertTrue(any("[1, 2, 3]" in w and "page notes" in w for w in report["warnings"]))
        self.assertIn("Pages 1, 2, 3 · [1] A small footnote.", conversion_summary(report))
        result = body(self.output)
        for fragment in ("Running title", "small footnote", "Page 1 of 3", "Page 2 of 3"):
            self.assertNotIn(fragment, result)
        self.assertIn("independently", result)
        self.assertIn("actual chapter", result)
        kept = self.folder / "kept.epub"
        self.assertFalse(books.Settings().remove_footnotes)
        convert_book(self.source, kept, {})
        self.assertEqual(body(kept).count("small footnote"), 3)

    def test_kfx_readback(self):
        from sota_folio.convert.kfx.writer import _run
        with pymupdf.open() as doc:
            for i in range(4):
                page = doc.new_page()
                page.insert_text((72, 64), "Recurrent running head", fontsize=9)
                if not i % 2:
                    page.insert_text((72, 120), f"Chapter {1+i//2}", fontsize=20)
                page.insert_textbox((72, 154, 490, 500), "The text of a genuine paragraph continues "
                                    "across these lines in the original book. " * 6, fontsize=12)
                page.insert_text((72, 700), "[1] Printed page note.", fontsize=8)
                page.insert_text((72, 766), f"Page {i+1} of 4", fontsize=10)
            doc.set_toc([[1, "Chapter 1", 1], [1, "Chapter 2", 3]])
            doc.save(self.source)
        output = self.folder / "chapter.kfx"
        report = convert_book(self.source, output, {"ocr_language": "en-US", "remove_footnotes": True})
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["removed_footnote_lines"], 4)
        self.assertFalse(report["validation"]["missing_contents_entries"])
        _run("convert", "--quiet", output, self.output)
        text = body(self.output)
        self.assertEqual(text.count("genuine paragraph"), 24)
        for fragment in ("Recurrent running", "Printed page note", "of 4"):
            self.assertNotIn(fragment, text)

    def test_epub_cleanup(self):
        tree = ET.fromstring("""<body><p>We study long-
term changes indepe-</p><p>ndently.</p>
<p>这是一个内容比较长的中文段落，用来验证跨行排版的时候，</p><p>正文可以正常衔接。</p>
<p>Do not break this indepe-</p><p id="anchor">ndent target</p>
<table><tr><td><p>indepe-</p><p>ndent cells</p></td></tr></table></body>""")
        clean_tree(tree)
        self.assertEqual(tree[0].text, "We study long-term changes independently.")
        self.assertIn("时候，正文", tree[1].text)
        self.assertIsNotNone(tree.find(".//*[@id='anchor']"))
        self.assertEqual(len(tree.findall(".//td/p")), 2)

    def test_cleanup_button(self):
        make_pdf(self.source)
        convert_book(self.source, self.output)
        original = self.output.read_bytes()
        root = tk.Tk()
        root.withdraw()
        window = app.App(root)
        self.addCleanup(window.close)
        with patch.object(window.clean_tab, "_choose", return_value=((self.output,), self.folder)), \
             patch.object(window, "show_text") as summary:
            window.clean_tab.repair_epubs()
            pump(root, lambda: window.job is None)
            copies = [p for p in self.folder.glob("*.epub") if p != self.output]
            self.assertEqual(len(copies), 1, summary.call_args)
            self.assertIn("ordinary English", body(copies[0]))
            self.assertEqual(original, self.output.read_bytes())

    def test_stamps_and_citations(self):
        from sota_folio.pdf.watermarks import find_pdf_watermarks
        with pymupdf.open() as doc:
            for n in range(4):
                p = doc.new_page()
                for y, value in [(40, "Downloaded from https://sample.invalid"),
                                 (54, "2026-01-12 09:10"), (120, "Downloaded from www.census.example"),
                                 (134, "3 May 2021"), (155, "A chapter on historical dates."),
                                 (190, "July 15, 1854"), (240, "Personal copy stamp"),
                                 (270, f"Evidence for claim {n} follows in this section."),
                                 (305, "Downloaded from https://data.example.org/study")]:
                    p.insert_text((70, y), value)
            doc.save(self.source)
        found = find_pdf_watermarks(self.source)
        self.assertIn("Personal copy stamp", [x["text"] for x in found])
        book = books.Book(self.source)
        book.change(exact_watermark="Personal copy stamp")
        self.assertNotIn("exact_watermark", books.shared_values(book.settings))
        report = convert_book(self.source, self.output, books.conversion_config(book, ".epub"))
        result = body(self.output)
        for stamp in ("sample.invalid", "2026-01-12", "Personal copy stamp"):
            self.assertNotIn(stamp, result)
        self.assertIn("July 15, 1854", result)
        for citation in ("data.example.org", "www.census.example", "3 May 2021"):
            self.assertEqual(result.count(citation), 4)
        self.assertEqual(report["removed_notice_text"][1][:2],
                         ["Downloaded from https://sample.invalid", "2026-01-12 09:10"])
        self.assertIn("Pages 1, 2, 3, 4 · 2026-01-12 09:10", conversion_summary(report))
        kept = self.folder / "kept.epub"
        convert_book(self.source, kept, {"remove_watermark": False})
        self.assertIn("sample.invalid", body(kept))
        self.assertIn("2026-01-12", body(kept))

    def test_epub_notice_blocks(self):
        tree = ET.fromstring("""<html><body>
            <div>Downloaded from https://oceanofpdf.com</div><p>2025-06-01</p>
            <p>Downloaded from www.census.example</p><p>3 May 2021</p><p>Ordinary text.</p>
            <p>下载自：oceanofpdf.com</p><p>Download date: 2025/06/01</p>
            <p>July 15, 1854</p><p>2025-05-02</p>
            <p id="ref">Reading Copy</p><p>Reading Copy stays here.</p>
            <div>Downloaded from https://example.org<img src="chart.jpg"/></div>
            <table><tr><td><p>2025-06-01</p></td></tr></table>
            <p>See the original record downloaded from https://example.org</p>
        </body></html>""")
        clean_tree(tree, marker="Reading Copy")
        self.assertIsNotNone(tree.find(".//*[@id='ref']"))
        self.assertIsNotNone(tree.find(".//img"))
        labels = [x.text for x in tree.find('body')]
        self.assertNotIn("Download date: 2025/06/01", labels)
        self.assertNotIn("2025-06-01", labels)
        self.assertNotIn("下载自：oceanofpdf.com", labels)
        self.assertIn("Downloaded from www.census.example", labels)
        self.assertIn("3 May 2021", labels)
        self.assertIn("July 15, 1854", labels)
        self.assertIn("2025-05-02", labels)
        self.assertIn("Reading Copy stays here.", labels)
        self.assertIn("2025-06-01", "".join(tree.find(".//table").itertext()))

    def test_windows_partial_output(self):
        import subprocess
        from sota_folio.pdf import scanner
        def incomplete(command, **kwargs):
            folder = Path(command[-2])
            folder.mkdir(exist_ok=True)
            row = dict(text="A valid line from the first page.", x=5, y=9, right=180, bottom=30)
            (folder / "1.json").write_text(json.dumps([row]))
            (folder / "2.json").write_text("incomplete")
            raise subprocess.TimeoutExpired(command, 30)
        with pymupdf.open() as doc, patch.object(scanner, "run_worker", side_effect=incomplete), \
             patch.object(scanner, "_paddle_pages", return_value={2: ["recovered"]}) as fallback:
            doc.new_page()
            doc.new_page()
            stats = {}
            with patch.object(scanner, "preferred_engine", return_value="windows"):
                result = scanner.local_ocr(doc, [1,2], "en-US", stats=stats, clean_background=False)
            self.assertEqual(stats["windows_failed"], [2])
            self.assertEqual(fallback.call_args.args[1], [2])
            self.assertEqual(result[2], ["recovered"])
            self.assertTrue(result[1][0]["text"].startswith("A valid line"))

    def test_bad_line_keeps_page(self):
        from sota_folio.pdf import paddle_worker, scanner
        good = dict(text="A valid line from the first page.", x=5, y=9, right=180, bottom=30)
        flat = dict(good, text="No width", right=5)
        bad = [flat, {}, None, dict(good, x=None), dict(good, right="unknown"),
               dict(good, text=None), dict(good, y=float("nan")), dict(good, bottom=float("inf"))]
        good["words"] = [None, {}, dict(flat, text="lost"), dict(good, text="valid")]
        def windows(command, **kwargs):
            folder = Path(command[-2])
            folder.mkdir(exist_ok=True)
            (folder / "1.json").write_text(json.dumps([good, *bad]))
        def paddle(command, **kwargs):
            (Path(command[-1]) / "1.json").write_text(json.dumps(
                dict(rows=[good, *bad], stats=dict(uncertain=0, retried=0, changed=0))))
        (self.folder / "small_det.onnx").touch()
        with pymupdf.open() as doc, patch.object(paddle_worker, "PACK", self.folder):
            doc.new_page()
            for engine, worker in (("windows", windows), ("paddle", paddle)):
                stats = {}
                with patch.object(scanner, "run_worker", side_effect=worker):
                    result = scanner.local_ocr(doc, [1], "en-US", engine=engine, stats=stats, clean_background=False)
                self.assertEqual([r["text"] for r in result[1]], [good["text"]], engine)
                self.assertEqual(stats["lines_skipped"], [1])
                if engine == "windows":
                    self.assertEqual(stats["word_positions_skipped"], [1])
                    self.assertEqual([w["text"] for w in result[1][0]["words"]], ["valid"])

    def test_display_initial_above_page(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((20, 89), "Q", fontsize=96)
            page.insert_text((100, 76), "uestion for Discussion", fontsize=32)
            page.insert_text((60, 180), "This article starts with a question for our readers.")
            doc.save(self.source)
        report = convert_book(self.source, self.output, {"ocr_language": "en-US"})
        self.assertIn("Question for Discussion", body(self.output))
        self.assertFalse(any("Main text" in w for w in report["warnings"]))

    def test_ambiguous_initial(self):
        from sota_folio.pdf.converter import capital_is_word
        for tail in ("part of this", "way to work", "side of beef"):
            self.assertTrue(capital_is_word("A", tail, None, {}))
        for tail in ("part from this", "way from town", "side from that"):
            self.assertFalse(capital_is_word("A", tail, None, {}))

    def test_top_margin_roman_chapters_and_distinct_citations(self):
        labels = ["Chapter " + number for number in ("I", "II", "III", "IV", "V", "VI")]
        with pymupdf.open() as doc:
            for i, label in enumerate(labels):
                page = doc.new_page(width=490, height=730)
                page.insert_text((60, 85), label, fontsize=21)
                page.insert_textbox(pymupdf.Rect(60, 145, 430, 560),
                                    f"Study number {i}. " + "The surveys compare local conditions. " * 9)
                page.insert_text((60, 682), f"Downloaded from https://data.example.org/study-{i}", fontsize=9)
            doc.save(self.source)
        convert_book(self.source, self.output, {"ocr_language": "en-US"})
        with ZipFile(self.output) as archive:
            nav = ET.fromstring(archive.read("OEBPS/nav.xhtml"))
            self.assertEqual([a.text for a in nav.findall(".//{*}a")], labels)
        text = body(self.output)
        for i in range(len(labels)):
            self.assertIn(f"data.example.org/study-{i}", text)

    def test_no_recognized_text_blocks_copy(self):
        from sota_folio.pdf import converter
        with pymupdf.open() as doc:
            page = doc.new_page()
            for y in range(100, 400, 28):
                page.insert_text((50, y), "The paragraph contains ordinary printed text.")
            pix = page.get_pixmap()
            doc.delete_page(0)
            for _ in range(2):
                page = doc.new_page()
                page.insert_image(page.rect, pixmap=pix)
            doc.save(self.source)
        with patch.object(converter, "local_ocr", return_value={}):
            for suffix in (".epub", ".kfx", ".azw3"):
                dest = self.output.with_suffix(suffix)
                report = convert_book(self.source, dest, {"ocr_language": "en-US"})
                self.assertTrue(dest.is_file())
                self.assertEqual(books.result_state(report), "Needs review")
                self.assertFalse(app.can_copy(report))
                self.assertIn((1, 2), [c.pages for c in books.things_to_check(report)])
            report = convert_book(self.source, self.folder / "pictures.epub", {"ocr": "off", "ocr_language": "und",
                                                                                 "keep_full_page_scans": True})
            self.assertFalse(report["ocr_no_text"])

    def test_report_custom_paths(self):
        for path in ("/srv/shared/Research/Book.pdf", "/custom/data/file", "/My Books/private.pdf", "/Books and/or/private.pdf", "/Books either/or/private.pdf", "/Folder output/results.txt", "file:///home/user/file"):
            self.assertEqual(without_personal_paths("Unable to open " + path), "Unable to open [local path]")
        for text in ("choose /one of the and/or, two", "pick /one or the either/or choice",
                     "the /input and output/results table", "Use /one and/or.",
                     "Removed: either /both of the and/or options here",
                     "pronounced /kat.o/ in the north and then more text", "See /2.5 mg and/or 3",
                     "War / Peace", "OEBPS/Images/a.jpg", "https://example.org/a/b"):
            self.assertEqual(without_personal_paths(text), text)

    def test_result_layout(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.geometry("225x210")
        app.action_row(root, [(label, lambda: None) for label in ("Preview", "Show file", "Details")], 5)
        root.columnconfigure(0, weight=1)
        root.update_idletasks()
        details = next(buttons(root, "Details"))
        self.assertGreater(int(details.grid_info()["row"]), 0)
        self.assertLessEqual(details.winfo_x() + details.winfo_width(), root.winfo_width())
        name = "Long title repeated " * 20 + "2026.epub"
        short = app.fit_name(name, 25, len)
        self.assertLessEqual(len(short), 25)
        self.assertIn("…", short)
        self.assertTrue(short.endswith("2026.epub"))
        self.assertEqual(app.fit_name(name, 500, len), name)
        checks = books.things_to_check(dict(download_lines_removed={1: 1}, margin_cleanup_pages=[1, 3]))
        self.assertEqual([c.pages for c in checks], [(1,)])

    def test_margin_cleanup_is_in_details_only(self):
        from sota_folio.summary import conversion_summary
        report = dict(margin_cleanup_pages=[1, 3], output_bytes=1024)
        self.assertEqual(books.things_to_check(report), [])
        self.assertIn("Running headers or page numbers removed on PDF pages 1, 3", conversion_summary(report))

    def test_total_ocr_failure(self):
        import subprocess
        from sota_folio.pdf import scanner
        def scans(digital):
            with pymupdf.open() as doc:
                page = doc.new_page()
                page.insert_text((60, 150), "The first paragraph has ordinary readable text. " * 2)
                pix = page.get_pixmap()
                if not digital:
                    doc.delete_page(0)
                for _ in range(2):
                    page = doc.new_page()
                    page.insert_image(page.rect, pixmap=pix)
                doc.save(self.source)
        broken = subprocess.CalledProcessError(1, "worker", stderr="crashed")
        settings = {"ocr_language": "en-US", "ocr_engine": "windows"}
        with patch.object(scanner, "run_worker", side_effect=broken):
            scans(digital=False)
            for config in (settings, {"ocr_engine": "windows"}):
                with self.assertRaisesRegex(ValueError, "recognition stopped working"):
                    convert_book(self.source, self.output, config)
                self.assertFalse(self.output.exists())
            scans(digital=True)
            report = convert_book(self.source, self.output, settings)
        self.assertEqual(report["retained_image_only_pages"], [2, 3])
        self.assertTrue(any("Text recognition stopped working" in w for w in report["warnings"]))
        self.assertIn("first paragraph", body(self.output))

    def test_blank_is_not_a_failure(self):
        from sota_folio.pdf import scanner
        def nothing(command, **kwargs):
            folder = Path(command[-2])
            folder.mkdir(exist_ok=True)
            (folder / "1.json").write_text("[]")
        with pymupdf.open() as doc, patch.object(scanner, "run_worker", side_effect=nothing):
            doc.new_page()
            self.assertEqual(scanner.local_ocr(doc, [1], "en-US", engine="windows", clean_background=False), {})

    def test_one_bad_scan(self):
        from sota_folio.pdf import converter
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((60, 150), "The first paragraph has ordinary readable text. " * 2)
            pix = page.get_pixmap()
            page = doc.new_page()
            page.insert_image(page.rect, pixmap=pix)
            page = doc.new_page()
            page.insert_text((60, 150), "The final paragraph survives.")
            doc.save(self.source)
        def no_text(doc, pages, language, **options):
            options["stats"]["windows_failed"] = [2]
            return {}
        with patch.object(converter, "local_ocr", side_effect=no_text):
            report = convert_book(self.source, self.output, {"ocr_language":"en-US"})
        self.assertIn(2, report["retained_image_only_pages"])
        self.assertTrue(any("incomplete data" in x and "[2]" in x for x in report["warnings"]))
        self.assertIn("final paragraph", body(self.output))

    def test_dropped_capital_and_contents_parent(self):
        with pymupdf.open() as doc:
            for title in ["Dedication", "Contents", "First Chapter", "Second Chapter"]:
                p = doc.new_page()
                p.insert_text((64, 120), title, fontsize=20)
                p.insert_text((64, 241), "T", fontsize=42)
                p.insert_text((91, 225), "he first line has a dropped capital.", fontsize=12)
                p.insert_text((91, 241), "Here is the second line.", fontsize=12)
            doc.set_toc([[1,"Dedication",1],[1,"Contents",2],[2,"First Chapter",3],[2,"Second Chapter",4]])
            doc.save(self.source)
        report=convert_book(self.source, self.output, {"ocr_language":"en-US"})
        self.assertIn("The first line", body(self.output))
        self.assertEqual([h["level"] for h in report["headings"]], [1,1,1])

    def test_dropped_capital_below_first_line(self):
        """The first line can start a fraction of a point above the letter."""
        from sota_folio.pdf import converter as c
        def line(text, x, y, size):
            return dict(text=text, x=x, y=y, right=x+(25 if size > 20 else 200), bottom=y+size, size=size, words=[])
        with pymupdf.open() as doc:
            page = doc.new_page(width=500, height=800)
            for above in (-3, 0, .1, 2):
                rows = [line("T", 60, 200, 38), line("he decision tree is", 87, 200-above, 10),
                        line("and metaphysicians agree", 87, 213-above, 10),
                        line("on several points here.", 87, 226-above, 10),
                        line("The next full line of text.", 60, 240, 10)]
                found = [r["text"] for r in c.page_lines(page, dict(_ocr_lines={1: rows}))]
                self.assertEqual(found[:3], ["The decision tree is", "and metaphysicians agree",
                                             "on several points here."], above)

    def test_space_after_dropped_capital(self):
        from sota_folio.pdf import converter as c
        def line(text, x, y, size):
            return dict(text=text, x=x, y=y, right=x+(25 if size > 20 else 200), bottom=y+size, size=size, words=[])
        prose = [line("Some of the birds were here and they were curious ones.", 60, 400, 10),
                 line("See how the round stone and the late bout ended for Abbott.", 60, 420, 10)]
        french = [line("On pense que pres de lors il y a des birds curious.", 60, 400, 10)]
        cases = [("I", "once sat down", "I once sat down", []), ("A", "good number", "A good number", []),
                 ("A", "curious thing", "A curious thing", prose), ("A", "curious thing", "Acurious thing", french),
                 ("A", "round the house", "Around the house", prose), ("A", "bout that time", "About that time", prose),
                 ("A", "belard wrote", "Abelard wrote", prose), ("A", "bbott wrote", "Abbott wrote", prose),
                 ("A", "s philosophers", "As philosophers", prose), ("I", "t is late", "It is late", prose),
                 ("I", "saac ate", "Isaac ate", prose), ("T", "he stone", "The stone", prose)]
        with pymupdf.open() as doc:
            page = doc.new_page(width=500, height=800)
            for letter, rest, wanted, others in cases:
                rows = [line(letter, 60, 200, 30), line(rest, 85, 200, 10), line("next line of text", 85, 213, 10)]
                found = [r["text"] for r in c.page_lines(page, dict(_ocr_lines={1: rows + others}))]
                self.assertIn(wanted, found)

    def test_roman_chapters(self):
        from sota_folio.pdf import converter as c
        with pymupdf.open() as doc:
            for title in ("Contents", "CHAPTER I", "Chapter II", "Chapter III. The Mills", "CHAPTER IV", "Index"):
                doc.new_page().insert_text((70, 100), title)
            found = c.spelled_chapters(doc, {}, range(1, 7))
            self.assertEqual([h["title"] for h in found],
                             ["Contents", "Chapter I", "Chapter II", "Chapter III. The Mills", "Chapter IV", "Index"])
            self.assertFalse(c.spelled_chapters(doc, {}, [1, 2, 6]))

    def test_scanner_outline_and_notes(self):
        from sota_folio.pdf import converter as c
        def line(text, y, x=50, size=12):
            return dict(text=text, x=x, y=y, right=x+90, bottom=y+size, size=size, words=[])
        with pymupdf.open() as doc:
            for _ in range(15):
                doc.new_page(width=500, height=800)
            toc = [[1, str(p-1), p] for p in range(2, 16)]
            rows = {1:[line("第一编 起点", 80), line("第一章 甲……1", 110),
                       line("第二章 乙……", 720), line("8", 720, 400)],
                    2:[line("第一章", 100), line("甲", 121)], 9:[line("第二章 乙", 100)]}
            cfg = dict(_ocr_lines=rows, remove_footnotes=True)
            pages = set(range(1,16))
            outline = c.numbered_outline(doc, cfg, pages, toc, [])
            self.assertEqual([(h["level"],h["page"]) for h in outline], [(1,2),(2,2),(2,9)])
            rows[9] = []
            self.assertIsNone(c.numbered_outline(doc, cfg, pages, toc, []))
            notes = [line("正文", 400), line("① source", 710), line("② comment", 727)]
            self.assertEqual(len(c.footnote_rows(doc[1], notes, set(), cfg)), 2)
            notes[-1]["text"] = "资料来源：调查"
            self.assertFalse(c.footnote_rows(doc[1], notes, set(), cfg))

    def test_decorated_chapter_and_split_citation(self):
        from sota_folio.pdf import converter as c
        def line(text, y, x, size):
            return dict(text=text, x=x, y=y, right=x+60, bottom=y+size, size=size, words=[])
        with pymupdf.open() as doc:
            page = doc.new_page(width=500, height=800)
            rows = [line("第四章", 100, 220, 18), line("<m123", 108, 15, 5),
                    line("结构", 130, 220, 18), line("正文", 250, 60, 12),
                    line("正文", 300, 60, 12), line("正文", 600, 60, 12),
                    line("Publisher 1992", 720, 86, 11), line("①", 722, 70, 8)]
            cfg = dict(_ocr_lines={1: rows}, remove_footnotes=True)
            self.assertEqual(c.heading_match(c.page_lines(page,cfg), "第四章 结构"), (0,2))
            self.assertEqual(len(c.footnote_rows(page,rows,set(),cfg)),2)
            rows.extend([line("881二、社会结构00046", 340, 65, 16),
                         line("三、发展规划2030", 400, 65, 16)])
            titles = [r["text"] for r in c.page_lines(page,cfg)]
            self.assertIn("二、社会结构", titles)
            self.assertIn("三、发展规划2030", titles)
            cfg["remove_footnotes"] = False
            self.assertFalse(c.footnote_rows(page,rows,set(),cfg))

    def test_sparse_chart(self):
        from sota_folio.pdf.illustrations import include_axis
        band = pymupdf.Rect(10, 190, 420, 330)
        trimmed = pymupdf.Rect(10, 284, 420, 330)
        rows = [dict(text=str(100-i*10), right=75, y=200+30*i, bottom=210+30*i) for i in range(4)]
        self.assertLess(include_axis(trimmed, band, rows).y0, 200)
        self.assertEqual(include_axis(trimmed, band, rows[:2]), trimmed)

    def test_split_figure_label(self):
        from sota_folio.pdf import converter as c
        with pymupdf.open() as doc:
            page = doc.new_page()
            rows = [dict(text="图", x=138, right=150, y=460, bottom=472, size=12, words=[]),
                    dict(text="4-1 图例说明", x=146, right=340, y=460, bottom=472, size=12, words=[])]
            lines = c.page_lines(page, dict(_ocr_lines={1: rows}))
            self.assertEqual([r["text"] for r in lines], ["图4-1 图例说明"])

    def test_format_results(self):
        b = books.Book(self.source)
        for suffix in (".epub", ".kfx"):
            b.report = b.reports[suffix] = dict(output=str(self.source.with_suffix(suffix)), status="passed")
            b.saved.add(suffix)
        b.state, b.last_format = "failed", ".azw3"
        self.assertEqual(books.status_text(b, ".epub"), "Verified")
        self.assertEqual(books.review_pair([b], b), (self.source.with_suffix(".epub"), self.source))
        b.reset(".kfx")
        self.assertTrue(b.report_for(".epub"))
        self.assertIsNone(b.report_for(".kfx"))
        self.assertFalse(app.can_copy(dict(saved_sha256="a", status="needs review")))

    def test_queue_remove_clear_and_undo(self):
        root = tk.Tk()
        window = app.App(root)
        self.addCleanup(window.close)
        errors = []
        root.report_callback_exception = lambda kind, value, trace: errors.append(value)
        w, h = root.minsize()
        root.geometry(f"{w}x{h}")
        root.update()
        paths = [self.folder / (name + ".txt") for name in "abcd"]
        for path in paths:
            path.write_text("Keep this text.", encoding="utf8")
        def actions_visible(expected):
            root.update()
            for button in (window.remove_button, window.clear_button):
                self.assertEqual(bool(button.winfo_ismapped()), expected)
                if expected:
                    self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())

        actions_visible(False)
        self.assertEqual(window.remove_button.cget("text"), "Remove selected book(s)")
        self.assertEqual(window.clear_button.cget("text"), "Clear all books")
        window.add_books(paths[:2])
        a, b = window.books
        actions_visible(False)
        a.change(language="English")
        window.show(a)
        actions_visible(True)
        window.add_books(paths[2:3])
        c = window.shown
        actions_visible(False)
        b.state = "failed"
        window.conversion_finished([a, b], ".epub")
        b.state = "ready"
        self.assertIs(window.shown, c)
        window.remove()
        window.clear()
        self.assertEqual(window.books, [a, b, c])
        window.show(c)
        window.remove_button.invoke()
        actions_visible(False)
        self.assertEqual(window.books, [a, b])
        self.assertIs(window.shown, a)
        self.assertEqual(a.settings.language, "English")
        self.assertTrue(window.undo_button.winfo_ismapped())
        window.undo_button.invoke()
        self.assertIs(window.shown, c)
        window.receive_drop([str(p) for p in paths])
        d = window.books[-1]
        actions_visible(False)
        # Click a row, then Ctrl-click a nonadjacent row.
        def click(book, state=0):
            x, y, width, height = window.tree.bbox(str(id(book)))
            for event in ("<ButtonPress-1>", "<ButtonRelease-1>"):
                window.tree.event_generate(event, x=x+30, y=y+height//2, state=state)
            root.update()

        click(b)
        click(d, 4)
        actions_visible(True)
        self.assertEqual(window.selected_books(), [b, d])
        window.remove_button.invoke()
        actions_visible(False)
        self.assertEqual(window.books, [a, c])
        window.undo_button.invoke()
        actions_visible(False)
        self.assertEqual(window.books, [a, b, c, d])
        click(a)
        click(c, 1)
        self.assertEqual(window.selected_books(), [a, b, c])
        window.tree.selection_remove(window.tree.selection())
        actions_visible(False)
        click(b)
        c.state = "working"
        window.refresh()
        self.assertTrue(window.clear_button.instate(["disabled"]))
        window.clear()
        self.assertEqual(window.books, [a, b, c, d])
        c.state = "ready"
        window.refresh()
        window.clear_button.invoke()
        actions_visible(False)
        self.assertEqual(window.books, [])
        window.undo_button.invoke()
        actions_visible(False)
        self.assertEqual(window.books, [a, b, c, d])
        self.assertIs(window.shown, b)
        window.show(a)
        window.tree.selection_set(str(id(d)))
        window.remove_button.invoke()
        self.assertEqual(window.books, [a, b, c])
        window.add_books([paths[3]])
        window.undo_button.invoke()
        root.update()
        self.assertEqual([book.path for book in window.books], paths)
        self.assertEqual(window.tree.get_children(), tuple(str(id(book)) for book in window.books))
        self.assertTrue(all(path.read_text() == "Keep this text." for path in paths))
        self.assertFalse(errors, errors)

    def test_queue_undo_during_inspection(self):
        root = tk.Tk()
        root.withdraw()
        window = app.App(root)
        self.addCleanup(window.close)
        with patch.object(window, "inspect") as inspect, patch.object(window, "look"):
            window.add_books([self.source])
            book = window.shown
            book.change(first_page="3", last_page="7")
            window.show(book)
            window.clear()
            window.inspected(book, self.source, (10, True, "Scan"), None)
            self.assertIsNone(window.shown)
            window.undo_removal()
            self.assertEqual(inspect.call_count, 2)
            window.inspected(book, self.source, (10, True, "Scan"), None)
            self.assertIs(window.shown, book)
            self.assertEqual((book.pages, book.settings.first_page, book.settings.last_page), (10, "3", "7"))
            root.update_idletasks()

    def test_window_review_override(self):
        make_pdf(self.source)
        root = tk.Tk()
        root.withdraw()
        window = app.App(root)
        self.addCleanup(window.close)
        window.output_format.set("EPUB")
        window.format_changed()
        window.add_books([self.source])
        b, = window.books
        pump(root, lambda: b.pages and b.marks is not None)
        window.convert()
        pump(root, lambda: window.job is None)
        report = b.report_for(".epub")
        report.update(status="needs review", warnings=["Check navigation.", "Kindle copy skipped. Review first."],
                      kindle_skipped="Review first.")
        self.assertFalse(app.can_copy(report))
        self.assertFalse(app.can_copy(dict(report, status="failed"), allow_review=True))
        self.assertFalse(app.can_copy(dict(report, saved_sha256=""), allow_review=True))
        window.fill_panel()
        def click():
            button, = buttons(window.result_area, "Copy to Kindle anyway")
            button.invoke()
        docs = self.folder / "usb" / "documents"
        docs.mkdir(parents=True)
        device = dict(id="test", kind="folder", path=str(docs))
        saved = Path(report["output"])
        original = saved.read_bytes()
        with patch.object(window, "choose_kindle", return_value=device) as choose, \
             patch.object(app.messagebox, "askyesno", side_effect=[False, True, True]) as confirm, \
             patch("sota_folio.kindle.transfer.discover_kindles", return_value=[device]):
            click()
            choose.assert_not_called()
            self.assertIn("Check navigation.", confirm.call_args.args[1])
            self.assertEqual(confirm.call_args.kwargs["default"], "no")
            saved.write_bytes(b"changed")
            click()
            pump(root, lambda: window.job is None)
            self.assertFalse((docs.parent / "EPUB Books").exists())
            saved.write_bytes(original)
            click()
            pump(root, lambda: window.job is None)
            result = b.report_for(".epub")
            self.assertTrue(result.get("kindle_verified"), result)
            self.assertEqual(Path(result["kindle_copy"]).read_bytes(), original)
            self.assertEqual(result["status"], "needs review")
            self.assertIn("Check navigation.", result["warnings"])
            self.assertNotIn("kindle_skipped", result)
            self.assertTrue(json.loads(Path(result["report_path"]).read_text("utf8"))["kindle_review_override"])
            self.assertFalse(list(buttons(window.result_area, "Copy to Kindle anyway")))
            self.assertEqual(confirm.call_count, 3)

    def test_window_copy_retry(self):
        make_pdf(self.source)
        root = tk.Tk()
        root.withdraw()
        window = app.App(root)
        self.addCleanup(window.close)
        window.output_format.set("EPUB")
        window.format_changed()
        window.add_books([self.source])
        b, = window.books
        pump(root, lambda: b.pages and b.marks is not None)
        self.assertNotIn("sampled", b.inspection)
        window.convert()
        pump(root, lambda: window.job is None)
        report = b.report_for(".epub")
        self.assertTrue(app.can_copy(report), b.error or report)
        self.assertNotIn("%", app.size_summary(report))
        self.assertIn("→", app.size_summary(report))
        with patch.object(window, "show_text") as details:
            for button in buttons(window.result_area, "Details"):
                button.invoke()
            details.assert_called_once()
            self.assertIn("Output size", details.call_args.args[1])
        saved = Path(report["output"])
        docs = self.folder / "usb" / "documents"
        docs.mkdir(parents=True)
        device = dict(id="test", kind="folder", path=str(docs))
        with patch.object(window, "choose_kindle", return_value=device), \
             patch("sota_folio.convert.pipeline.convert_book", side_effect=AssertionError("reconverted")), \
             patch("sota_folio.kindle.transfer.discover_kindles", return_value=[device]):
            with patch("sota_folio.kindle.transfer.copy_to_kindle", side_effect=OSError("offline")):
                window.copy_saved(b)
                pump(root, lambda: window.job is None)
                self.assertEqual(books.status_text(b, ".epub"), "Copy failed")
            original = saved.read_bytes()
            saved.write_bytes(b"changed")
            window.copy_saved(b)
            pump(root, lambda: window.job is None)
            self.assertFalse((docs.parent / "EPUB Books" / saved.name).exists())
            saved.write_bytes(original)
            window.copy_saved(b)
            pump(root, lambda: window.job is None)
            result = b.report_for(".epub")
            self.assertTrue(result.get("kindle_verified"), result)
            self.assertNotIn("kindle_error", result)
            self.assertEqual(Path(result["kindle_copy"]).read_bytes(), saved.read_bytes())


if __name__ == "__main__":
    unittest.main()
