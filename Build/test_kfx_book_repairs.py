"""Regressions for reader contents pages and verified publisher font glyphs."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import patch
from zipfile import ZipFile

import pymupdf as fitz

from Build.test_content_regressions import make_epub, NAV
from sota_folio.convert.kfx.writer import write_kfx
from sota_folio.pdf import text
from sota_folio.pdf.converter import find_headings
from sota_folio.pdf.vector import symbol_crops


class BookRepairs(TestCase):
    def test_contents_in_spine_keeps_section_comparison_aligned(self):
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            original, source, output = (folder / name for name in ("original.epub", "source.epub", "out.kfx"))
            make_epub(original, nav=NAV.replace('<body>', '<body><h1>Contents</h1>'))
            with ZipFile(original) as src, ZipFile(source, "w") as dst:
                for entry in src.infolist():
                    data = src.read(entry)
                    if entry.filename.endswith(".opf"):
                        data = data.replace(b"<spine>", b'<spine><itemref idref="nav"/>')
                    dst.writestr(entry, data)
            report = write_kfx(source, output, folder)
            self.assertEqual(report["navigation"]["issues"], [])
            self.assertEqual(report["status"], "passed")
            self.assertEqual(report["navigation"]["checked_sections"], 3)

    def test_bookmark_padding_does_not_become_replacement_characters(self):
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((70, 100), "Introduction", fontsize=24)
            page.insert_text((70, 160), "The opening paragraph is ordinary book content.")
            doc.set_toc([[1, "Introduction" + "\x00" * 8, 1]])
            with patch.object(doc, "get_toc", return_value=[[1, "Introduction" + "\x00" * 8, 1]]):
                headings, _, _ = find_headings(doc, {"ocr_language": "en-US"}, {1}, [])
            self.assertEqual(headings[0]["title"], "Introduction")

    def test_verified_ligature_preserves_inline_styles(self):
        digest = sha256(b"font-sample").hexdigest()
        span = {
            "font": "Minion3-Regular", "size": 12, "flags": 2, "origin": (10, 30),
            "bbox": (10, 18, 50, 32),
            "chars": [
                {"c": char, "origin": (10 + index * 5, 30)}
                for index, char in enumerate("Afer")
            ],
        }
        page = SimpleNamespace(
            parent=SimpleNamespace(extract_font=lambda _: ("", "", "", b"font-sample")),
            get_fonts=lambda: [(1, "", "Type1", "ABCDEF+Minion3-Regular")],
            get_texttrace=lambda: [{"font": "Minion3-Regular", "chars": [(ord("f"), 77, (15, 30), ())]}],
            get_text=lambda *args, **kwargs: {
                "blocks": [{"type": 0, "lines": [{"spans": [span], "bbox": span["bbox"], "dir": (1, 0)}]}]
            },
        )
        with patch.dict(text._LIGATURE_GLYPHS, {digest: {77: "ft"}}):
            row, = text.pdf_lines(page)
        self.assertEqual(row["text"], "After")
        self.assertEqual(text.markup(row["text"]), "<em>After</em>")
        self.assertEqual(row["pdf_font_codes_repaired"], 1)
        with patch.dict(text._LIGATURE_GLYPHS, {}, clear=True):
            self.assertEqual(text._ligature_positions(page), {})

    def test_symbol_equation_crop_keeps_adjacent_prose_outside(self):
        page = SimpleNamespace(rect=fitz.Rect(0, 0, 600, 800))
        def row(text, x, y, width, height=12):
            return dict(text=text, x=x, y=y, right=x + width, bottom=y + height, size=12)
        rows = [
            row("The previous prose line.", 60, 90, 400),
            row("\uf8ee", 200, 120, 12, 40),
            row("\uf8fb", 350, 120, 12, 40),
            row("f(x) = exp", 60, 132, 120),
            row("The following prose line.", 60, 180, 400),
        ]
        crop, = symbol_crops(page, rows)
        self.assertLessEqual(crop.x0, 60)
        self.assertLess(crop.y0, 120)
        self.assertGreaterEqual(crop.y1, 160)
        self.assertGreater(crop.y0, 102)
        self.assertLess(crop.y1, 180)


if __name__ == "__main__":
    main()
