from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile
import xml.etree.ElementTree as ET
import re
from io import BytesIO
from pathlib import PurePosixPath
from PIL import Image, ImageChops
import pymupdf as fitz
from sota_folio.pdf.converter import convert, page_artwork, page_lines
from sota_folio.pdf.text import pdf_lines


def chapter_figures(book):
    with ZipFile(book) as archive:
        for name in archive.namelist():
            if re.search(r'/s\d+\.xhtml$', name):
                chapter = ET.fromstring(archive.read(name))
                for figure in chapter.findall('.//{*}figure'):
                    src = figure.find('{*}img').get('src')
                    data = archive.read(str(PurePosixPath(name).parent / src))
                    with Image.open(BytesIO(data)) as image:
                        yield figure.findtext('{*}figcaption'), image.convert('RGB')


def test_single_column_chart(root):
    source = root / 'chart.pdf'
    with fitz.open() as document:
        document.new_page().insert_text((70, 100), 'Introduction to the study.')
        page = document.new_page()
        page.insert_text((70, 100), 'The measurements are shown in the figure below.')
        page.draw_line((70, 310), (310, 310))
        page.draw_line((70, 310), (70, 180))
        page.draw_polyline([(70, 300), (150, 240), (240, 250), (310, 185)], color=(0, 0, 1), width=3)
        page.insert_text((70, 330), 'Figure 1. Example measurements.')
        page.insert_text((70, 398), 'These results support the conclusion.')
        document.save(source)
    output = root / 'chart.epub'
    convert(source, output, {'ocr': 'off', 'ocr_language': 'en-US', 'columns': 'single'})
    [(caption, image)] = list(chapter_figures(output))
    assert caption == 'Figure 1. Example measurements.'
    assert any(b > 160 and r < 80 and g < 80 for r, g, b in image.get_flattened_data())


def test_rotated_image_occurrence(root):
    source = root / 'rotated.pdf'
    original = Image.new('RGB', (180, 60), 'red')
    original.paste('blue', (90, 0, 180, 60))
    with BytesIO() as buffer:
        original.save(buffer, 'PNG')
        data = buffer.getvalue()
    with fitz.open() as document:
        document.new_page().insert_text((70, 100), 'Introduction.')
        page = document.new_page()
        page.insert_text((70, 100), 'Two placements of the same picture.')
        xref = page.insert_image(fitz.Rect(70, 180, 250, 240), stream=data)
        page.insert_text((70, 259), 'Figure 1. Horizontal placement.')
        page.insert_image(fitz.Rect(70, 300, 130, 480), xref=xref, rotate=90)
        page.insert_text((70, 499), 'Figure 2. Vertical placement.')
        document.save(source)
    output = root / 'rotated.epub'
    convert(source, output, {'ocr': 'off', 'ocr_language': 'en-US'})
    (_, horizontal), (_, vertical) = list(chapter_figures(output))
    assert horizontal.size == original.size
    assert vertical.height == 3 * vertical.width
    assert horizontal.getpixel((20, 30)) == (255, 0, 0)
    assert vertical.getpixel((vertical.width // 2, vertical.height // 4)) == (0, 0, 255)
    assert vertical.getpixel((vertical.width // 2, vertical.height * 3 // 4)) == (255, 0, 0)


def test_chart_label_margins(root):
    source, output = root / 'label-margins.pdf', root / 'label-margins.epub'
    with fitz.open() as document:
        document.new_page().insert_text((66, 100), 'Introduction to the survey.')
        for number, caption_y in [(1, 152), (2, 347)]:
            page = document.new_page()
            page.insert_text((90, caption_y), f'Figure {number}. Survey results.')
            page.draw_rect(fitz.Rect(95, 188, 335, 300), fill=(0.94, 0.94, 0.94), color=None)
            page.draw_rect(fitz.Rect(122, 224, 146, 300), fill=(0, 0, 1), color=None)
            page.draw_rect(fitz.Rect(220, 248, 244, 300), fill=(0, 0.6, 0), color=None)
            page.draw_rect(fitz.Rect(108, 172, 115, 179), fill=(0.7, 0, 0), color=None)
            page.insert_text((120, 178), 'Legend: response group', fontsize=8)
            page.insert_text((82, 265), 'Y axis', fontsize=8, rotate=90)
            page.insert_text((109, 312), 'Long category', fontsize=8)
            page.insert_text((111, 321), 'with a second', fontsize=8)
            page.insert_text((113, 330), 'and third line', fontsize=8)
            page.insert_text((218, 312), 'Other label', fontsize=8)
            page.insert_text((95, 349 if number == 1 else 390), 'Separate prose stays searchable.', fontsize=11)
        document.save(source)
    convert(source, output, {'ocr': 'off', 'ocr_language': 'en-US'})
    figures = list(chapter_figures(output))
    assert len(figures) == 2
    with fitz.open(source) as document:
        for page, (caption, image) in zip(list(document)[1:], figures):
            assert caption == f'Figure {page.number}. Survey results.'
            [(crop, cells)] = page_artwork(page, {}, page_lines(page, {}))
            assert cells is None and fitz.Rect(108, 172, 115, 179) in crop
            for line in pdf_lines(page):
                bounds = fitz.Rect(line["x"], line["y"], line["right"], line["bottom"])
                if line['text'].startswith(('Figure', 'Separate prose')):
                    assert not crop.intersects(bounds), (line['text'], crop, bounds)
                else:
                    assert bounds in crop, (line['text'], crop, bounds)
            raster = page.get_pixmap(matrix=fitz.Matrix(2.5, 2.5), clip=crop)
            expected = Image.frombytes('RGB', (raster.width, raster.height), raster.samples)
            assert image.size == expected.size and ImageChops.difference(image, expected).getbbox() is None
    with ZipFile(output) as archive:
        text = '\n'.join(archive.read(n).decode() for n in archive.namelist() if re.search(r'/s\d+\.xhtml$', n))
    assert text.count('Separate prose stays searchable.') == 2
    assert 'and third line' not in text


def test_cmyk_jpeg2000_image(root):
    source, output = root / 'cmyk.pdf', root / 'cmyk.epub'
    with BytesIO() as buffer:
        Image.new('CMYK', (100, 80), (0, 180, 180, 0)).save(buffer, format='JPEG2000', no_jp2=True)
        with fitz.open() as document:
            document.new_page().insert_text((70, 100), 'Introduction to the print edition.')
            page = document.new_page()
            page.insert_text((70, 100), 'This section includes a CMYK illustration.')
            xref = page.insert_image(fitz.Rect(100, 140, 300, 300), stream=buffer.getvalue())
            document.xref_set_key(xref, 'ColorSpace', '/DeviceCMYK')
            document.save(source)
    convert(source, output, {'ocr': 'off', 'ocr_language': 'en-US'})
    [(_, raster)] = list(chapter_figures(output))
    with fitz.open(source) as document:
        [image] = document[1].get_image_info(xrefs=True)
        pix = fitz.Pixmap(document, image['xref'])
        assert pix.colorspace.n == 4
        rgb = fitz.Pixmap(fitz.csRGB, pix)
    assert raster.size == (rgb.width, rgb.height) and raster.tobytes() == rgb.samples


def main():
 with TemporaryDirectory() as tmp:
  test_single_column_chart(Path(tmp))
  test_rotated_image_occurrence(Path(tmp))
  test_chart_label_margins(Path(tmp))
  test_cmyk_jpeg2000_image(Path(tmp))
 with TemporaryDirectory() as tmp:
  root=Path(tmp);source=root/'text.pdf'
  with fitz.open() as d:
   for i in range(4):
    p=d.new_page();p.insert_text((70,80),'REPEATED BOOK HEADER',fontsize=12)
    lines=['First paragraph starts here and continues','through generously spaced text lines with','the final words in the same paragraph.']
    for n,t in enumerate(lines):p.insert_text((70,100+n*32),t,fontsize=12)
    p.insert_text((70,230),'Second paragraph is separate.',fontsize=12)
    p.insert_text((82,260),'Third paragraph with a modest indent.',fontsize=12)
    p.insert_text((70,790),'REPEATED FOOTER',fontsize=9)
    p.insert_text((280,815),str(i+1),fontsize=9)
   d.save(source)
  configs={'ocr_language':'en-US','ocr':'off','chapters':[dict(page=1,title='Reading text',level=1)]}
  for scan in (False,True):
   src=source;recognised={}
   if scan:
    src=root/'scanned.pdf'
    with fitz.open(source) as original,fitz.open() as d:
     for i,p in enumerate(original):
      image=p.get_pixmap(matrix=fitz.Matrix(1.5,1.5));q=d.new_page(width=p.rect.width,height=p.rect.height);q.insert_image(q.rect,stream=image.tobytes('png'))
      rows=[]
      for b in p.get_text('dict')['blocks']:
       if b['type']!=0:continue
       for l in b['lines']:
        x,y,right,bottom=l['bbox'];rows.append(dict(x=x,y=y,right=right,bottom=bottom,text=''.join(s['text'] for s in l['spans']),size=max(s['size'] for s in l['spans'])))
      recognised[i+1]=rows
     d.save(src)
   output=root/('scan.epub' if scan else 'text.epub')
   with patch('sota_folio.pdf.converter.local_ocr',return_value=recognised):convert(src,output,dict(configs,images='omit',ocr='auto' if scan else 'off'))
   with ZipFile(output) as z:
    trees=[ET.fromstring(z.read(n)) for n in z.namelist() if n.endswith('.xhtml') and '/s' in n]
    paras=[''.join(p.itertext()) for t in trees for p in t.findall('.//{*}p')]
    assert sum('First paragraph starts here and continues through generously spaced text lines with the final words in the same paragraph.'==p for p in paras)==4,paras
    assert sum(p=='Second paragraph is separate.' for p in paras)==4,paras
    assert sum(p=='Third paragraph with a modest indent.' for p in paras)==4,paras
    assert 'REPEATED BOOK HEADER' not in ''.join(paras) and 'REPEATED FOOTER' not in ''.join(paras)
 with TemporaryDirectory() as temp:
  root=Path(temp);source=root/'references.pdf'
  with fitz.open() as d:
   page=d.new_page(width=600,height=800)
   rows=[(70,100,20,'Author A. First reference.'),(86,125,10,'A continuation ending the first reference.'),(70,145,32,'Author B. Next reference.'),(86,177,10,'A continuation ending the second reference.'),(70,205,20,'Author C. Final reference.')]
   for x,y,size,text in rows:page.insert_text((x,y),text,fontsize=size)
   d.save(source)
  output=root/'references.epub'
  convert(source,output,{'ocr_language':'en-US','ocr':'off','images':'omit','chapters':[dict(page=1,title='References',level=1)]})
  with ZipFile(output) as z:
   paragraphs=[''.join(p.itertext()) for n in z.namelist() if re.search(r'/s\d+\.xhtml$',n) for p in ET.fromstring(z.read(n)).findall('.//{*}p')]
  assert 'Author A. First reference. A continuation ending the first reference.' in paragraphs,paragraphs
  assert 'Author B. Next reference. A continuation ending the second reference.' in paragraphs,paragraphs
 print('PDF layout passed for text layers and scanned OCR rows: wide-leading lines joined, blank-gap paragraphs separate, repeated headers/footers/folios removed.')
if __name__=='__main__':main()
