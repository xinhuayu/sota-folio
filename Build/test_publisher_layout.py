"""Synthetic book regressions for publisher indexes, headings and figure overlays."""
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pymupdf as fitz
from PIL import Image

from Build.test_content_regressions import make_epub
from sota_folio.marks import KNOWN_SITES
from sota_folio.convert.epub.cleanup import clean_epub
from sota_folio.convert.kfx.writer import _index_markers, _kfx_authors
from sota_folio.pdf.converter import (
    front_metadata, index_entries, index_gutter, landscape_plate, margin_download, page_artwork, page_lines, plate_image, spelled_chapters,
)


def test_epub(folder):
    source, patched, result = (folder / f"{i}.epub" for i in range(3))
    make_epub(source, extra='<a href="kindle:embed:0001?mime=image/jpg">Cover</a>')
    with ZipFile(source) as src, ZipFile(patched, "w") as dst:
        for n in src.namelist():
            data = src.read(n)
            if n.endswith(".opf"):
                data = data.replace(b"<spine>", b'<spine page-map="pm">').replace(
                    b"</manifest>", b'<item id="pm" href="map.xml" media-type="application/oebps-page-map+xml"/></manifest>')
            dst.writestr(n, data)
        dst.writestr("OEBPS/map.xml", '<page-map><page href="a.xhtml#one"/><page href="b.xhtml#absent"/></page-map>')
    clean_epub(patched, result)
    with ZipFile(result) as z:
        assert b"kindle:embed:" not in z.read("OEBPS/a.xhtml")
        assert [e.get("href") for e in ET.fromstring(z.read("OEBPS/map.xml"))] == ["a.xhtml#one"]
    tree = ET.fromstring(_index_markers(
        b'<div xmlns="http://www.w3.org/1999/xhtml"><p><span id="x" class="index-creation"/>Alpha'
        b'<span id="y" class="index-creation"/>Beta</p></div>'))
    assert tree[0].get("id") == "x" and tree[0][1].get("id") == "y" and tree[0][1].text
    pkg = ET.fromstring('<package><metadata><creator>A</creator><creator>B</creator></metadata></package>')
    _kfx_authors(pkg)
    assert pkg[0][0].text == "A & B"


def test_pdf():
    rows = [dict(x=x, right=x+75, y=y, bottom=y+10, size=10, text=t) for x,y,t in (
        (35, 20, "Alpha, 1,"), (48, 32, "2"), (35, 44, "Beta, 3"),
        (212, 20, "Gamma, 4"), (212, 32, "Omega, 5"))]
    entries = index_entries(rows, index_gutter(rows, 400))
    assert [r["text"] for r in entries] == ["Alpha, 1, 2", "Beta, 3", "Gamma, 4", "Omega, 5"]
    with fitz.open() as doc:
        for name in ("A Sample Title", "T E S T A U T H O R", "© University Press 2025",
                     "Test Author is a researcher at University Press."):
            doc.new_page().insert_text((70, 100), name)
        assert front_metadata(doc, "ASampleTitle") == ("A Sample Title", "Test Author")
    with fitz.open() as doc:
        for name in ("Part I", "C H A P T E R O N E", "Chapter Twenty-One", "Index"):
            doc.new_page().insert_text((70, 100), name)
        heads = spelled_chapters(doc, {}, range(1, 5))
        assert [h["level"] for h in heads] == [1, 2, 2, 1]
        assert not spelled_chapters(doc, {}, [1, 2])
        doc.new_page().insert_text((70, 100), "Chapter One")
        assert len(spelled_chapters(doc, {}, range(1, 6))) == 4
        page = doc.new_page(width=400, height=600)
        row = dict(text="Downloaded from https://example.invalid", x=375, right=390, y=90, bottom=300)
        # One notice from an unknown site can be a citation. Repeated margin stamps are not.
        assert not margin_download(row, page, {})
        repeated = {"_ocr_lines": {i: [dict(row, x=40, right=240, y=30, bottom=40)] for i in (1, 2, 3)}}
        assert margin_download(row, page, repeated)
        assert not margin_download(row, page, {**repeated, "remove_watermark": False})
        assert not margin_download(dict(row, x=60, right=250), page, repeated)
        row["text"] = f"Downloaded from https://{KNOWN_SITES[0]}"
        assert margin_download(row, page, {}) and not margin_download(row, page, {"remove_watermark": False})
        assert not margin_download(dict(row, x=60, right=250), page, {})
        data = io.BytesIO()
        Image.new("RGB", (250, 150), "gray").save(data, "PNG")
        page.insert_image((65, 100, 315, 250), stream=data.getvalue())
        page.insert_text((72, 130), "Legend")
        page.insert_text((72, 270), "Figure 1. Results")
        assert any(fitz.Point(75, 125) in rect for rect, _ in page_artwork(page, {}, page_lines(page, {})))
        for x in range(100, 300, 25):
            page.insert_text((x, 230), "Label", rotate=90)
        page.set_rotation(90)
        assert landscape_plate(page)
        with Image.open(io.BytesIO(plate_image(page, {})["image"])) as im:
            assert im.getextrema()[0][0] < 200 and im.height > im.width


def test_integrity(folder):
    from Build.test_content_regressions import NAV
    from sota_folio.convert.epub.structure import validate_epub
    from sota_folio.convert.kfx.navigation import verify_navigation, illustration_count
    from sota_folio.convert.kfx.writer import _run
    from sota_folio.convert.pipeline import convert_book
    from sota_folio.convert.azw3.writer import read_navigation
    from sota_folio.filenames import plan_kindle_names, pinyin_title
    from sota_folio.kindle.transfer import copy_to_folder

    stems = ["Same", "same", "Same (2)", "a"*255, "a"*255, pinyin_title("李"), pinyin_title("里")]
    names = plan_kindle_names(stems, ".kfx", 30)
    assert len({n.casefold() for n, _ in names}) == len(stems)
    assert names[1] == ("same (3).kfx", True) and names[-1][1]
    device = folder / "device"
    device.mkdir()
    for i, (name, numbered) in enumerate(names):
        src = folder / name
        src.write_bytes(bytes([i]))
        copy_to_folder(src, device, replace_existing=not numbered, backup_folder=folder / "backups")
    assert len(list(device.iterdir())) == len(stems)

    pkg = ET.fromstring('<package><metadata><creator id="ed">Editor</creator><creator id="au">Writer</creator>'
                        '<meta refines="#ed" property="role">edt</meta><meta refines="#au" property="role">aut</meta>'
                        '</metadata></package>')
    _kfx_authors(pkg)
    assert pkg[0][0].text == "Writer"
    figure = ET.fromstring('<figure><img src="a"/><object><img src="a"/></object><img src="a"/></figure>')
    assert illustration_count(list(figure.iter())) == 2
    test = folder / "test.epub"
    make_epub(test, extra='<a href="b.xhtml#missing">Note</a><img src="lost.png" alt="Missing"/>')
    issues = verify_navigation(test, {"landmarks": [{"landmark_type":"StartReading","href":"#one"}]},
                               [("missing.xhtml", "absentshortsection")])
    assert all(any(word in issue for issue in issues) for word in ("body links", "illustration", "missing.xhtml")), issues
    with ZipFile(test) as src, ZipFile(folder/"bad.epub", "w") as dst:
        for n in src.namelist():
            dst.writestr(n.replace("a.xhtml", "a.html"), src.read(n).replace(b"a.xhtml", b"a.html"))
    try:
        validate_epub(folder/"bad.epub")
    except ValueError as error:
        assert "Broken anchor" in str(error)
    else:
        raise AssertionError("Missing fragment in HTML chapter accepted")

    svg = ('<a href="b.xhtml#two"><svg xmlns="http://www.w3.org/2000/svg" id="art" width="80" height="50">'
           '<rect width="70" height="40" fill="red"/></svg></a>Following text.')
    make_epub(test, nav=NAV.replace("b.xhtml#two", "a.xhtml#one"), extra=svg)
    kfx = folder / "export.kfx"
    result = convert_book(test, kfx)
    assert result["status"] == "passed" and result["validation"]["navigation"]["contents_links_retargeted"], result
    _run("convert", "--quiet", kfx, folder/"read.epub")
    with ZipFile(folder/"read.epub") as z:
        entries = read_navigation(z, "OEBPS/nav.xhtml", None)
        targets = {e.label: e[0][0] for e in entries}
        assert targets["Chapter 2"] != targets["Chapter 1"]
        assert b"Second chapter text" in z.read(targets["Chapter 2"])
        body = ET.fromstring(z.read(targets["Chapter 1"]))
        assert body.find(".//{*}img") is not None and "Following text." in "".join(body.itertext())

    with fitz.open() as doc:
        for title in ("Chapter One", "Chapter 2", "Chapter Three", "Chapter 4"):
            page = doc.new_page(width=400, height=600)
            page.insert_text((50, 90), title, fontsize=19)
            page.insert_text((50, 120), "The body of this chapter is ordinary prose.")
        page = doc.new_page(width=400, height=600)
        for x in range(55, 270, 24):
            page.insert_text((x, 540), "Reading the sentence in print.", rotate=90)
        page.draw_line((30,560),(330,560))
        page.set_rotation(90)
        assert not landscape_plate(page)
        doc.save(folder/"book.pdf")
    report = convert_book(folder/"book.pdf", folder/"book.epub", {"ocr":"off"})
    assert len(report["headings"]) == 4
    with ZipFile(folder/"book.epub") as z:
        assert any(b"Reading the sentence" in z.read(n) for n in z.namelist() if n.endswith(".xhtml"))


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        test_epub(Path(folder))
        test_integrity(Path(folder))
    test_pdf()
    print("Publisher navigation and PDF plate checks passed.")
