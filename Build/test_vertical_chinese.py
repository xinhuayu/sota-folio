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
        text=text, x=x, right=x + 30, y=y, bottom=y + 27 * len(text), size=27 * len(text), words=[]
    )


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
    assert [r["text"][:2] for r in vertical.ordered(rows)] == ["第一", "下一", "第三", "第四"]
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
        converter.reconcile_bookmarks([1, 2], {"_vertical_pages": {1, 2}}, {1, 2}, destination, [], [])
    assert destination[0]["page"] == 2
    with TemporaryDirectory() as folder:
        src = Path(folder) / "input.pdf"
        dst = src.with_suffix(".epub")
        with pymupdf.open() as doc:
            page = doc.new_page(width=400, height=400)
            page.insert_image(
                page.rect,
                stream=pymupdf.Pixmap(pymupdf.csGRAY, 400, 400, bytes([233]) * 160000, False).tobytes(),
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
                text.index("第一列") < text.index("下一段") < text.index("第三列") < text.index("第四列")
            )
            assert "vertical-rl" not in text
        sparse = [rows[0], rows[2]]
        assert not vertical.is_vertical(sparse)
        with patch.object(converter, "local_ocr", return_value={1: deepcopy(sparse)}):
            manual = converter.convert(
                src, src.with_name("manual.epub"), dict(options, text_direction="vertical")
            )
            assert manual["ocr_details"]["vertical_pages"] == [1]
        with patch.object(converter, "local_ocr", return_value={1: deepcopy(horizontal)}):
            normal = converter.convert(
                src, src.with_name("horizontal.epub"), dict(options, text_direction="horizontal")
            )
            assert not normal["ocr_details"].get("vertical_pages")
    print("Vertical Chinese scan checks passed")


if __name__ == "__main__":
    main()
