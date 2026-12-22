"""Vertical reading order, conservative punctuation, and mixed-layout controls."""

from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile
from xml.etree import ElementTree as ET
import pymupdf
from PIL import Image, ImageDraw
from sota_folio.pdf import converter, vertical
from sota_folio.books import Book, Settings, conversion_config, shared_values


def row(x, y, text):
    return dict(
        text=text,
        x=x,
        right=x + 30,
        y=y,
        bottom=y + 27 * len(text),
        size=27 * len(text),
        words=[],
    )


def check_folios():
    from types import SimpleNamespace

    rect = pymupdf.Rect(0, 0, 400, 600)
    pages = {}
    for n, label in enumerate(["一", "二", "三", "四", "五", "四川"], 1):
        rows = [
            row(100, 20, "一二三四五六七八九十甲乙丙丁"),
            row(150, 20, "一二三四五六七八九十甲乙丙丁"),
            row(30, 100, "自然地理"),
            row(30, 420, label),
            row(200, 420, "四川"),
        ]
        for item in rows:
            item["size"] = 30
        pages[n] = rows
    doc = [SimpleNamespace(rect=rect)] * len(pages)
    assert id(rows[3]) not in vertical.margins(rows, rect, Counter())
    vertical._folio_slots(doc, pages, set(pages))
    assert vertical.margins(rows, rect, Counter()) == {id(rows[2]), id(rows[3])}
    assert id(rows[3]) not in vertical.margins(rows[3:] + rows[:2], rect, Counter())


def check_marks():
    # An old press gives punctuation wider spacing than prose.
    text = "東西南北天地日月春夏秋冬"
    ink = Image.new("L", (27, 12 * 27 + 2 * 40))
    draw = ImageDraw.Draw(ink)
    cursor = 0
    for char in "東西南北，天地日月，春夏秋冬":
        if char == "，":
            draw.ellipse((12, cursor + 16, 17, cursor + 23), fill=255)
            cursor += 40
        else:
            draw.rectangle((4, cursor + 3, 23, cursor + 23), fill=255)
            cursor += 27
    data = ink.tobytes()
    projection = [data[i : i + 27].count(255) for i in range(0, len(data), 27)]
    assert vertical._spaced_marks(ink, projection, text) == "東西南北，天地日月，春夏秋冬"
    assert vertical._spaced_marks(ink, projection, text[:-1]) == text[:-1]
    # A dropped OCR character must not silently shift the next punctuation.
    assert vertical._spaced_marks(ink, projection, text + "水") == text + "水"
    image = Image.new("L", (100, 216), 255)
    draw = ImageDraw.Draw(image)
    for i in range(8):
        y = 27 * i
        if i in (2, 5):
            a, b = (15, 9) if i == 2 else (9, 15)
            draw.line([(34, y + a), (42, y + b), (47, y + b), (55, y + a)], fill=0, width=2)
        else:
            draw.rectangle((35, y + 4, 54, y + 22), fill=0)
    line = dict(row(30, 0, "看山水讀文章"), bottom=216)
    assert vertical.recover(image, line, 1, 27) == "看山（水讀）文章"
    draw.rectangle((30, 135, 57, 161), fill=255)
    assert vertical.recover(image, line, 1, 27) == line["text"]


def main():
    rows = [
        row(120, 20, "第四列也應當完整保留。"),
        row(240, 310, "下一段繼續"),
        row(180, 20, "第三列在左側接續文字"),
        row(240, 20, "第一列先讀然後向下"),
    ]
    assert vertical.is_vertical(rows)
    defaults = Book(Path("example.pdf"))
    assert conversion_config(defaults, ".kfx")["text_direction"] == "auto"
    for direction in ("vertical", "horizontal"):
        selection = Book(defaults.path, Settings(text_direction=direction))
        assert conversion_config(selection, ".epub")["text_direction"] == direction
        assert "text_direction" not in shared_values(selection.settings)
    try:
        vertical.direction({"text_direction": "bad"})
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid direction accepted")
    assert [r["text"][:2] for r in vertical.ordered(rows)] == [
        "第一",
        "下一",
        "第三",
        "第四",
    ]
    assert not vertical.is_vertical(rows[:1])
    horizontal = [dict(r, right=350, x=20, bottom=r["y"] + 20) for r in rows]
    assert not vertical.is_vertical(horizontal)
    assert not vertical.is_vertical(rows[:1] + horizontal)
    assert not vertical.is_vertical([row(40, i * 300, "同一行分成多個小區塊") for i in range(4)])
    image = Image.new("L", (100, 216), 255)
    draw = ImageDraw.Draw(image)
    for i in range(8):
        y = 27 * i
        if i == 3:
            draw.ellipse((42, y + 10, 47, y + 16), fill=0)
        elif i == 7:
            draw.ellipse((40, y + 8, 50, y + 18), outline=0, width=2)
        else:
            draw.rectangle((35, y + 4, 54, y + 22), fill=0)
    line = dict(row(30, 0, "看山水讀文章"), bottom=216)
    assert vertical.recover(image, line, 1, 27) == "看山水，讀文章。"
    assert vertical.recover(image, dict(line, text="看山水讀文"), 1, 27) == "看山水讀文"
    assert vertical.recover(image, dict(line, text="看山水，讀文章。"), 1, 27) == "看山水，讀文章。"
    line = dict(row(30, 10, "落日青川"), upright=["落日晴川", "落日晴川"])
    vertical.consensus([line], Counter(), [], 1)
    assert line["text"] == "落日青川"
    line["upright"] = ["落日晴川", "落日晴川"]
    vertical.consensus([line], Counter({"晴川": 4}), [], 1)
    assert line["text"] == "落日晴川"
    title = "二 山川與地理的關係"
    early = [row(150, 10, "一山川與地理的關係")]
    assert vertical.match_heading(early, title, converter.heading_key) == (0, 1)
    assert vertical.match_heading(early * 2, title, converter.heading_key) is None
    assert (
        vertical.match_heading(
            [row(150, 10, "一山川與地理的關係還有下文")], title, converter.heading_key
        )
        is None
    )
    assert vertical._historical_terms("探自南董殿所藏臺賢畫冊") == "採自南薰殿所藏聖賢畫冊"
    assert vertical._historical_terms("南董殿外，探自古書") == "南董殿外，探自古書"
    check_marks()
    check_folios()
    headings = [row(110, 20, "(2)山川與地埋")]
    assert vertical.match_heading(headings, "（2）山川與地理", converter.heading_key) == (0, 1)
    assert vertical.match_heading(headings * 2, "（2）山川與地理", converter.heading_key) is None
    contents = [dict(title="目次", page=1)]
    labels = ["山間的風", "夏日清晨", "春日遊記", "舊時庭院"]
    contents.extend(dict(title=label, page=i + 2) for i, label in enumerate(labels))
    entries = [dict(row(300 - 40 * i, 30, label + "……"), size=30) for i, label in enumerate(labels)]
    assert vertical.contents_pages(contents, {1}, {1: entries}, converter.heading_key) == {1}
    entries.append(dict(row(40, 20, "這一段文字不可刪除。"), size=30))
    assert not vertical.contents_pages(contents, {1}, {1: entries}, converter.heading_key)
    # The exact printed entry must not steal a destination with a one-glyph OCR error.
    destination = [dict(title="（2）山川與地理", level=1, page=2)]
    with patch.object(
        converter,
        "page_lines",
        side_effect=lambda page, cfg: (
            [dict(row(30, 20, "（2）山川與地理……"), size=16)] if page == 1 else headings
        ),
    ):
        converter.reconcile_bookmarks(
            [1, 2], {"_vertical_pages": {1, 2}}, {1, 2}, destination, [], []
        )
    assert destination[0]["page"] == 2
    with TemporaryDirectory() as folder:
        src = Path(folder) / "input.pdf"
        dst = src.with_suffix(".epub")
        with pymupdf.open() as doc:
            page = doc.new_page(width=400, height=400)
            page.insert_image(
                page.rect,
                stream=pymupdf.Pixmap(
                    pymupdf.csGRAY, 400, 400, bytes([233]) * 160000, False
                ).tobytes(),
            )
            doc.save(src)
        options = dict(
            ocr="force",
            ocr_language="zh-TW",
            images="ignore",
            skip_blank_pages=False,
            chapters=[dict(title="正文", page=1, level=1)],
        )
        from copy import deepcopy

        with patch.object(converter, "local_ocr", return_value={1: deepcopy(rows)}):
            result = converter.convert(src, dst, options)
        assert result["ocr_details"]["vertical_pages"] == [1]
        with ZipFile(dst) as z:
            text = "".join(
                "".join(ET.fromstring(z.read(n)).itertext())
                for n in z.namelist()
                if n.endswith(".xhtml")
            )
            assert (
                text.index("第一列")
                < text.index("下一段")
                < text.index("第三列")
                < text.index("第四列")
            )
            assert "vertical-rl" not in text
        sparse = [rows[0], rows[2]]
        assert not vertical.is_vertical(sparse)
        with patch.object(converter, "local_ocr", return_value={1: deepcopy(sparse)}):
            manual = converter.convert(
                src,
                src.with_name("manual.epub"),
                dict(options, text_direction="vertical"),
            )
            assert manual["ocr_details"]["vertical_pages"] == [1]
        with patch.object(converter, "local_ocr", return_value={1: deepcopy(horizontal)}):
            normal = converter.convert(
                src,
                src.with_name("horizontal.epub"),
                dict(options, text_direction="horizontal"),
            )
            assert not normal["ocr_details"].get("vertical_pages")
    print("Vertical Chinese scan checks passed")


if __name__ == "__main__":
    main()
