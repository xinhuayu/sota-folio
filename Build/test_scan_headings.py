"""Printed-contents matching and fragmented binding-shadow regression checks."""
from pathlib import Path
from tempfile import TemporaryDirectory
import pymupdf as fitz
from sota_folio.pdf.converter import printed_contents_headings, scan_margin_artifact,find_headings,convert
from zipfile import ZipFile
import xml.etree.ElementTree as ET

def main():
    rect=fitz.Rect(0,0,600,840);short=fitz.Rect(30,305,42,365);long=fitz.Rect(27,383,41,837)
    assert scan_margin_artifact(rect,short,[],[short,long])=='binding_shadow'
    assert scan_margin_artifact(rect,short,[]) is None, 'Isolated narrow artwork must survive'
    assert scan_margin_artifact(rect,fitz.Rect(280,305,292,365),[],[long]) is None
    text=[dict(x=29,y=310,right=43,bottom=350)]
    assert scan_margin_artifact(rect,short,text,[long]) is None,'Unresolved text must survive'
    with TemporaryDirectory() as tmp:
        root=Path(tmp);source=root/'printed.pdf'
        entries=[('1 绪论',1,1),('1.1 起点',2,2),('第一部分 世界',3,1),('2 交往',4,2),('2.1 理论',5,3),('2.2 实践',6,3),('3 空间',7,2),('3.1 社会空间',8,3)]
        with fitz.open() as d:
            page=d.new_page();y=90
            for title,printed,level in entries:
                if title.startswith('第一部分'):
                    page.insert_text((72,y),'第一部分',fontname='china-s',fontsize=14);y+=24;title='世界'
                page.insert_text((72,y),f'{title} / {printed:03}',fontname='china-s',fontsize=14);y+=24
            for title,printed,level in entries:
                if printed==6:d.new_page()  # A missing/extra scanned leaf shifts later targets.
                p=d.new_page()
                p.insert_text((72,140),title,fontname='china-s',fontsize=26)
                for y in (260,285,310):p.insert_text((72,y),'This paragraph is body text and remains searchable.',fontsize=12)
            d.save(source)
        with fitz.open(source) as d:
            h=printed_contents_headings(d,{'ocr_language':'zh-Hans-CN'},set(range(1,len(d)+1)))
            assert len(h)==len(entries),(h,entries)
            assert [x['level'] for x in h]==[x[2] for x in entries]
            assert [x['page'] for x in h]==[2,3,4,5,6,8,9,10]
            subset=printed_contents_headings(d,{},set(range(5,9)))
            assert len(subset)==3 and all(5<=x['page']<=8 for x in subset)
            assert printed_contents_headings(d,{},set(range(1,len(d)+1)))
        out=root/'nested.epub';report=convert(source,out,{'ocr_language':'zh-Hans-CN','ocr':'off'})
        assert report['heading_source']=='matched_printed_contents'
        with ZipFile(out) as z:
            ncx=ET.fromstring(z.read('OEBPS/toc.ncx'))
            assert len(ncx.findall('.//{*}navPoint'))>=8
            assert ncx.findall('.//{*}navPoint/{*}navPoint/{*}navPoint')
        with fitz.open() as d:
            p=d.new_page()
            for y in (100,125,150):p.insert_text((72,y),'第8章和第9章探讨了社会实践方式',fontname='china-s',fontsize=16)
            h,_,_=find_headings(d,{'ocr_language':'zh-Hans-CN'}, {1},[])
            assert not any('探讨' in x['title'] for x in h),h
        assert not list(root.glob('.azw3-*'))
    print('Scan and heading checks passed: corroborated printed contents, nesting, shifted page offsets, selected ranges, body-reference rejection; fragmented shadows removed, isolated artwork and unresolved text retained.')

if __name__=='__main__':main()
