"""End-to-end safeguards for cleanup, recognition, read-back and transfer."""
import json
import re
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import pymupdf as pdf

from sota_folio.app import copy_report, result_state
from sota_folio.convert.pipeline import convert_book
from sota_folio.convert.kfx import writer
from sota_folio.kindle import transfer
from sota_folio.pdf.cleaner import core, gui
from sota_folio.pdf.converter import detect_book_language
from sota_folio.pdf.preprocess import automatic_candidate


class Workflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "source.pdf"
        self.out = self.root / "book.epub"

    def pages(self):
        with pdf.open() as doc:
            for i in range(5):
                page = doc.new_page()
                page.insert_text((50, 180), "DRAFT", fontsize=34, color=(.8,)*3 if not i else (0,)*3)
                page.insert_text((50, 220), f"We present the evidence for district {i+1} in this section.")
                page.insert_text((50, 250), "Downloaded from https://data.example.org/study")
                page.insert_text((50, 280), f"There were {i+2} meaningful observations in the original study.")
            doc.save(self.source)

    def body(self):
        with ZipFile(self.out) as z:
            return b" ".join(z.read(n) for n in z.namelist() if n.endswith(".xhtml"))

    def test_unmatched_review_blocks_automatic_transfer(self):
        from sota_folio.app import can_copy, file_digest
        self.pages()
        reviewed = dict(pdf_sha256=file_digest(self.source),
                        lines=[dict(page=1, before="Unmatched OCR line", after="Revised line")])
        report = convert_book(self.source, self.out, {"reviewed_ocr": reviewed})
        self.assertTrue(self.out.is_file())
        report["saved_sha256"] = file_digest(self.out)
        self.assertEqual(report["status"], "needs review")
        self.assertFalse(can_copy(report))

    def test_mixed_ink(self):
        self.pages()
        before = self.source.read_bytes()
        marks = core.find_watermarks(self.source)
        mark = next(c for c in marks if c.text == "DRAFT")
        self.assertFalse(automatic_candidate(mark))
        report = convert_book(self.source, self.out)
        self.assertEqual(self.body().count(b"DRAFT"), 5)
        self.assertEqual(report["pdf_cleanup"]["removed_pages"], [])
        self.assertEqual(before, self.source.read_bytes())

    def test_reference(self):
        self.pages()
        result = convert_book(self.source, self.out)
        self.assertEqual(self.body().count(b"data.example.org"), 5)
        self.assertEqual(result["content_check"]["pdf_pages_checked"], 5)
        self.assertFalse(result["content_check"]["issues"])

    def test_selected_language(self):
        with pdf.open() as doc:
            for i in range(12):
                page = doc.new_page()
                if i == 6:
                    page.insert_text((45, 130), "这是一个关于经济发展的研究报告。我们讨论这个问题以及对中国社会的影响。", fontname="china-s")
                else:
                    page.insert_text((45, 130), "The surrounding text discusses a different topic in the history of manufacturing.")
            doc.save(self.source)
        result = convert_book(self.source, self.out, dict(start_page=7, end_page=7))
        self.assertEqual(result["ocr_language"], "zh-Hans-CN")
        with ZipFile(self.out) as book:
            self.assertIn(b"zh-CN", book.read("OEBPS/content.opf"))

    def test_ocr_bounds(self):
        with pdf.open() as doc:
            page = doc.new_page()
            for i in range(25):
                page.insert_text((50, 50+i*25), "A scanned document with a full page of original text.")
            pixels = page.get_pixmap().tobytes()
        with pdf.open() as doc:
            for i in range(12):
                page = doc.new_page()
                page.insert_image(page.rect, stream=pixels)
            doc.save(self.source)
        cfg = dict(start_page=7, end_page=10, ocr_start_page=8, skip_pages=[9])
        with patch("sota_folio.pdf.converter.local_ocr", return_value={8:[dict(text="English words "*10)]}) as recognize:
            self.assertEqual(detect_book_language(self.source, config=cfg), "en-US")
            self.assertEqual(recognize.call_args.args[1], [8, 10])
            recognize.reset_mock()
            with self.assertRaises(ValueError):
                detect_book_language(self.source, config=dict(cfg, ocr="off"))
            recognize.assert_not_called()

    def test_manual_scope(self):
        self.pages()
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        with patch.object(gui, "install"):
            panel = gui.App(root)
        self.addCleanup(panel.jobs.put, None)
        marks = core.find_watermarks(self.source)
        for name in ("a", "b"):
            parent = panel.tree.insert("", "end")
            panel.files[parent] = self.source
            panel.notes[parent] = ""
            panel._done_scan(parent, marks, None)
        first, second = [panel.tree.get_children(row)[0] for row in panel.files]
        self.assertFalse(panel.everywhere.get())
        panel.toggle(first)
        self.assertNotIn(second, panel.ticked)
        panel.everywhere.set(True)
        panel.toggle(first)
        panel.toggle(first)
        self.assertIn(second, panel.ticked)

    def test_epub_after_cleanup(self):
        from sota_folio.convert.epub import cleanup
        clean = cleanup.clean_tree
        def damage(tree, **kwargs):
            removed = clean(tree, **kwargs)
            for p in tree.findall(".//{*}p"):
                if p.text and "retained" in p.text:
                    p.text = "Unexpected change."
            return removed
        src = self.root / "input.txt"
        src.write_text("This paragraph must be retained in the exported book.", encoding="utf8")
        with patch.object(cleanup, "clean_tree", damage):
            report = convert_book(src, self.out)
        self.assertEqual(report["status"], "needs review")
        self.assertTrue(any("EPUB text changed" in s for s in report["content_check"]["issues"]))

    def test_missing_middle(self):
        src = self.root / "chapter.txt"
        src.write_text("\n\n".join(f"Paragraph {n:04} describes the changes in the district during year {n+1900}."
                                   for n in range(100)), encoding="utf8")
        convert_book(src, self.out)
        target = self.root / "book.kfx"
        run = writer._run
        def truncate(*args, **kwargs):
            if args[0] == "convert" and str(args[-1]).endswith(".kfx"):
                short = self.root / "short.epub"
                with ZipFile(args[-2]) as original, ZipFile(short, "w") as output:
                    for name in original.namelist():
                        data = original.read(name)
                        if b"Paragraph 0000" in data:
                            data, n = re.subn(rb"Paragraph 00[1-8][0-9][^<]+", b"", data)
                            self.assertEqual(n, 80)
                        output.writestr(name, data)
                args = (*args[:-2], short, args[-1])
            return run(*args, **kwargs)
        with patch.object(writer, "_run", truncate):
            report = convert_book(self.out, target, defer_report=True)
        self.assertEqual(report["status"], "needs review")
        self.assertTrue(any("paragraph" in issue for issue in report["validation"]["navigation"]["issues"]))
        with patch.object(transfer, "copy_to_kindle") as copy:
            copy_report(report, target, {}, (target.name, False), False, None, False)
            copy.assert_not_called()
        self.assertEqual(result_state(report), "Needs review")
        self.assertEqual(json.loads(Path(report["report_path"]).read_text("utf8"))["transfer_status"], "skipped")

    def test_missing_thumbnail(self):
        src = self.root / "book.kfx"
        src.write_bytes(b"fixture")
        device = dict(kind="folder", id="test", path=str(self.root / "documents"))
        Path(device["path"]).mkdir()
        with patch.object(transfer, "discover_kindles", return_value=[device]), \
                patch.object(writer, "_run", return_value="content_id: SAMPLE123\ncde_content_type: EBOK\n"):
            report = transfer.copy_to_kindle(src, device)
        self.assertTrue(report["kindle_verified"])
        self.assertIn("no designated cover", report["kindle_thumbnail_warning"])
        self.assertEqual(result_state(report), "Check cover")

    def test_queue(self):
        for value, state in ((None, "Failed"), ({"status":"needs review"}, "Needs review"),
                             ({"kindle_error":"disconnected"}, "Copy failed"),
                             ({"kindle_skipped":"exists"}, "Copy skipped"),
                             ({"kindle_verified":True}, "Verified copy"), ({}, "Done")):
            self.assertEqual(result_state(value), state)

    def test_final_report(self):
        src = self.root / "source.txt"
        src.write_text("This document contains text to check the transfer and its final report.", "utf8")
        target = self.root / "book.kfx"
        report = convert_book(src, target, defer_report=True)
        self.assertNotIn("report_path", report)
        self.assertEqual(report["status"], "passed", report.get("warnings"))
        with patch.object(transfer, "copy_to_kindle", return_value=dict(
                kindle_verified=True, kindle_replaced=True, kindle_copy="documents/book.kfx",
                kindle_backup="backup/book.kfx", kindle_thumbnail="refreshed")):
            copy_report(report, target, {}, (target.name, False), True, "backup", False)
        self.assertEqual(len(list(self.root.glob("Conversion report *.json"))), 1)
        saved = json.loads(Path(report["report_path"]).read_text("utf8"))
        self.assertEqual(saved["transfer_status"], "verified")
        self.assertEqual(saved["kindle_backup"], "book.kfx")
        self.assertEqual(saved["kindle_thumbnail"], "refreshed")
        for cancelled in (False, True):
            report = dict(status="passed")
            with patch.object(transfer, "copy_to_kindle", side_effect=OSError("offline")):
                copy_report(report, target, {}, (target.name, False), False, None, cancelled)
            saved = json.loads(Path(report["report_path"]).read_text("utf8"))
            self.assertEqual(saved["transfer_status"], "skipped" if cancelled else "failed")
            self.assertTrue(target.exists())


if __name__ == "__main__":
    unittest.main()
