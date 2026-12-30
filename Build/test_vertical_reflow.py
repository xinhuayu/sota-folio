"""Vertical source layout and output direction are independent."""

from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from sota_folio.convert.epub.cleanup import clean_css
from sota_folio.pdf import vertical
from sota_folio.pdf.text import markup
from sota_folio.books import Settings, settings_from, shared_values
from sota_folio.convert.pipeline import convert_book
from sota_folio.convert.kfx.writer import _run


def test_columns():
    def column(x, y, txt, **kwargs):
        return dict(
            x=x,
            y=y,
            text=txt,
            vertical_pitch=20,
            vertical_indent=(y - 20) / 20,
            vertical_start=y > 40,
            continuing_indent=True,
            bottom=600,
            **kwargs,
        )

    prev = dict(vertical=True, short=False, page=1, row=column(250, 60, "此段的線"))
    stats = {}
    assert not vertical.paragraph_start(prev, column(215, 60, "索在此"), 1, stats)
    assert not vertical.paragraph_start(prev, column(510, 60, "索在此"), 2, stats)
    assert vertical.paragraph_start(prev, column(215, 100, "下一段"), 1, stats)
    assert vertical.paragraph_start(prev, column(215, 60, "○新注"), 1, stats)
    assert vertical.paragraph_start(prev, column(215, 60, "新章"), 3, stats)
    assert vertical.paragraph_start(
        dict(prev, short=True), column(215, 60, "下文"), 1, stats
    )
    assert not vertical.paragraph_start(
        dict(prev, short=True), column(215, 60, "，下文"), 1, stats
    )
    row = dict(x=80, right=128, y=10, bottom=298, text="甲乙丙丁戊己")
    marks = [(1, 3, "u"), (0, 4, "strong")]
    row.update(side_marks=marks, marked_source=row["text"])
    assert (
        markup(vertical.marked_text(row, row["text"]))
        == "<strong>甲<u>乙丙</u>丁</strong>戊己"
    )
    assert markup(vertical.marked_text(row, "重校")) == "重校"
    assert settings_from({"writing_mode": "wrong"}).writing_mode == "auto"
    assert (
        shared_values(Settings(writing_mode="vertical-rl"))["writing_mode"]
        == "vertical-rl"
    )


def test_type():
    css = clean_css(
        "p{font-family:serif;font-size:11pt} strong{font-size:1.3em;font-weight:bold}",
        kfx=True,
        preserve_scale=True,
    )
    assert (
        "font-family" not in css
        and "0.917rem" in css
        and "1.3em" in css
        and "bold" in css
    )
    from sota_folio.pdf import vertical_type, paddle_worker
    import sys

    if not (paddle_worker.PACK / "lib").exists():
        return
    sys.path.insert(0, str(paddle_worker.PACK / "lib"))
    import numpy as np

    im = np.full((900, 470), 255, dtype=np.uint8)
    rows = []
    for x in (100, 220, 340):
        y = 40
        for i in range(12):
            enlarged = x == 220 and 2 <= i < 8
            pitch = 63 if enlarged else 52
            width = 26 if enlarged and i != 5 else 19
            mid = y + pitch // 2
            im[mid - 18 : mid + 18, x - width : x + width] = 0
            y += pitch
        rows.append(
            dict(
                x=x - 26, right=x + 26, y=40, bottom=y, text="甲乙丙丁戊日庚辛壬癸子丑"
            )
        )
    vertical_type.annotate(rows, im)
    assert (2, 8, "strong") in rows[1]["print_spans"], rows
    assert all(not r.get("print_spans") for r in rows[::2])


def test_layout():
    with TemporaryDirectory() as folder:
        root = Path(folder)
        src = root / "source.txt"
        src.write_text(
            "山河與風景\n\n長江兩岸，春風又綠。\n\n這是第二段。", encoding="utf8"
        )
        for mode, direction in [("vertical-rl", "rtl"), ("horizontal-tb", "ltr")]:
            for ext in ("epub", "kfx"):
                dest = root / (mode + "." + ext)
                report = convert_book(
                    src,
                    dest,
                    dict(writing_mode=mode, simplify_chinese=True, ocr="off"),
                    defer_report=True,
                )
                if ext == "kfx":
                    assert report["validation"]["writing_mode"] == mode
                    back = root / (mode + "-back.epub")
                    _run("convert", "-q", dest, back)
                else:
                    back = dest
                with ZipFile(back) as z:
                    opf = z.read(
                        next(n for n in z.namelist() if n.endswith(".opf"))
                    ).decode()
                    assert "长江" in "".join(
                        z.read(n).decode() for n in z.namelist() if n.endswith("xhtml")
                    )
                    if ext == "epub":
                        assert 'page-progression-direction="' + direction + '"' in opf
                        assert mode in opf


if __name__ == "__main__":
    test_type()
    test_columns()
    test_layout()
    print("Vertical reflow and writing mode checks passed")
