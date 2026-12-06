from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from io import BytesIO
from zipfile import ZipFile
import pymupdf as fitz
from PIL import Image
from sota_folio.pdf.converter import convert
from sota_folio.pdf.text import join_text
from sota_folio.pdf.scanner import confident_blank_scan, ocr_candidate, clean_ocr_image

def main():
 assert join_text('worth¬','while',True)=='worthwhile'
 assert join_text('Offi\u00ad','cial',True)=='Official'
 with TemporaryDirectory() as tmp:
  root=Path(tmp);source=root/'old scan.pdf'
  paper=Image.new('RGB',(600,800),(250,243,224));buffer=BytesIO();paper.save(buffer,'PNG');background=buffer.getvalue()
  with fitz.open() as template:
   p=template.new_page(width=600,height=800);p.insert_text((70,130),'Title on original scan',fontsize=22)
   ink=p.get_pixmap(alpha=True).tobytes('png')
  with fitz.open() as d:
   p=d.new_page(width=600,height=800);p.insert_image(p.rect,stream=background);p.insert_image(p.rect,stream=ink)
   p=d.new_page(width=600,height=800)
   for i in range(6):p.insert_text((70,120+i*25),'A usable searchable body text line with several normal English words.',fontsize=12)
   p=d.new_page(width=600,height=800);p.insert_image(p.rect,stream=background)
   for i in range(10):p.insert_text((80,100+i*20),'* x * ! ^ n # r q',fontsize=10,render_mode=3)
   d.save(source)
  with fitz.open(source) as d:
   assert ocr_candidate(d[2]),'Garbage text layer was accepted'
   assert confident_blank_scan(d[2])
   assert not confident_blank_scan(d[0]),'Real title image considered blank'
  with patch('sota_folio.pdf.converter.local_ocr',return_value={}) as ocr:
   report=convert(source,root/'out.epub',{'ocr_language':'en-US','ocr_start_page':2,'chapters':[dict(page=2,title='Main text',level=1)]})
   assert all(p>=2 for p in ocr.call_args.args[1])
  assert report['ocr_start_page']==2 and report['blank_scan_pages_skipped']==[3]
  assert 1 in report['retained_image_only_pages']
  assert report['images']==1,'Layered scan should be one rendered image'
  assert report['characters']>200
  with ZipFile(root/'out.epub') as z:
   assert any('A usable searchable body text line' in z.read(n).decode() for n in z.namelist() if n.endswith('.xhtml'))
   assert any(b'alt="Original book illustration"' in z.read(n) for n in z.namelist() if n.endswith('.xhtml'))
  for language,label in [('zh-CN','原书插图'),('zh-TW','原書插圖')]:
   target=root/(language+'.epub')
   convert(source,target,{'ocr_language':language,'ocr':'off','ocr_start_page':2,'chapters':[dict(page=2,title='Main text',level=1)]})
   with ZipFile(target) as z:
    assert any(('alt="'+label+'"').encode() in z.read(n) for n in z.namelist() if n.endswith('.xhtml'))
  gray=Image.new('L',(100,100),240);gray.putpixel((50,50),100);cleaned=clean_ocr_image(gray)
  assert cleaned.size==gray.size and gray.getpixel((50,50))==100 and cleaned.getpixel((50,50))<200
  varied=root/'variable OCR fonts.pdf'
  with fitz.open() as d:
   page=d.new_page(width=600,height=800)
   page.insert_image(page.rect,stream=background)
   for n,(text,size) in enumerate([('The scanned paragraph begins with',14),('a continuous line of ordinary words',11),('and ends in the same paragraph.',16)]):
    page.insert_text((70,130+n*32),text,fontsize=size,render_mode=3)
   d.save(varied)
  import xml.etree.ElementTree as ET
  convert(varied,root/'varied.epub',{'ocr_language':'en-US','ocr':'off','images':'omit','skip_blank_pages':False,'chapters':[dict(page=1,title='Main text',level=1)]})
  with ZipFile(root/'varied.epub') as z:
   paragraphs=[''.join(n.itertext()) for name in z.namelist() if name.endswith('.xhtml') for n in ET.fromstring(z.read(name)).findall('.//{*}p')]
   assert 'The scanned paragraph begins with a continuous line of ordinary words and ends in the same paragraph.' in paragraphs,paragraphs
  table=root/'table.pdf'
  with fitz.open() as d:
   page=d.new_page(width=600,height=800)
   page.insert_image(page.rect,stream=background)
   page.insert_text((60,90),'Table A',fontsize=14,render_mode=3)
   for i in range(20):page.insert_text((60,120+i*25),f'{1900+i} 53.2 2766 .60 1660',fontsize=12,render_mode=3)
   d.save(table)
  # The source table's old OCR is data-like; retain its composed scan rather than prose.
  result=convert(table,root/'table.epub',{'ocr_language':'en-US','ocr':'off','skip_blank_pages':False,'chapters':[dict(page=1,title='Table A',level=1)]})
  assert result['layout_image_pages']==[1] and result['images']==1
  assert result['characters']==0
  assert not list(root.glob('.azw3-*'))
 print('Aged scans passed: OCR start boundary, garbage-layer rejection, confident blank skip, visible title preservation, composed MRC layers, soft-hyphen joining and recognition-only background cleanup.')
if __name__=='__main__':main()
