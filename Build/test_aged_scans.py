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

def test_pen_marks():
 from sota_folio.pdf.scan_proof import clean_prose
 def row(t,i,x=30,right=540):
  return dict(text=t,x=x,right=right,y=i*14,bottom=i*14+10,size=10)
 lines=[row(t,i) for i,t in enumerate([
  "The return was 3o per cent of the total.",
  "The cost Cif any) should be included in this estimate.",
  "Vitamin C is important for a healthy diet.",
  "The earlier report ended here. )",
  "C After the storm the weather was mild.",
  "This is the last sentence in this paragraph."])]
 log=[]
 assert clean_prose(lines,600,1,log)[4]==lines[4]
 marks=[row(r"\>",4,560,570)]
 result=clean_prose(lines[:4]+marks+lines[4:],600,1,log)
 assert len(result)==6 and "30 per cent" in result[0]['text']
 assert "(if any)" in result[1]['text'] and result[2]==lines[2]
 assert result[4]['text'].startswith("After")
 assert clean_prose(marks,600,1,log)==marks
 tail=[row(t,7+i//6) for i,t in enumerate(["|","aa","~","oo","t","x"]*3)]
 assert len(clean_prose(lines+tail,600,1,log))==6
 assert len(clean_prose(lines+tail+[row("See also the appendix.",11)],600,1,log))==25

def test_scan_folios():
 from types import SimpleNamespace
 from sota_folio.pdf.scan_proof import repair_scan_folios
 pages={}
 for n in range(82,103):
  rows=[dict(x=40,y=y,bottom=y+10,right=540,text="Normal paragraph line",size=10)
        for y in range(100,701,100)]
  rows.append(dict(x=50,y=730,bottom=740,right=65,text=str(n),size=10))
  pages[n]=rows
 pages[90][-1]["text"]="go"
 pages[92][-1]["text"]="go"  # Wrong predicted digits, keep it.
 pages[91][-1].update(text="gl",x=200)
 log=[]
 repair_scan_folios(pages,[SimpleNamespace(rect=fitz.Rect(0,0,600,800))]*102,log)
 assert [item["page"] for item in log]==[90]
 assert pages[92][-1]["text"]=="go" and pages[91][-1]["text"]=="gl"

def test_fragment_review():
 from sota_folio.pdf.scan_proof import reviewed_fragments
 small=fitz.Rect(10,15,28,43)
 large=fitz.Rect(30,100,170,300)
 crops={1:[small,large],2:[small,small]}
 profile={"omit_fragments":[dict(page=p,box=list(rect)) for p,rect in
          [(1,small),(1,large),(2,small),(3,small)]]}
 assert reviewed_fragments(crops,profile)==([1],[1,2,3])
 assert crops=={1:[large],2:[small,small]}

def test_sentence_gap():
 from sota_folio.pdf.converter import page_lines
 with fitz.open() as doc:
  page=doc.new_page(width=400,height=600)
  parts=[dict(x=40,right=150,y=150,bottom=162,size=12,text="One sentence ends."),
         dict(x=156,right=259,y=150,bottom=162,size=12,text="The next begins.")]
  cfg=dict(ocr_language="en-US",_plain_pages={1},_scan_rows={1:parts})
  assert page_lines(page,cfg)[0]["text"]=="One sentence ends. The next begins."

def main():
 test_sentence_gap()
 test_fragment_review()
 test_scan_folios()
 test_pen_marks()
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
  from sota_folio.pdf.scan_proof import faint_fragments,hidden_scan
  with fitz.open() as d:
   p=d.new_page(width=600,height=800)
   p.insert_image(p.rect,stream=background)
   fragments=[dict(text="a ~") for _ in range(24)]
   p.insert_text((60,90),"faint fragments",render_mode=3)
   assert hidden_scan(p) and faint_fragments(p,fragments)
   p.insert_text((60,150),"Printed material")
   assert not hidden_scan(p) and not faint_fragments(p,fragments)
  import hashlib
  annotated=root/'marked.pdf'
  with fitz.open() as doc:
   page=doc.new_page(width=600,height=800)
   page.insert_image(page.rect,stream=background)
   for i in range(8):
    page.insert_text((50,100+i*18),f"The price Cif known) was 2o per cent below the estimated cost for item {i}.",fontsize=14,render_mode=3)
   doc.save(annotated)
  original="The price (if known) was 20 per cent below the estimated cost for item 3."
  profile=dict(pdf_sha256=hashlib.sha256(annotated.read_bytes()).hexdigest(),
               lines=[dict(page=1,before=original,after=original.replace("estimated","expected"))])
  result=convert(annotated,root/'marked.epub',dict(ocr_language='en-US',skip_blank_pages=False,
                 ocr='off',reviewed_ocr=profile,chapters=[dict(page=1,title='Overview',level=1)]))
  assert result['ocr_details']['reviewed_ocr']==dict(applied=1,skipped_pages=[])
  with ZipFile(root/'marked.epub') as z:
   text=" ".join("".join(ET.fromstring(z.read(n)).itertext()) for n in z.namelist() if n.endswith(".xhtml"))
   assert "expected cost for item 3" in text and "Cif known" not in text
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
  result=convert(table,root/'whole.epub',{'ocr_language':'en-US','skip_blank_pages':False,
      'figure_regions':[dict(page=1,box=[0,0,600,800])],'chapters':[dict(page=1,title='Plate',level=1)]})
  assert result['images']==1 and result['characters']==0
  assert not list(root.glob('.azw3-*'))
 print('Aged scans passed: OCR start boundary, garbage-layer rejection, confident blank skip, visible title preservation, composed MRC layers, soft-hyphen joining and recognition-only background cleanup.')
if __name__=='__main__':main()
