"""Printed text must survive PDF and Word import, or the report must say what is missing."""

from pathlib import Path
import re
import tempfile
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pymupdf as pdf

from sota_folio.convert.pipeline import convert_book
from sota_folio.pdf import text as pdf_text
from sota_folio.pdf.text import book_vocabulary, join_text
markup = getattr(pdf_text, "markup", None)

PROSE = ("The committee met in the spring and agreed that the new survey should cover every district "
         "in the region before the end of the year. ")


class TextAccuracy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "source.pdf"
        self.out = self.root / "book.epub"

    def convert(self, doc=None, suffix=".epub", **config):
        if doc is not None:
            doc.save(self.source)
            doc.close()
        self.out = self.root / f"book{suffix}"
        return convert_book(self.source, self.out, config)

    def body(self):
        with ZipFile(self.out) as book:
            names = sorted(n for n in book.namelist() if re.search(r"/s\d+\.xhtml$", n))
            return "".join(book.read(n).decode() for n in names)

    def words(self):
        return " ".join(re.sub(r"<[^>]+>", "", re.sub(r"</(?:p|h\d|td|figcaption)>", " ", self.body())).split())

    def styled_page(self, doc, y=80):
        page = doc.new_page()
        writer = pdf.TextWriter(page.rect)
        fonts = {"r": pdf.Font("tiro"), "i": pdf.Font("tiit"), "b": pdf.Font("tibo")}
        for n in range(6):
            writer.append((60, y + 200 + n * 14), PROSE[:90], fonts["r"], 11)
        x = 60
        for text, style, size, rise in (
                ("The sample held 10", "r", 11, 0), ("5", "r", 7, -4), (" copies over 25 m", "r", 11, 0),
                ("2", "r", 7, -4), (" of H", "r", 11, 0), ("2", "r", 7, 3), ("O in the ", "r", 11, 0),
                ("Journal", "i", 11, 0), (" and was ", "r", 11, 0), ("not", "b", 11, 0), (" small.", "r", 11, 0)):
            x = writer.append((x, y + rise), text, fonts[style], size)[1].x
        writer.write_text(page)
        return page

    def test_scripts_and_emphasis(self):
        doc = pdf.open()
        self.styled_page(doc)
        self.convert(doc)
        body = self.body()
        for expected in ("10<sup>5</sup> copies", "25 m<sup>2</sup> of", "H<sub>2</sub>O in the",
                         "<em>Journal</em> and", "<strong>not</strong> small"):
            self.assertIn(expected, body)

    def test_scripts_reach_kindle(self):
        doc = pdf.open()
        self.styled_page(doc)
        report = self.convert(doc, ".kfx")
        self.assertEqual(report["status"], "passed", report["warnings"])

    def test_script_in_table(self):
        doc = pdf.open()
        page = doc.new_page()
        for n in range(6):
            page.insert_text((60, 400 + n * 14), PROSE[:90], fontname="tiro")
        for x in (60, 180, 300):
            page.draw_line((x, 80), (x, 140))
        for y in (80, 100, 120, 140):
            page.draw_line((60, y), (300, y))
        for row, values in enumerate((("Group", "Count"), ("North", "10"), ("South", "12"))):
            for column, value in enumerate(values):
                page.insert_text((66 + column * 120, 94 + row * 20), value, fontname="tiro")
        page.insert_text((197, 110), "5", fontname="tiro", fontsize=7)
        self.convert(doc)
        self.assertIn("10<sup>5</sup>", self.body())

    def test_hyphens(self):
        words = book_vocabulary(["The evidence was based on a placebo and a controlled trial",
                                 "of every man and his manu-", "facture of goods, over a long", "term, to come",
                                 "a thought for the inner date, most fully a low income, the middle of the class"])
        self.assertNotIn("manu", words)
        self.assertNotIn("facture", words)
        for left, right, expected in (
                ("evidence-", "based", "evidence-based"), ("placebo-", "controlled", "placebo-controlled"),
                ("long-", "term", "long-term"), ("follow-", "up", "follow-up"), ("twenty-", "five", "twenty-five"),
                ("manu-", "facture", "manufacture"), ("over-", "come", "overcome"), ("long-", "ing", "longing"),
                ("inter-", "related", "interrelated"), ("cor-", "related", "correlated"), ("short-", "age", "shortage"),
                ("in-", "dependent", "independent"), ("every-", "man", "everyman"),
                ("man-", "date", "mandate"), ("thought-", "fully", "thoughtfully"), ("inner-", "most", "innermost"),
                ("low-", "income", "low-income"), ("middle-", "class", "middle-class")):
            self.assertEqual(join_text(left, right, True, words), expected)

    def test_cropped_pages(self):
        doc = pdf.open()
        expected = []
        for p in range(5):
            page = doc.new_page(width=400, height=560)
            for n in range(38):
                text = f"Page {p + 1} line {n + 1:02} records the weather and the harvest of that season."
                expected.append(f"Page {p + 1} line {n + 1:02}")
                page.insert_text((30, 17 + n * 14.4), text, fontsize=10.5, fontname="tiro")
        self.convert(doc)
        words = self.words()
        self.assertEqual([line for line in expected if line not in words], [])

    def margins(self, note):
        doc = pdf.open()
        for p in range(6):
            page = doc.new_page()
            page.insert_text((200, 18), "SAMPLE RUNNING HEADER", fontsize=9)
            page.insert_text((280, 830), f"Page {p + 1} of 6", fontsize=9)
            if note and p == 3:
                page.insert_text((60, 806), "Corrected after printing: the total is 418.", fontsize=7)
            for n in range(30):
                page.insert_text((60, 90 + n * 15), f"{p + 1}-{n + 1}. {PROSE[:70]}", fontsize=11)
        return self.convert(doc)

    def test_repeated_margins_still_removed(self):
        report = self.margins(False)
        self.assertNotIn("SAMPLE RUNNING HEADER", self.words())
        self.assertNotIn("of 6", self.words())
        self.assertFalse([w for w in report["warnings"] if "edge" in w])

    def test_omitted_edge_text_is_reported(self):
        report = self.margins(True)
        if "total is 418" not in self.words():
            self.assertTrue([w for w in report["warnings"] if "edge" in w and "[4]" in w], report["warnings"])

    def test_opening_pages(self):
        doc = pdf.open()
        doc.new_page().insert_text((200, 300), "Sample Title", fontsize=24)
        doc.new_page().insert_text((200, 300), "For my family", fontsize=12)
        picture = pdf.Pixmap(pdf.csRGB, pdf.IRect(0, 0, 60, 60))
        picture.set_rect(picture.irect, (200, 30, 30))
        doc.new_page().insert_image(pdf.Rect(150, 200, 400, 450), pixmap=picture)
        for p in range(3):
            page = doc.new_page()
            page.insert_text((60, 80), f"Chapter {p + 1}", fontsize=20)
            for n in range(20):
                page.insert_text((60, 120 + n * 15), PROSE[:85], fontsize=11)
        doc.set_toc([[1, f"Chapter {p + 1}", p + 4] for p in range(3)])
        self.convert(doc)
        self.assertIn("For my family", self.words())
        self.assertIn("<img", self.body())

    def test_verified_subset_and_unknown_control(self):
        from unittest.mock import Mock, patch
        import hashlib
        page = Mock()
        page.get_fonts.return_value = [(5, "cid", "Type0", "Example-Identity-H", "F1", "Identity-H")]
        page.parent.extract_font.return_value = ("Example", "cid", "Type0", b"test subset")
        table = {hashlib.sha256(b"test subset").hexdigest(): {3: "ī", 8: "\u0300"}}
        spans = [dict(text="TE\x08ST \x03", font="Example")]
        with patch.dict(pdf_text._SUBSET_CODES, table):
            self.assertEqual(pdf_text._span_text(spans, page)[0], "TÈST ī")
            page.parent.extract_font.return_value = ("Example", "cid", "Type0", b"another font")
            self.assertEqual(pdf_text._span_text(spans, page)[0], spans[0]["text"])
        self.assertEqual(join_text("(al-", "ḥakīm)", True), "(al-ḥakīm)")

    def test_edge_display_and_poster(self):
        from sota_folio.pdf.layout import edge_text
        with pdf.open() as doc:
            page = doc.new_page(width=600, height=800)
            page.insert_text((30, 38), "Special Feature", fontsize=28)
            page.insert_text((50, 120), PROSE[:80])
            page.insert_text((200, 755), "PUBLISHER", fontsize=21)
            page.insert_text((232, 770), "BOOKS LTD", fontsize=14)
            page.insert_text((507, 770), "ID 123", fontsize=14)
            keep, _ = edge_text(doc, [1], {}, lambda *a: False)
            self.assertNotIn("ID 123", [r[2] for r in keep[1]])
            self.assertIn("Special Feature", [r[2] for r in keep[1]])
            self.assertIn("BOOKS LTD", [r[2] for r in keep[1]])

    def test_three_columns_over_background(self):
        from sota_folio.pdf.scanner import ocr_candidate
        doc = pdf.open()
        page = doc.new_page()
        pix = pdf.Pixmap(pdf.csRGB, pdf.IRect(0, 0, 40, 40))
        pix.clear_with(235)
        page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
        for col in range(3):
            for row in range(15):
                page.insert_text((38 + col * 180, 80 + row * 15),
                                 f"C{col}R{row:02} a walk along a river", fontsize=10)
        self.assertFalse(ocr_candidate(page))
        report = self.convert(doc, ocr_language="en-US")
        self.assertFalse(report["ocr_pages"])
        self.assertEqual(re.findall(r"C\dR\d\d", self.words()),
                         [f"C{col}R{row:02}" for col in range(3) for row in range(15)])

    def test_picture_credits_require_location_and_attribution(self):
        from sota_folio.pdf.illustrations import picture_credits
        box = pdf.Rect(20, 20, 360, 340)
        def row(text, x, y, right, bottom, **kwargs):
            return dict(text=text, x=x, y=y, right=right, bottom=bottom, size=7, **kwargs)
        artist = row("Artwork by Taylor Reed", 353, 55, 360, 260)
        title = row("Morning Sky", 280, 30, 340, 37)
        name = row("by Jordan", 291, 41, 340, 48)
        surname = row("Smith", 308, 52, 340, 59)
        date = row("circa 1890", 288, 63, 340, 70)
        other = [row("Photo by Alex", 370, 31, 460, 38),
                 row("Change by decade", 22, 58, 29, 202),
                 row("Photo by Jane", 34, 100, 140, 107, note=True),
                 row("Ordinary prose by a writer", 24, 250, 171, 257)]
        groups = picture_credits(box, other + [artist, surname, title, date, name], 10)
        self.assertEqual(groups, [[title, name, surname, date], [artist]])
        self.assertFalse(picture_credits(box, other, 10))

    def test_credit_stays_with_figure_in_book(self):
        from unittest.mock import patch
        from sota_folio.pdf import converter
        doc = pdf.open()
        page = doc.new_page()
        pix = pdf.Pixmap(pdf.csRGB, pdf.IRect(0, 0, 100, 100))
        pix.clear_with(240)
        page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
        page.draw_rect((30, 60, 330, 255), fill=(.5, .3, .2))
        page.insert_text((55, 85), "River Valley", fontsize=7)
        page.insert_text((55, 95), "by Pat Smith", fontsize=7)
        page.insert_text((332, 244), "ART BY PAT SMITH", fontsize=7, rotate=90)
        for n in range(12):
            page.insert_text((45, 300 + 14 * n), PROSE[:78], fontsize=11)
        with patch.object(converter, "scanned_artwork", return_value=[pdf.Rect(25, 56, 338, 258)]):
            self.convert(doc, ocr_language="en-US", ocr="off")
        with ZipFile(self.out) as z:
            tree = ET.fromstring(z.read("OEBPS/s000.xhtml"))
            fig = tree.find(".//{*}figure")
            self.assertIsNotNone(fig.find("{*}img"))
            caption = " ".join(fig.find("{*}figcaption").itertext())
            self.assertIn("River Valley by Pat Smith", caption)
            self.assertIn("ART BY PAT SMITH", caption)
            self.assertEqual("".join(tree.itertext()).count("ART BY PAT SMITH"), 1)
            self.assertNotIn("committee", caption)

    def test_typographic_letters_and_missing_line(self):
        from sota_folio.convert.checks import missing_prose_line
        self.assertEqual("ﬁeld oﬃce ﬂow ①".translate(pdf_text.PRINT_LETTERS), "field office flow ①")
        lines = ["thefirstsentence", "anentirelineofimportantwords", "andtheremainder"]
        self.assertTrue(missing_prose_line(lines, lines[0] + lines[2]))
        self.assertFalse(missing_prose_line(lines, "".join(lines)))
        self.assertFalse(missing_prose_line(lines, lines[0] + "otherwords" + lines[2]))

    def test_scanned_interview_preserves_guests_and_records_corrections(self):
        from unittest.mock import patch
        from sota_folio.pdf import converter
        from sota_folio.books import things_to_check
        from sota_folio.summary import conversion_summary
        counts = {"李明": 30, "陈青": 12, "李华": 3, "李强": 2, "李娜": 2}
        labels = [name for name, count in counts.items() for _ in range(count)]
        doc = pdf.open()
        pix = pdf.Pixmap(pdf.csGRAY, pdf.IRect(0, 0, 600, 800), False)
        pix.clear_with(250)
        rows = {}
        for i in range(7):
            page = doc.new_page(width=600, height=800)
            page.insert_image(page.rect, pixmap=pix)
            rows[i+1] = [dict(text=f"{name}：我们现在讨论第{i*7+j+1}个具体例子及其在日常生活中的应用。",
                              x=55, y=110+35*j, right=460, bottom=126+35*j, size=16, words=[])
                         for j, name in enumerate(labels[i*7:i*7+7])]
        rows[1][0]["text"] = rows[1][0]["text"].replace("李明", "李眀")
        with patch.object(converter, "ocr_candidate", return_value=True), \
             patch.object(converter, "local_ocr", return_value=rows):
            report = self.convert(doc, author="李明、陈青", ocr_language="zh-Hans-CN", skip_blank_pages=False)
        text = self.words()
        self.assertEqual({name: text.count(name+"：") for name in counts}, counts)
        checks = things_to_check(report)
        for guest in ("李华", "李强", "李娜"):
            self.assertTrue(any(guest in c.text and 7 in c.pages for c in checks))
        changes = report["ocr_details"]["corrections"]
        self.assertEqual(changes, [dict(page=1, rule="Speaker", before="李眀", after="李明")])
        self.assertIn("PDF page 1 · Speaker · 李眀 → 李明", conversion_summary(report))

    def test_compact_corrections_keep_full_details(self):
        from sota_folio.summary import conversion_summary
        edits = [dict(page=i, rule="Line break", before="word-", after="word") for i in range(1, 1001)]
        report = dict(output_bytes=1024, ocr_details={"corrections": edits})
        preview = conversion_summary(report)
        self.assertIn("1000 OCR corrections", preview)
        self.assertEqual(preview.count("PDF page "), 5)
        self.assertIn("PDF page 5 ·", preview)
        details = conversion_summary(report, full_corrections=True)
        self.assertEqual(details.count("PDF page "), 1000)
        self.assertIn("PDF page 1000 ·", details)
        self.assertEqual(len(report["ocr_details"]["corrections"]), 1000)

    def test_numbered_note_after_symbol(self):
        from sota_folio.pdf.converter import join_note_rows, note_start
        for symbol in "*†‡":
            first = symbol + " Jones"
            lines = [first, "12 Smith", "13 Chan"]
            events = [(i, "line", {"text": s, "note": True}, 20, 300) for i,s in enumerate(lines)]
            result = list(join_note_rows(events, set(), None, True, set(), set()))
            self.assertEqual([e[2]["text"] for e in result], lines)
            self.assertTrue(note_start("12 张三", first))
            self.assertFalse(note_start("12 (1998)", first))
            self.assertFalse(note_start("12 Smith", first + ", vol."))
        self.assertFalse(note_start("12 Smith", "3 Lee"))

    def test_small_repeated_markers_use_prose_context(self):
        from sota_folio.convert.epub.cleanup import replace_note_icons, text
        from unittest.mock import patch
        from io import BytesIO
        from PIL import Image, ImageDraw
        from sota_folio.images import marker_symbol
        files = {}
        for i in range(3):
            image = Image.new("RGB", (32,32), "white")
            draw = ImageDraw.Draw(image)
            if not i:
                draw.polygon([(0,31),(16,0),(31,31)], fill="black")
            elif i == 1:
                draw.line([(1,31),(18,0),(22,26),(30,2)], fill="black", width=3)
            else:
                draw.ellipse((0,0,31,31), outline="black", width=3)
            buf = BytesIO()
            image.save(buf, "PNG")
            files[str(i)] = buf.getvalue()
        self.assertEqual([marker_symbol(data) for data in files.values()], ["▲", None, "○"])
        broken = '<p>这里是正文</p><img src="0"/><p>应当继续。</p>'
        unknown = '<p>另一个符号</p><figure><img src="1"/></figure><p>接着读。</p>'
        ornament = '<p>第一节结束。</p><figure><img src="2"/></figure><p>第二节</p>'
        for kfx in (False, True):
            tree = ET.fromstring("<html><body>" + (broken + unknown + ornament)*3 + "</body></html>")
            stats = {}
            with patch("sota_folio.convert.epub.cleanup._read_note_icons", return_value={}):
                replace_note_icons({"x.xhtml":tree}, files, stats, kfx=kfx)
            self.assertEqual(text(tree).count("正文▲应当继续"), 3)
            self.assertNotIn("※", text(tree))
            self.assertEqual(len(tree.findall(".//figure")), 3)
            self.assertEqual(stats["paragraphs_joined"], 6)
            self.assertEqual(len(tree.findall(".//img")), 6)

    def test_note_images_preserve_links_and_skip_math(self):
        from sota_folio.convert.epub.cleanup import replace_note_icons, text
        from unittest.mock import patch
        from io import BytesIO
        from PIL import Image
        files = {}
        for i, size in enumerate(((45,46), (46,45), (46,46))):
            buf = BytesIO()
            Image.new("RGB", size, "white").save(buf, "PNG")
            files[str(i)] = buf.getvalue()
        tree = ET.fromstring('<html><body><p>需要</p><figure><img src="0"/></figure>'
                             '<p id="target">连接<a href="#target"><img src="1" alt="注"/></a>结束</p>'
                             '<p>正文<img src="1"/>继续<img src="2"/></p>'
                             '<p class="equation"><img src="0" alt="注"/></p></body></html>')
        stats = {}
        with patch("sota_folio.convert.epub.cleanup._read_note_icons",
                   side_effect=lambda samples: {data:"注" for data in samples}):
            replace_note_icons({"book.xhtml": tree}, files, stats)
        self.assertEqual(text(tree.find("body/p")), "需要(注)连接(注)结束")
        self.assertEqual(tree.find(".//a").get("href"), "#target")
        self.assertIsNotNone(tree.find(".//*[@id='target']"))
        self.assertEqual(len(tree.findall(".//img")), 1)
        self.assertEqual(stats["note_positions_estimated"], 1)

    def test_native_target_offsets_and_wrong_in_range_position(self):
        from sota_folio.convert.kfx.positions import destloc, compare_source, X
        from zipfile import ZipFile
        from io import BytesIO
        loc = {7:("c.xhtml",0,"甲乙丙")}
        self.assertEqual(destloc(7,3,{7:"甲 乙丙"},loc),("c.xhtml",2))
        with self.assertRaises(ValueError):
            destloc(7,7,{7:"甲 乙丙"},loc)
        buf=BytesIO()
        xml=f'<html xmlns="{X[1:-1]}"><body><p><a href="#n">甲</a>乙<span id="n">丙</span></p></body></html>'
        with ZipFile(buf,"w") as z:
            z.writestr("META-INF/container.xml",'<container><rootfile full-path="package.opf"/></container>')
            z.writestr("package.opf",'<package><manifest><item id="c" href="ch.xhtml"/></manifest><spine><itemref idref="c"/></spine></package>')
            z.writestr("ch.xhtml",xml)
        trees={"c.xhtml":ET.fromstring(xml)}
        self.assertEqual(compare_source(buf,trees,["a1"],{"a1":("c.xhtml",2)}),1)
        with self.assertRaisesRegex(ValueError,"position differs"):
            compare_source(buf,trees,["a1"],{"a1":("c.xhtml",1)})

    def test_kfx_mixed_note_run_keeps_target_and_translation(self):
        from sota_folio.convert.epub.cleanup import replace_note_icons, text
        from unittest.mock import patch
        from io import BytesIO
        from PIL import Image
        buf=BytesIO()
        Image.new("RGB",(40,40),"white").save(buf,"PNG")
        tree=ET.fromstring('<html><body><div id="run"><p>前文<a href="#n"><span/></a></p>'
                           '<a href="#n"><img id="7" src="e0" alt="译者注：解释"/></a>'
                           '<p id="8">后文</p></div><p id="n">解释</p></body></html>')
        stats={}
        with patch("sota_folio.convert.epub.cleanup._read_note_icons",
                   side_effect=lambda samples:{data:"译" for data in samples}):
            replace_note_icons({"c.xhtml":tree},{"e0":buf.getvalue()},stats)
        self.assertEqual(text(tree.find(".//*[@id='run']")),"前文(译)后文")
        self.assertEqual([a.get("href") for a in tree.iter("a")],["#n"])
        self.assertEqual({n.get("id") for n in tree.iter() if n.get("id")},{"run","7","8","n"})
        self.assertEqual(stats["note_runs_joined"],1)

    def test_ocr_note_requires_visible_ring(self):
        from sota_folio.pdf.scan_proof import circled_marker
        with pdf.open() as doc:
            page = doc.new_page()
            row = dict(x=100, right=140, y=100, bottom=120, text="关注")
            page.insert_text((100,118), "关注", fontname="china-s", fontsize=19)
            self.assertFalse(circled_marker(page, row, 1))
            page.draw_circle((130,110), 11, width=1.5)
            self.assertTrue(circled_marker(page, row, 1))

    def test_inline_linked_square_survives_as_text(self):
        doc = pdf.open()
        for _ in range(3):
            doc.new_page()
        pix = pdf.Pixmap(pdf.csRGB, pdf.IRect(0, 0, 24, 24), False)
        pix.clear_with(50)
        for i, page in enumerate(doc):
            for n in range(10):
                page.insert_text((55, 90+20*n), f"The survey on page {i+1} included a group of {n+10} people.")
            page.insert_text((55, 340), "这是需要连接的正文", fontname="china-s", fontsize=15)
            rect = pdf.Rect(190, 325, 208, 343)
            page.insert_image(rect, pixmap=pix)
            page.insert_link(dict(kind=pdf.LINK_GOTO, page=2, **{"from": rect}))
            page.insert_text((208, 340), "应当继续同一个段落。", fontname="china-s", fontsize=15)
        report = self.convert(doc, ocr_language="zh-Hans-CN")
        self.assertEqual(sum(report["inline_note_markers"].values()), 3)
        self.assertEqual(self.body().count("正文■应当继续"), 3)
        self.assertNotIn("<figure", self.body())

    def test_repeated_marker_requires_prose_context(self):
        from sota_folio.pdf.converter import place_note_markers
        def line(text):
            return dict(x=55, right=200, y=100, bottom=116, size=15, text=text)
        for text, linked, count, expected in (
            ("这是一段完整的正文。", False, 4, True),
            ("这是一段完整的正文。", False, 1, False),
            ("x = y + z", False, 20, False),
            ("这是一段完整的正文。", True, 4, True),
        ):
            rows = [line(text)]
            rect = pdf.Rect(55, 122, 73, 140) if linked else pdf.Rect(200, 99, 218, 117)
            placed = set()
            place_note_markers(rows, {0: (rect, linked, 1)}, {1: count}, "(注)", placed)
            self.assertEqual(bool(placed), expected)
            self.assertEqual(rows[0]["text"], text + ("(注)" if expected else ""))

    def test_raised_note_numbers_and_volume_continuations(self):
        doc = pdf.open()
        for raised in (True, False):
            page = doc.new_page()
            for i in range(32):
                page.insert_text((55, 80+17*i), f"Participants reported {i} different patterns in the survey.")
            for i, line in enumerate(("Smith, A study of health.", "Jones, A second note.", "Brown, The third note.")):
                y = 720 + 12*i
                if raised:
                    page.insert_text((55, y-3), str(i+1), fontsize=5)
                    page.insert_text((57.8, y), line, fontsize=8)
                else:
                    lines = ("1. Smith, Journal of Health, vol.", "12 (1998), and the later chapter.", "2. Jones, A second note.")
                    page.insert_text((55, y), lines[i], fontsize=8)
        self.convert(doc, ocr_language="en-US")
        notes = re.findall(r'<p class="note"[^>]*>(.*?)</p>', self.body())
        self.assertEqual(len(notes), 5)
        for i, name in enumerate(("Smith", "Jones", "Brown")):
            self.assertTrue(notes[i].startswith(f"<sup>{i+1}</sup>{name}"))
        self.assertIn("vol. 12 (1998)", notes[3])
        self.assertTrue(notes[4].startswith("2. Jones"))

    def test_wrapped_page_notes_keep_separate_references(self):
        doc = pdf.open()
        for i in range(2):
            page = doc.new_page()
            for j in range(34):
                page.insert_text((55, 80 + 17*j), f"The participants reported {100*i+j} survey results from a district within the region.")
            if not i:
                for k, line in enumerate((
                    "1. Smith, A long title about surveys and methods, with a discussion of indepen-",
                    "dent samples and their weights in national studies of health and illness, and",
                    "a third line closing the same note.",
                    "2. Another study of health and illness.",
                )):
                    page.insert_text((55, 725 + 12*k), line, fontsize=8)
        self.convert(doc, ocr_language="en-US")
        notes = re.findall(r'<p class="note"[^>]*>(.*?)</p>', self.body())
        self.assertEqual(len(notes), 2)
        self.assertIn("independent samples", notes[0])
        self.assertIn("and a third line", notes[0])
        self.assertTrue(notes[1].startswith("2. Another"))

    def test_variable_stamps_and_missing_chapters(self):
        from sota_folio.books import things_to_check
        from sota_folio.marks import notice_key
        doc = pdf.open()
        for i in range(6):
            page = doc.new_page()
            for j in range(12):
                page.insert_text((55, 80 + 17*j), f"Responses from group {i} included {j} examples of this pattern.")
            page.insert_text((55, 787), f"Downloaded from https://stamps.example.net on 12 May 2024 10:0{i}", fontsize=9)
        report = self.convert(doc, ocr_language="en-US")
        self.assertNotIn("stamps.example.net", self.words())
        self.assertEqual(len(report["download_lines_removed"]), 6)
        self.assertEqual(report["heading_source"], "fallback")
        self.assertTrue(any("No chapters were found" in c.text for c in things_to_check(report)))
        prefix = "Downloaded from https://example.org/"
        self.assertEqual(notice_key(prefix + "A?q=X on 12 May 2024"), prefix + "A?q=X")
        self.assertNotEqual(notice_key(prefix + "A?q=x"), notice_key(prefix + "A?q=X"))

    def test_scan_excerpt_keeps_notes_after_continuation(self):
        from unittest.mock import patch
        from sota_folio.pdf import converter
        doc = pdf.open()
        for _ in range(16):
            doc.new_page(width=600, height=800)
        doc.set_toc([[1, str(i), i] for i in range(1, 17)])
        def line(value, y, x=80, size=11):
            return dict(text=value, x=x, y=y, right=x+min(len(value)*size, 445),
                        bottom=y+size, size=size, words=[])
        rows = {n: [line("这是书中的普通文字，用于检查跨页段落是否正确连接。", 80+i*18)
                    for i in range(8)] for n in (7, 8)}
        rows[7].extend([line("这段文字在下一页继", 650),
                        line("①第一条注释出版社，2001。", 710, size=8),
                        line("第二条注释出版社，2002。", 723, x=100, size=8),
                        line("②", 724, x=93, size=8)])
        rows[8][:1] = [line("第三章样本的选择", 30, 338), line("续，并在此结束。", 80)]
        rows[8][2] = line("1. 样本的选择方法", 116, 101)
        with patch.object(converter, "ocr_candidate", return_value=True), \
             patch.object(converter, "local_ocr", return_value=rows):
            report = self.convert(doc, start_page=7, end_page=8, ocr_language="zh-Hans-CN", skip_blank_pages=False)
        text = self.words()
        self.assertIn("下一页继续，并在此结束。", text)
        self.assertNotIn("第三章样本的选择", text)
        self.assertIn("②第二条注释", text)
        self.assertLess(text.index("在此结束"), text.index("第一条注释"))
        self.assertFalse(any(h["title"].isdigit() for h in report["headings"]))
        self.assertRegex(self.body(), r"选择方法</p>")

    def test_three_columns(self):
        doc = pdf.open()
        page = doc.new_page()
        for column in range(3):
            for n in range(40):
                page.insert_text((40 + column * 180, 80 + n * 15), f"C{column + 1}R{n + 1:02} rain fell on the hills",
                                 fontsize=10, fontname="tiro")
        self.convert(doc)
        found = re.findall(r"C\dR\d\d", self.words())
        self.assertEqual(found, [f"C{c}R{n:02}" for c in (1, 2, 3) for n in range(1, 41)])

    def test_unruled_table(self):
        doc = pdf.open()
        page = doc.new_page()
        for n in range(10):
            page.insert_text((60, 80 + n * 15), PROSE[:85], fontsize=11)
        rows = [("Region", "Births", "Deaths", "Rate")] + [(f"Area {n}", str(400 + n), str(300 + n), f"1.{n}")
                                                          for n in range(6)]
        for n, row in enumerate(rows):
            for column, value in enumerate(row):
                page.insert_text((80 + column * 110, 270 + n * 16), value, fontsize=10)
        for n in range(10):
            page.insert_text((60, 420 + n * 15), PROSE[:85], fontsize=11)
        self.convert(doc)
        self.assertIn("<img", self.body())
        self.assertNotIn("400 300", self.words())
        self.assertEqual(self.words().count("The committee met"), 20)

    def test_web_links(self):
        doc = pdf.open()
        page = doc.new_page()
        for n in range(8):
            page.insert_text((60, 120 + n * 15), PROSE[:85], fontsize=11)
        page.insert_text((60, 80), "See the survey data for details of every district.", fontsize=11)
        box = page.search_for("survey data")[0]
        page.insert_link(dict(kind=pdf.LINK_URI, uri="https://example.org/data?a=1&b=2", **{"from": box}))
        page.insert_link(dict(kind=pdf.LINK_URI, uri="javascript:alert(1)", **{"from": page.search_for("details")[0]}))
        self.convert(doc)
        self.assertIn('<a href="https://example.org/data?a=1&amp;b=2">survey data</a>', self.body())
        self.assertNotIn("javascript", self.body())

    def test_languages(self):
        samples = {
            "fr": "Les enfants sont dans le jardin et la maison est grande pour une famille qui vient de la ville. ",
            "es": "Los niños están en el jardín y la casa es grande para una familia que viene de la ciudad. ",
            "de": "Die Kinder sind in dem Garten und das Haus ist nicht zu klein für eine Familie mit der Mutter. ",
            "en": PROSE,
            "ru": "Дети играют в саду, и этот дом большой для семьи, которая приехала из города. ",
        }
        for language, text in samples.items():
            doc = pdf.open()
            page = doc.new_page()
            writer = pdf.TextWriter(page.rect)
            for n in range(12):
                writer.append((50, 80 + n * 16), text, pdf.Font("notos") if language == "ru" and False else pdf.Font("cjk"), 9)
            writer.write_text(page)
            self.source = self.root / f"{language}.pdf"
            report = self.convert(doc)
            with ZipFile(self.out) as book:
                found = ET.fromstring(book.read("OEBPS/content.opf")).findtext(".//{http://purl.org/dc/elements/1.1/}language")
            self.assertEqual(found.split("-")[0], language, report["warnings"])
            self.out.unlink()

    def test_word_hyphen_and_moved_text(self):
        w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        self.source = self.root / "source.docx"
        with ZipFile(self.source, "w") as z:
            z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
            z.writestr("word/document.xml", f'<w:document xmlns:w="{w}"><w:body><w:p><w:r><w:t>An evidence</w:t>'
                       '<w:noBreakHyphen/><w:t>based plan. </w:t></w:r><w:moveFrom w:id="1"><w:r><w:t>Moved words.</w:t></w:r>'
                       '</w:moveFrom></w:p><w:p><w:moveTo w:id="2"><w:r><w:t>Moved words.</w:t></w:r></w:moveTo></w:p>'
                       '</w:body></w:document>')
        self.convert()
        with ZipFile(self.out) as book:
            text = " ".join(book.read(n).decode() for n in book.namelist() if n.endswith("html"))
        self.assertIn("evidence-based", text)
        self.assertEqual(text.count("Moved words."), 1)

    def test_scan_units_dates_names(self):
        fix = pdf_text.repair_scan_text
        self.assertEqual(fix("从12.5%0到20％0，增长4%。"), "从12.5‰到20‰，增长4%。")
        for name in ("(Edward FitzGerald, 1809-1883)", "(Juan DelaCruz, 1815-1891)"):
            self.assertEqual(fix(name), name)
        self.assertEqual(fix("（JohnSmith，1820一1899）"), "（John Smith，1820—1899）")
        self.assertEqual(fix("统计期为1980一", "1990年。"), "统计期为1980—")
        for sample in ("50%0.5", "20%01", "2020一共有三项", "10%到15%", "OpenSource", "（OpenSource）"):
            self.assertEqual(fix(sample), sample)

    def test_fragmented_imprint_requires_witness(self):
        fragments = "sil ve r book s"
        self.assertEqual(pdf_text.imprint_spellings([fragments]), {})
        self.assertEqual(pdf_text.imprint_spellings([fragments, "Silver Books"])[fragments], "silver books")

    def test_chart_prose_keeps_short_and_numeric_endings(self):
        from sota_folio.pdf.illustrations import prose_barriers
        def row(text, y, width, size=12):
            return dict(text=text, y=y, bottom=y+size, x=60, right=60+width, size=size)
        rows = [row("随着人口的迁移，近年来各地区的人口分布出现明显改变，", 100, 430),
                row("反之亦然（见图2-1）。", 119, 125, 15),
                row("这一阶段主要城市的城镇人口数量有以下变化，", 180, 420),
                row("1990年分别达到456个、12345个，", 199, 385),
                row("累计增加123个、4567个。②", 218, 200),
                row("1990 1991 1992 1993 年", 237, 240)]
        self.assertCountEqual(prose_barriers(rows, pdf.Rect(0, 0, 595, 842), set(), []), rows[:-1])

    def test_unique_series_imprint_at_edge(self):
        from sota_folio.pdf.layout import edge_text
        with pdf.open() as doc:
            doc.new_page()
            title = dict(x=45, right=220, y=14, bottom=28, size=14, text="大学出版社社会科学规划教材")
            subtitle = dict(x=205, right=345, y=40, bottom=55, size=15, text="新编大学系列教材")
            cfg = {"_ocr_lines": {1: [title, subtitle]}}
            kept, omitted = edge_text(doc, [1], cfg, lambda *_: False)
            self.assertIn((45, 14, title["text"]), kept[1])
            self.assertFalse(omitted)

    def test_endnote_starts_and_blank_verso(self):
        doc = pdf.open()
        page = doc.new_page()
        page.insert_text((70, 140), "Previous works by the author")
        doc.new_page()
        page = doc.new_page()
        page.insert_text((70, 100), "CONTENTS")
        page.insert_text((70, 160), PROSE[:80])
        page = doc.new_page()
        page.insert_text((70, 100), "Notes")
        for i in range(5):
            page.insert_text((70, 135+i*30), f"page {i+1} The references for this discussion can be found in the")
            page.insert_text((82, 150+i*30), "corresponding chapter of the printed edition.")
        doc.set_toc([[1, "Notes", 4]])
        self.convert(doc, ocr_language="en-US")
        body = self.body()
        self.assertNotIn("author CONTENTS", body)
        self.assertEqual(len(re.findall(r'<p [^>]*>page \d', body)), 5)
        self.assertEqual(body.count("the corresponding chapter"), 5)

    def test_markup_nesting(self):
        left = join_text("a <b", "c", True)
        self.assertEqual(markup(left), "a &lt;b c")


if __name__ == "__main__":
    unittest.main()
