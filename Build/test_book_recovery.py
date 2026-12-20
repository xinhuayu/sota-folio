"""Book navigation, OCR consensus and speaker-label safeguards."""
import unittest

import pymupdf as pdf

from sota_folio.pdf import converter, scan_proof
from sota_folio.pdf.paddle_worker import prose_retry


def row(text, y, x=65, size=12):
    return dict(text=text, x=x, right=x+len(text)*size, y=y, bottom=y+size, size=size)


class BookRecovery(unittest.TestCase):
    def test_table_then_chart_without_intervening_paragraph(self):
        from sota_folio.pdf.illustrations import scan_illustrations, caption_kind
        self.assertIsNone(caption_kind("图2-3中看到。"))
        self.assertEqual(caption_kind("图2-3 中间结果"), "figure")
        with pdf.open() as doc:
            page = doc.new_page(width=600, height=840)
            for y in [100, 160, 211]:
                page.draw_line((75, y), (515, y+2), width=1.5)
            page.draw_rect(pdf.Rect(100, 260, 450, 430), width=2)
            lines = [row("表2-2 观察结果", 78, 210), row("图2-3 趋势", 450, 210)]
            boxes = scan_illustrations(page, lines, [pdf.Rect(100, 260, 450, 430)])
            self.assertEqual(len(boxes), 2)
            self.assertGreater(boxes[0].rect.y1, 211)
            self.assertLessEqual(boxes[0].rect.y1, boxes[1].rect.y0)
            self.assertLess(boxes[1].rect.y0, 261)
            self.assertGreater(boxes[1].rect.y1, 458)
            # An apparent paragraph through the plot cannot justify
            # retaining only the bottom half of that graphic.
            lines.insert(1, row("A long description containing text and chart labels.", 315, 30, 10))
            partial = scan_illustrations(page, lines, [pdf.Rect(100, 260, 450, 430)])
            self.assertFalse(any(b.caption.startswith("图") and b.rect.y0 > 300 for b in partial))

    def test_repeated_prose_requires_support_and_context(self):
        rows = [row("要清楚表达自已的观点并解决间题。", 120),
                row("来自已经完成的时间题目和其他记录。", 140)]
        self.assertFalse(scan_proof.repeated_prose_fixes({1: rows}))
        evidence = [row("自己思考问题", i*22) for i in range(45)]
        log = []
        result = scan_proof.repeated_prose_fixes({1: rows, 2: evidence}, log)
        self.assertEqual(log, [dict(page=1, rule="Repeated wording", before="要清楚表达自已的观点并解决间题。",
                                    after="要清楚表达自己的观点并解决问题。")])
        self.assertEqual(result, {1: 2})
        self.assertEqual(rows[0]["text"], "要清楚表达自己的观点并解决问题。")
        self.assertEqual(rows[1]["text"], "来自已经完成的时间题目和其他记录。")

    def test_recovered_heading_removes_only_matching_glyph_crop(self):
        lines = [row("引", 100, x=210, size=26)]
        restored = [dict(title="引言", match="引")]
        check = converter.book_outline.restored_glyph
        self.assertTrue(check(pdf.Rect(265, 100, 293, 127), lines, restored))
        self.assertFalse(check(pdf.Rect(265, 100, 293, 127), lines, []))
        self.assertFalse(check(pdf.Rect(265, 140, 293, 167), lines, restored))
        self.assertFalse(check(pdf.Rect(265, 100, 475, 180), lines, restored))

    def test_reviewed_lines_require_identical_pdf_and_unique_line(self):
        pages = {3: [row("old", 100), row("same", 120), row("same", 140)]}
        edits = [{"page": 3, "before": s, "after": "fixed"} for s in ("old", "same", "absent")]
        profile = {"pdf_sha256": "abc", "lines": edits}
        with self.assertRaises(ValueError):
            scan_proof.reviewed_lines(pages, profile, "def")
        self.assertEqual(pages[3][0]["text"], "old")
        result = scan_proof.reviewed_lines(pages, profile, "abc")
        self.assertEqual(result, {"applied": 1, "skipped_pages": [3]})
        self.assertEqual([r["text"] for r in pages[3]], ["fixed", "same", "same"])

    def test_native_scan_crop_preserves_pixels(self):
        import io
        from PIL import Image
        source = Image.new("1", (710, 990), 1)
        for x in range(120, 421):
            source.putpixel((x, x), 0)
        stream = io.BytesIO()
        source.save(stream, "PNG")
        with pdf.open() as doc:
            page = doc.new_page(width=355, height=495)
            page.insert_image(page.rect, stream=stream.getvalue())
            matrix = converter.native_ink_matrix(page)
            self.assertIsNotNone(matrix)
            clip = pdf.Rect(50, 50, 250, 250)
            data = converter.ink_png(page.get_pixmap(matrix=matrix, clip=clip))
            with Image.open(io.BytesIO(data)) as result:
                self.assertEqual(result.mode, "1")
                self.assertEqual(result.tobytes(), source.crop((100, 100, 500, 500)).tobytes())
            for color in ((.5,.5,.5), (1,0,0)):
                page.draw_rect(pdf.Rect(65, 65, 90, 90), fill=color)
                self.assertIsNone(converter.ink_png(page.get_pixmap(matrix=matrix)))
            page.set_rotation(90)
            self.assertIsNone(converter.native_ink_matrix(page))

    def test_confirmed_wrap_is_repaired_in_both_directions(self):
        for left, right in (("区域性坏", "境保护"), ("区域性", "坏境保护")):
            lines = [row("城市规划时还需要关注"+left, 100),
                     row(right+"以及长期社会发展问题。", 117)]
            evidence = [row("区域性环境保护", 200)]
            evidence += [row("环境保护应该重视", 220+20*i) for i in range(30)]
            repairs = {}
            self.assertFalse(scan_proof.doubtful_wraps({1: lines, 2: evidence}, repairs=repairs))
            self.assertIn("区域性环境保护", "".join(r["text"] for r in lines))
            self.assertEqual(repairs[1], [("区域性坏境保护", "区域性环境保护")])

    def test_partial_opening_requires_same_page_confirmation(self):
        with pdf.open() as doc:
            for _ in range(8):
                doc.new_page()
            toc = [row("目录", 88), row("绪论……1", 115)]
            rows = {1: toc}
            for n in range(1, 8):
                heading = f"第{n}节 具体说明"
                toc.append(row(heading + "……" + str(n), 120+n*24))
                rows[n+1] = [row(heading, 220)]
            rows[2].insert(0, row("绪", 115, size=24))
            def recovered():
                return converter.book_outline.recover(
                    doc, {"_ocr_lines": rows}, set(rows), converter.page_lines,
                    converter.heading_key, [])
            self.assertIn(("绪论", 2, "绪"), [(h["title"], h["page"], h.get("match")) for h in recovered()])
            rows[2].pop()
            self.assertNotIn("绪论", [h["title"] for h in recovered()])

    def test_scattered_folios_and_variable_offsets(self):
        labels = ["第一章 样例", "第一节 甲类", "第二节 乙类", "练习",
                  "第二章 例子", "第一节 丙类", "第二节 丁类", "练习"]
        toc = [row("目录", 90)]
        rows = {1: toc}
        with pdf.open() as doc:
            for _ in range(10):
                doc.new_page()
            for j, label in enumerate(labels, 1):
                # Folios arrive first. One extra leaf changes the offset.
                toc.extend([row(str(j), 105+j*25, 450), row(label+"……", 106+j*25)])
                n = j + (1 if j < 5 else 2)
                printed = label.replace("丙", "两")
                rows[n] = [row(printed, 110), row("连贯的正文内容需要完整保留。", 155), row(str(j), 790)]
            headings, _, _ = converter.find_headings(doc, dict(ocr_language="zh", _ocr_lines=rows),
                                                       set(range(1, 11)), [])
            self.assertEqual([h["page"] for h in headings], [1,2,3,4,5,7,8,9,10])
            self.assertEqual(headings[6]["match"], "第一节 两类")
            self.assertEqual(headings[6]["title"], "第一节 丙类")
            self.assertEqual(headings[6]["level"], 2)
            self.assertEqual(sum(h["title"] == "练习" for h in headings), 2)

    def test_bookmark_wins_over_contents_echo(self):
        with pdf.open() as doc:
            for _ in range(4):
                doc.new_page()
            title = "第一部分 计算"
            doc.set_toc([[1, "目录", 1], [1, title, 3], [1, title, 3]])
            body = [row("这是一个普通段落，期望保留。", y) for y in (210, 240, 270)]
            rows = {1: [row("目录", 80), row(title, 140, size=22), *body],
                    2: body, 3: [row(title, 90, size=22), *body], 4: body}
            h, _, _ = converter.find_headings(doc, dict(ocr_language="zh", _ocr_lines=rows),
                                               {1,2,3,4}, [])
            self.assertEqual([x["page"] for x in h if x["title"] == title], [3])

    def test_front_matter_roman_numeral_read_as_digit(self):
        with pdf.open() as doc:
            for _ in range(8):
                doc.new_page()
            labels = ["春季记录", "夏季记录", "秋季记录", "冬季记录", "城市记录", "乡村记录"]
            rows = {1: [row("代序", 90), row("开篇的话", 115)],
                    2: [row("目录", 80), row("代序开篇的话 1", 110)]}
            for j, title in enumerate(labels, 1):
                rows[2].append(row(f"{title}  {j}", 110+24*j))
                rows[2+j] = [row(title, 120), row(str(j), 790)]
            doc.set_toc([[1, "目录", 2]])
            h, _, _ = converter.find_headings(doc, dict(ocr_language="zh", _ocr_lines=rows),
                                               set(rows), [])
            self.assertEqual([x["page"] for x in h], list(range(1, 9)))

    def test_consensus_protects_figures_and_weak_evidence(self):
        paragraphs = [
            dict(text="地域变仳十分明显", alternatives=["地域变化十分明显"]*3 + ["地域变仳十分明显"]),
            dict(text="增加10%", alternatives=["增加70%"]*4),
            dict(text="一千人", alternatives=["二千人"]*4),
            dict(text="方针", alternatives=["方法","方针","方面"]),
        ]
        self.assertEqual(scan_proof.resolve_lines({8: paragraphs}), {8: 1})
        self.assertEqual([r["text"] for r in paragraphs], ["地域变化十分明显","增加10%","一千人","方针"])
        self.assertFalse(prose_retry(("1234", .6, .3), ("1324", .95, .92)))
        self.assertTrue(prose_retry(("这是一个需要重试的完整中文段落", .91, .43),
                                    ("这是一个需要重读的完整中文段落", .94, .56)))

    def test_book_evidence_disambiguates_minority_reading(self):
        rows = [dict(text="观察气候变化趋势") for _ in range(6)]
        rows.append(dict(text="研究气侯变化", alternatives=["研究气侯变化"]*3+["研究气候变化"]))
        log = []
        scan_proof.resolve_lines({2: rows}, log)
        self.assertEqual(log, [dict(page=2, rule="OCR consensus", before="研究气侯变化", after="研究气候变化")])
        self.assertEqual(rows[-1]["text"], "研究气候变化")

    def test_doubtful_wrap_is_reported_without_rewriting(self):
        lines = [row("需要关注区域性坏", 100), row("境保护以及社会发展。", 117)]
        lines[0]["text"] = "规划时还需要关注区域性坏"
        lines += [row("区域性环境保护与可持续发展", 200+20*i) for i in range(7)]
        self.assertEqual(scan_proof.doubtful_wraps({9: lines}), {9: ["区域性坏境保护"]})
        self.assertTrue(lines[0]["text"].endswith("坏"))
        lines[1]["x"] += 150
        self.assertFalse(scan_proof.doubtful_wraps({9: lines}))

    def test_consensus_protects_speakers(self):
        line = dict(text="李华：研究气侯变化", alternatives=["李华：研究气侯变化"] + ["李明：研究气候变化"] * 3)
        scan_proof.resolve_lines({2: [line]})
        self.assertEqual(line["text"], "李华：研究气候变化")

    def test_speaker_changes_require_credits(self):
        labels = ["李明"]*18 + ["陈青"]*12 + ["李眀", "李眇", "李昩"]
        pages = set(range(1, 7))
        cfg = dict(_plain_pages=pages, _ocr_lines={n: [] for n in pages})
        cfg["_ocr_lines"][4] = [row(label+"：发言。", 100) for label in labels]
        self.assertFalse(scan_proof.speaker_labels(None, pages, cfg))
        cfg["author"] = "李明、陈青"
        self.assertEqual(scan_proof.speaker_labels(None, pages, cfg)["李眀"], "李明")
        cfg["author"] += "、李眀"
        self.assertNotIn("李眀", scan_proof.speaker_labels(None, pages, cfg))


if __name__ == "__main__":
    unittest.main()
