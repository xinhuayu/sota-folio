"""PDF bookmark destinations, legacy glyphs, and cover handling."""
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from xml.etree import ElementTree as ET

import pymupdf as fitz
from PIL import Image

from sota_folio.convert.epub.cleanup import collection_title, repair_legacy_readings
from sota_folio.pdf.converter import find_headings, trim_cover_padding, convert
from sota_folio.pdf.text import _span_text, pdf_author
from sota_folio.pdf.vector import stacked_fractions


def main():
    assert pdf_author("example.org 作者甲") == "作者甲"
    assert pdf_author("A. Person") == "A. Person"
    assert _span_text([dict(text="\ue796",font="ABCDEF+SimSun")])[0] == "⋮"
    assert _span_text([dict(text="\ue796",font="Other")])[0] == "\ue796"
    assert repair_legacy_readings("山（sh\ue563n）") == "山（shān）"
    assert repair_legacy_readings("x\ue563n") == "x\ue563n"
    title = "作者甲：文集（全三册）（重磅示例宣传文字仅供测试！）"
    assert collection_title(title,"作者甲") == "文集（全三册）"
    assert collection_title(title,"作者乙") == title
    art = Image.new("RGB", (400,600), "white")
    art.paste("blue",(50,0,350,600))
    assert trim_cover_padding(art).size == (304,600)
    assert trim_cover_padding(Image.new("RGB",(400,600),"white")).size == (400,600)
    with fitz.open() as doc, TemporaryDirectory() as folder:
        for n in range(12):
            p = doc.new_page()
            if n in (0,1,2,3,8,11):
                title = {0:"目录", 1:"出版说明", 2:"前言", 3:"前言", 8:"山川与河流", 11:"附录资料"}[n]
                p.insert_text((72,110),title,fontname="china-s",fontsize=24)
            if n == 0:
                p.insert_text((72,170),"山川与河流",fontname="china-s")
            elif n != 2:
                p.insert_text((72,185),"A paragraph that must remain readable.",fontsize=12)
        doc.set_toc([[1,"前言",4],[1,"山川与河流",5],[1,"附录资料",6]])
        pages = set(range(1,13))
        headings,_,repairs = find_headings(doc,{},pages,[])
        assert [(r['from_page'],r['to_page']) for r in repairs] == [(5,9),(6,12)], repairs
        assert find_headings(doc,{},set(range(4,7)),[])[2] == []
        manual = [{"title":"山川与河流","page":5,"level":1}]
        assert find_headings(doc,{"chapters":manual},pages,[])[0] == manual
        doc[9].insert_text((72,110),"山川与河流",fontname="china-s",fontsize=24)
        assert not any(r["from_page"]==5 for r in find_headings(doc,{},pages,[])[2])
        doc.set_toc([[1,"前言",4],[1,"附录资料",6]])
        source = Path(folder)/"source.pdf"
        target = Path(folder)/"output.epub"
        doc.save(source)
        report = convert(source,target,dict(ocr_language="zh-Hans-CN",ocr="off"))
        assert any(h["title"]=="出版说明" for h in report["headings"])
        with ZipFile(target) as z:
            roots = [ET.fromstring(z.read(n)) for n in z.namelist() if n.startswith("OEBPS/s") and n.endswith(".xhtml")]
            assert any(h.get("data-source-pages")=="12" and h.text=="附录资料"
                       for tree in roots for h in tree.findall(".//{*}h1"))
    with fitz.open() as doc, TemporaryDirectory() as folder:
        import io
        data = io.BytesIO()
        art.save(data, "PNG")
        first = doc.new_page()
        first.insert_image(first.rect, stream=data.getvalue(), keep_proportion=False)
        for title in ("前言内容", "前言内容", "第一章", "第二章"):
            page = doc.new_page()
            page.insert_text((72,110), title, fontname="china-s", fontsize=24)
            if len(doc) > 2:
                page.insert_text((72,190), "Main text and explanatory notes. " * 2)
                page.insert_text((72,215), "Additional text for the next paragraph.")
        doc.set_toc([[1,"前言内容",2],[2,"前言内容",3],[1,"第一章",4],[1,"第二章",5]])
        source = Path(folder)/"cover.pdf"
        output = Path(folder)/"book.epub"
        doc.save(source)
        report = convert(source,output,dict(ocr_language="zh-Hans-CN"))
        assert report["dedicated_pdf_cover"]
        assert [h["title"] for h in report["headings"]].count("前言内容") == 1
        assert report["headings"][0]["title"] == "前言内容"
        with ZipFile(output) as z:
            assert Image.open(io.BytesIO(z.read("OEBPS/cover.png"))).size == (304,600)
        # A small corner graphic makes this a composite cover. Preserve the
        # rendered image without generating another page of OCR fragments.
        doc[0].insert_image(fitz.Rect(500, 790, 550, 810), stream=data.getvalue())
        overlay = Path(folder)/"overlay.pdf"
        doc.save(overlay)
        composite = Path(folder)/"overlay.epub"
        result = convert(overlay, composite, dict(ocr_language="zh-Hans-CN"))
        assert result["dedicated_pdf_cover"]
        with ZipFile(composite) as z:
            cover = Image.open(io.BytesIO(z.read("OEBPS/cover.png")))
            assert cover.width > 0 and cover.height > 0
            assert not any(b'data-source-pages="1"' in z.read(n)
                           for n in z.namelist() if n.startswith("OEBPS/s") and n.endswith(".xhtml"))
    with fitz.open() as doc:
        p=doc.new_page()
        p.insert_text((100,98),"1",fontsize=9)
        p.insert_text((100,109),"2",fontsize=9)
        bars=[(fitz.Point(98,100),fitz.Point(107,100))]
        assert stacked_fractions(p,bars)
        p.insert_link(dict(kind=fitz.LINK_GOTO, **{"from":fitz.Rect(96,88,112,102)}, page=0))
        assert not stacked_fractions(doc.reload_page(p),bars)
    print("PDF destination, cover, metadata, citation and legacy code checks passed.")


if __name__ == "__main__":
    main()
