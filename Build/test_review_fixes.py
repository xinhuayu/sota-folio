"""Regression checks for review fixes: metadata, navigation, replacement and CSS."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile
import xml.etree.ElementTree as ET
import hashlib
import json
import pymupdf as fitz
from sota_folio.pdf.converter import convert, heading_match, load_config
from sota_folio.pdf.text import join_text, pdf_lines
from sota_folio.convert.epub.structure import validate_epub
from sota_folio.convert.epub.watermarks import clean_epub_watermarks
from sota_folio.convert.azw3.writer import Chapters


def test_pdf_invalid_text_layer(root):
    pdf, epub = root / 'control.pdf', root / 'control.epub'
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((72, 100), "What happens when searchable text contains a control character?")
        document.save(pdf)

    def damaged_text(page, **options):
        for line in pdf_lines(page, **options):
            line['text'] = line['text'].replace('What', 'W\x18at')
            yield line

    with patch('sota_folio.pdf.converter.pdf_lines', damaged_text):
        report = convert(pdf, epub, {'ocr': 'off', 'ocr_language': 'en-US'})
    assert report['cleanup']['invalid_xml_characters_replaced'] == 1
    assert validate_epub(epub)['status'] == 'passed'
    with ZipFile(epub) as archive:
        provenance = json.loads(archive.read('OEBPS/source-map.json'))
        assert 'W\ufffdat' in provenance['pages']['1']['text']
        chapter = ET.fromstring(archive.read('OEBPS/s000.xhtml'))
        assert 'W\ufffdat happens' in ''.join(chapter.itertext())


def main():
    assert join_text('indepe-', 'ndently', True) == 'independently'
    assert join_text('well', 'written', True) == 'well written'
    assert join_text('COVID-', '19', True) == 'COVID-19'
    assert heading_match([{'text':'Chapter 1 /'}, {'text':'Beginnings'}], 'Chapter 1: Beginnings') == (0,2)
    assert heading_match([{'text':'Chapter 2 Other'}], 'Chapter 1 Other') is None
    css=''.join(Chapters(None, [], None).declarations('font: italic bold 18pt/1.4 "Custom Face";', 'x.xhtml'))
    assert 'font-size:18pt;' in css and 'font-weight:bold;' in css and 'font-style:italic;' in css and 'line-height:1.4;' in css
    assert 'Custom' not in css
    with TemporaryDirectory() as tmp:
        root=Path(tmp); src=root/'book.pdf'
        test_pdf_invalid_text_layer(root)
        with fitz.open() as doc:
            for title in ['Chapter 1 / Beginnings','1.1 Detail','1.2 Further','Chapter 2 End']:
                page=doc.new_page()
                page.insert_text((72,90), title, fontsize=20)
                page.insert_textbox(fitz.Rect(72,120,500,600), ('This is readable English body text with enough words to identify the book language. ' * 9), fontsize=12)
            doc.set_toc([[1,'Chapter 1: Beginnings',1],[2,'1.1 Detail',2],[2,'1.2 Further',3],[1,'Chapter 2 End',4]])
            doc.save(src)
        before=hashlib.sha256(src.read_bytes()).digest()
        config=root/'config.json';config.write_text('{"azw3_text_compression":"compact"}')
        assert load_config(config,4)['azw3_text_compression']=='compact'
        epub=root/'book.epub'; convert(src,epub,{'ocr':'off'})
        with ZipFile(epub) as z:
            opf=ET.fromstring(z.read('OEBPS/content.opf'))
            assert opf.findtext('.//{*}creator') == 'Unknown'
            assert opf.findtext('.//{*}language') == 'en-US'
            nav=ET.fromstring(z.read('OEBPS/nav.xhtml'))
            assert len(nav.findall('.//{*}nav/{*}ol/{*}li'))==2, ET.tostring(nav).decode()
            assert len(nav.findall('.//{*}nav/{*}ol/{*}li/{*}ol/{*}li'))==2
            ncx=ET.fromstring(z.read('OEBPS/toc.ncx'))
            assert len(ncx.findall('.//{*}navMap/{*}navPoint/{*}navPoint'))==2
            chapter=''.join(z.read(n).decode() for n in z.namelist() if n.startswith('OEBPS/s') and n.endswith('.xhtml'))
            assert 'Chapter 1 /' not in chapter
        out=root/'book.azw3';out.write_bytes(b'existing')
        try: clean_epub_watermarks(epub,out)
        except FileExistsError: pass
        else: raise AssertionError('Unexpected overwrite')
        assert out.read_bytes()==b'existing'
        clean_epub_watermarks(epub,out,force=True)
        assert out.stat().st_size>1000
        assert hashlib.sha256(src.read_bytes()).digest()==before
        assert not list(root.glob('.azw3-*'))
    print('Review regression checks passed: author, automatic language, nested EPUB/NCX, heading punctuation, dehyphenation, replacement, compression configuration and CSS typography.')

if __name__=='__main__': main()

