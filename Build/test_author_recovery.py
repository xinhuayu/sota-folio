"""Local creator recovery and false-positive checks."""

import unittest
from xml.etree import ElementTree as ET

from sota_folio.authors import detect, recover, set_author, unknown


class AuthorRecovery(unittest.TestCase):
    def test_placeholders(self):
        for value in (
            "Unknown",
            " 未知 ",
            "未知作者",
            "作者不詳",
            "UNKNOWN AUTHOR",
            "",
        ):
            self.assertTrue(unknown(value))
        for value in ("Anonymous", "佚名", "Unknown Press"):
            self.assertFalse(unknown(value))

    def test_credits(self):
        for title, text, author in [
            ("Quiet Days by Alex Lee", "", "Alex Lee"),
            (
                "Around Town",
                "Around Town\nJo Green\nCopyright © 2021 by Jo Green",
                "Jo Green",
            ),
            ("The Road", "By Mia Lake and Jan Hill", "Mia Lake; Jan Hill"),
            ("春日", "版权信息\n作者：[美]安娜·格林\n译者：张三", "安娜·格林"),
            ("春日", "春日／李雲著；王春譯", "李雲"),
            ("春日", "春日\n張華 陳文/著", "張華、陳文"),
            ("春日（林明）", "春日林明著出版社", "林明"),
            (
                "A Story",
                "Names: Green, Mia, 1980– author. | Lake, Jan, author. Title: A Story",
                "Mia Green; Jan Lake",
            ),
        ]:
            with self.subTest(title=title):
                self.assertEqual(detect(title, [text])[0], author)

    def test_abstain(self):
        for t in (
            "Foreword\nBy Mia Lake",
            "Also by John Doe",
            "Translated by Ann Green",
            "Copyright © 2020 by Ann Green",
            "By Anne Rice\nBy Joe Lake",
            "译者：李华",
            "作者：未知",
            "作者：北方出版社",
            "责任编辑：刘文",
            "作者：林明\n作者：张三",
        ):
            self.assertFalse(detect("Book", [t])[0], t)
        self.assertFalse(detect("Water (Revised Edition)", [])[0])
        self.assertFalse(detect("Book translated by Mia Green", [])[0])

    def test_cover(self):
        self.assertEqual(
            detect("春日", [], pictures=lambda: ["春日\n[英]安妮·李——著\n王明译"])[0],
            "安妮·李",
        )
        self.assertFalse(
            detect("A Book", [], pictures=lambda: ["Also by Alex Green"])[0]
        )

    def test_conversion_and_repair(self):
        import tempfile
        from pathlib import Path
        from zipfile import ZipFile

        from Build.test_kindle_transfer import make_covered_kfx
        from sota_folio.convert.kfx.writer import inspect_kfx
        from sota_folio.convert.pipeline import convert_book
        from sota_folio.kindle import audit, kfx_repair, repair

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_covered_kfx(root)
            src = root / "input.epub"
            with (
                ZipFile(root / "Cover source.epub") as original,
                ZipFile(src, "w") as z,
            ):
                for name in original.namelist():
                    data = original.read(name)
                    if name == "book.opf":
                        data = data.replace(b"Test Author", b"Unknown")
                        data = data.replace(
                            b"</manifest>",
                            b'<item id="nav" properties="nav" href="nav.xhtml" media-type="application/xhtml+xml"/></manifest>',
                        )
                        z.writestr(
                            "nav.xhtml",
                            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Contents</title></head><body><nav epub:type="toc"><ol><li><a href="body.xhtml">Opening</a></li></ol></nav></body></html>',
                        )
                    if name == "body.xhtml":
                        data = data.replace(b"<body>", b"<body><p>By Robin Stone</p>")
                    z.writestr(name, data)
            output = root / "converted.kfx"
            convert_book(src, output, defer_report=True)
            self.assertEqual(
                inspect_kfx(output)["metadata"]["authors"], ["Robin Stone"]
            )
            docs = root / "documents"
            docs.mkdir()
            (root / "system/thumbnails").mkdir(parents=True)
            book = docs / "test.kfx"
            kfx_repair.change_author(output, book, "Robin Stone", "Unknown")
            identity = kfx_repair.identifiers(book)
            row = audit.inspect(book, "documents/test.kfx")
            self.assertTrue(row["metadata_only"])
            self.assertTrue(row["optional"])
            result = repair.replace(
                row, {"kind": "folder", "path": str(root)}, root / "backups"
            )
            self.assertEqual(result["author"], "Robin Stone")
            self.assertEqual(identity, kfx_repair.identifiers(book))
            self.assertEqual(list(docs.glob("*.kfx")), [book])
            self.assertEqual(len(list((root / "system/thumbnails").glob("*.jpg"))), 1)

    def test_creator_roles(self):
        for xml in (
            "<creator>Joe Doe</creator>",
            '<creator role="trl">Unknown</creator>',
            "<creator>Unknown</creator><creator>Jean Lee</creator>",
        ):
            meta = ET.fromstring(
                "<metadata><title>Book by Alex Green</title>" + xml + "</metadata>"
            )
            self.assertEqual(recover(meta, [], ""), ("", ""))
        meta = ET.fromstring("<metadata><title>Book by Alex Green</title></metadata>")
        set_author(meta, recover(meta, [], "")[0])
        self.assertEqual(meta.findtext("{*}creator"), "Alex Green")


if __name__ == "__main__":
    unittest.main()
