"""Synthetic overlay, image, OCR and integrity regression checks."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
from unittest.mock import patch
from zipfile import ZipFile

import pymupdf as pdf
from PIL import Image, ImageDraw

from sota_folio.cancellation import ConversionCancelled, cancellable
from sota_folio.pdf.cleaner import core
from sota_folio.pdf.cleaner.gui import pdfs_in
from sota_folio.pdf.converter import convert
from sota_folio.pdf.preprocess import automatic_candidate, prepared_pdf
from sota_folio.pdf.scanner import clean_ocr_image


def test(root):
    source = root / "overlay.pdf"
    logo = Image.new("RGB", (40, 16), "navy")
    buf = io.BytesIO()
    logo.save(buf, "PNG")
    with pdf.open() as doc:
        for n in range(4):
            page = doc.new_page(width=440, height=600)
            page.insert_text((30, 45), "Quarterly report")
            for i in range(9):
                page.insert_text((35, 100+35*i), f"Section {n+1} item {i}. DRAFT appears in genuine text.")
            page.insert_image(pdf.Rect(20, 540, 100, 572), stream=buf.getvalue())
            origin = pdf.Point(110, 310)
            page.insert_text(origin, "DRAFT", fontsize=52, color=(.8,)*3,
                             morph=(origin, pdf.Matrix(35)))
        doc[0].insert_link(dict(kind=pdf.LINK_GOTO, page=2,
                                **{"from":pdf.Rect(30, 30, 130, 50)}))
        doc.set_toc([[1, "Opening", 1], [1, "Closing", 3]])
        doc.save(source)
    original = hashlib.sha256(source.read_bytes()).hexdigest()
    marks = core.find_watermarks(source)
    chosen = [c for c in marks if automatic_candidate(c)]
    assert [c.text for c in chosen] == ["DRAFT"]
    image = next(c for c in marks if c.kind == "image")
    _, boxes, count = core.preview(source, 1, 350, 470, chosen[0])
    assert boxes and count == 4
    preview, _, _ = core.preview(source, 1, 350, 470, result=(chosen,None))
    report = core.remove_watermarks(source,chosen)
    with pdf.open(report.output) as doc:
        assert core._render(doc[0],350,470)[0] == preview
        assert len(doc.get_toc()) == 2 and doc[0].get_links()[0]["page"] == 2
        assert all(p.get_text().count("DRAFT")==9 and p.get_images() for p in doc)
    assert pdfs_in([root]) == [source]
    assert core.default_output(source).stem.endswith("-2")
    with pdf.open(core.remove_watermarks(source,[image]).output) as doc:
        assert all(not p.get_images() and "Quarterly report" in p.get_text() for p in doc)
    with prepared_pdf(source,{"remove_watermark":False}) as (path, info):
        assert path==source and info["status"]=="disabled"
    with prepared_pdf(source,{"start_page":2,"end_page":3}) as (path,info):
        assert info["removed_pages"]==[2,3]
        with pdf.open(path) as doc:
            assert [p.get_text().count("DRAFT") for p in doc]==[10,9,9,10]
    assert not path.exists()
    real_apply=core._apply
    def damage(view, document, *args, **kwargs):
        result = real_apply(view, document, *args, **kwargs)
        if result[0][1]:
            document.pages[1].contents_add(b"q 0 g 30 10 80 20 re f Q")
        return result
    with patch.object(core,"_apply",damage):
        blocked=root/"unsafe.pdf"
        try:
            core.remove_watermarks(source,chosen,blocked)
        except core.IntegrityError as problem:
            assert problem.pages=={2} and not blocked.exists()
        else:
            raise AssertionError("Invalid PDF saved")
        with prepared_pdf(source,{}) as (path,info):
            assert info["retained_pages"]==[2] and info["removed_pages"]==[1,3,4]
            with pdf.open(path) as doc:
                assert [p.get_text().count("DRAFT") for p in doc]==[9,10,9,9]
    with patch.object(core,"find_watermarks",side_effect=ValueError("damaged PDF")):
        with prepared_pdf(source,{}) as (path,info):
            assert path==source and info["status"]=="original"
    with cancellable(threading.Event()):
        with patch.object(core,"find_watermarks",side_effect=ConversionCancelled()):
            try:
                with prepared_pdf(source,{}):
                    raise AssertionError("cancellation ignored")
            except ConversionCancelled:
                pass
    dest=root/"converted.epub"
    result=convert(source,dest,{"ocr_language":"en-US"})
    assert result["pdf_cleanup"]["removed_pages"]==[1,2,3,4]
    with ZipFile(dest) as z:
        assert json.loads(z.read("OEBPS/source-map.json"))["pdf_sha256"]==original
    assert hashlib.sha256(source.read_bytes()).hexdigest()==original

    paper=Image.new("RGB",(440,600),(225,217,195))
    for y in range(80,500,24):
        ImageDraw.Draw(paper).rectangle((35,y,360,y+5),fill="black")
    gray=paper.convert("L")
    stats={}
    cleaned=clean_ocr_image(gray,stats,1)
    assert cleaned.getpixel((10,10))>246 and cleaned.getpixel((50,82))<35
    assert stats["paper_whitened_pages"]==[1]
    scan=root/"paper.pdf"
    with pdf.open() as doc:
        buf=io.BytesIO()
        paper.save(buf,"PNG")
        page=doc.new_page(width=440,height=600)
        page.insert_image(page.rect,stream=buf.getvalue())
        page.insert_text((40,55),"Text layer",render_mode=3)
        doc.save(scan)
    preview,_,_=core.preview(scan,1,350,470,result=([],"light"))
    result=core.remove_watermarks(scan,background="light")
    assert result.pages_whitened==[1]
    with pdf.open(result.output) as doc:
        assert "Text layer" in doc[0].get_text()
        assert core._render(doc[0],350,470)[0]==preview


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        test(Path(tmp))
    print("PDF cleaner passed overlay selection, preview, OCR, links, rollback and source integrity.")
