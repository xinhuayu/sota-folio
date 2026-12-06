"""Scripted review recovery and scanned-page provenance; never contacts an API."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile
import copy
import json
import xml.etree.ElementTree as ET
import pymupdf
import sota_folio.review.integrity as ai
from sota_folio.convert.documents import write_document_epub
from sota_folio.pdf.converter import convert
from Build.test_ai_integrity import fixture, FakeReviewer


def test_review_respects_conversion_range(root):
    pdf, epub = root / 'range.pdf', root / 'range.epub'
    with pymupdf.open() as document:
        for topic in ('rainfall', 'commerce', 'migration'):
            page = document.new_page()
            for line in range(12):
                page.insert_text((70, 100 + 26 * line),
                                 f'{topic} affects {topic} and {topic} in these {topic} reports.')
        document.save(pdf)
    convert(pdf, epub, dict(start_page=2, end_page=2, ocr='off', ocr_language='en-US'))
    report, mapper = ai.create_review(epub, pdf, root / 'range-reports', max_requests=5)
    assert report['source_map']['included_pages'] == [2]
    assert len(ai.words(mapper.texts[0])) >= 80 and len(ai.words(mapper.texts[2])) >= 80
    assert not report['findings'], report['findings']
    assert mapper.locate(mapper.texts[0])[0] == [2]
    assert mapper.locate('', fraction=1)[0] == [2]

    # A queued false flag in a saved review must disappear before resuming.
    report['findings'].append(dict(kind='missing_text', mapping='local source-coverage flag; not proof of omission',
                                   pages=[1], verdict='unchecked', applicable=False))
    saved = Path(report['folder']) / 'Review.json'
    saved.write_text(json.dumps(report), encoding='utf-8')
    reopened = ai.load_review(saved)

    class EmptyReviewer:
        def screen(self, chunk):
            return {'findings': []}

        def verify(self, proposal, evidence):
            raise AssertionError('No out-of-range page should be sent for verification')

    assert not reopened['findings']
    ai.run_review(reopened, mapper, EmptyReviewer())
    assert reopened['state'] == 'ready for human review'


def main():
    with TemporaryDirectory() as tmp:
        root=Path(tmp)
        test_review_respects_conversion_range(root)
        epub,pdf=fixture(root)
        class BadQuote(FakeReviewer):
            def screen(self, chunk):
                result=super().screen(chunk)
                bad=dict(result['findings'][0]);bad['before']='substantia 11y'
                return {'findings':[bad, *result['findings']]}
        report,mapper=ai.create_review(epub,pdf,root/'reports',max_requests=20)
        ai.run_review(report,mapper,BadQuote())
        assert report['coverage']['screened']==1 and len(report['findings'])==2
        assert any('skipped' in error for error in report['errors'])
        repair=next(f for f in report['findings'] if f['kind']=='ocr')
        assert any(name.startswith('crop-') for name in repair['evidence']), 'Corrected wording/context did not create a crop'
        partial,mapper=ai.create_review(epub,pdf,root/'reports',max_requests=1)
        ai.run_review(partial,mapper,FakeReviewer())
        reopened=ai.load_review(Path(partial['folder'])/'Review.json')
        reopened['max_requests']=10
        fake=FakeReviewer();ai.run_review(reopened,mapper,fake)
        assert 'screen' not in fake.calls and fake.calls.count('verify')==2
        assert len(reopened['findings'])==2 and reopened['state']=='ready for human review'
        class RateLimited(FakeReviewer):
            def screen(self,chunk):
                if not self.calls:
                    self.calls.append('limited');raise ai.RateLimitError(1)
                return super().screen(chunk)
        limited,mapper=ai.create_review(epub,pdf,root/'reports',max_requests=10)
        with patch('sota_folio.review.integrity.time.sleep'),patch('sota_folio.review.integrity.time.monotonic',side_effect=range(100)):
            ai.run_review(limited,mapper,RateLimited())
        assert limited['requests_used']==4 and limited['coverage']['screened']==1
        # Failed chunk is retried later; completed chunks and checked findings are kept.
        class Broken(FakeReviewer):
            def screen(self,chunk):raise ai.ReviewError('Malformed structured output')
        failed,mapper=ai.create_review(epub,pdf,root/'reports',max_requests=10)
        ai.run_review(failed,mapper,Broken());assert failed['coverage']['screened']==0
        ai.run_review(failed,mapper,FakeReviewer());assert failed['coverage']['screened']==1
        # A normal long book gets an explicit estimate and reserved source budget.
        text=root/'long.html'
        text.write_text('<html><body>'+''.join(f'<p>Section {i}: '+('An independent paragraph for reviewing economic conditions. '*80)+'</p>' for i in range(20))+'</body></html>')
        long=root/'long.epub';write_document_epub(text,long)
        estimate=ai.plan_review(long,pdf);assert estimate['suggested_requests']>estimate['text_chunks']
        long_report,mapper=ai.create_review(long,pdf,root/'reports',max_requests=4)
        class Flag:
            def screen(self,chunk):
                return {'findings':[dict(block_id=chunk[0]['block_id'],kind='meaning',before='',after='',reason='Inspect reading order.',confidence='low')]}
            def verify(self,proposal,evidence):return dict(verdict='uncertain',after='',reason='Manual review.',pages=[1])
        ai.run_review(long_report,mapper,Flag())
        assert long_report['coverage']['screened']<long_report['coverage']['total']
        assert any(f['verdict']=='uncertain' for f in long_report['findings'])

        # Real converter output: image-only PDF with scripted local OCR rows.
        scan=root/'scan.pdf';recognised={}
        with pymupdf.open() as source,pymupdf.open() as images:
            for i,topic in enumerate(['agriculture','education','migration','health'],1):
                page=source.new_page(width=600,height=800)
                for row in range(12):
                    page.insert_text((65,100+row*30),f'{topic} evidence {topic} row {row} {topic} explains {topic} economic {topic} gains.',fontsize=10)
                raster=page.get_pixmap()
                target=images.new_page(width=600,height=800);target.insert_image(target.rect,stream=raster.tobytes('png'))
                rows=[]
                for block in page.get_text('dict')['blocks']:
                    if block['type']!=0:continue
                    for line in block['lines']:
                        x,y,right,bottom=line['bbox'];rows.append(dict(text=''.join(s['text'] for s in line['spans']),x=x,y=y,right=right,bottom=bottom,size=10))
                recognised[i]=rows
            images.save(scan)
        converted=root/'scan.epub'
        with patch('sota_folio.pdf.converter.local_ocr',return_value=recognised):
            convert(scan,converted,dict(ocr_language='en-US',images='omit',skip_blank_pages=False,
                chapters=[dict(page=i,title=topic,level=1) for i,topic in enumerate(['Agriculture','Education','Migration','Health'],1)]))
        files,_,blocks=ai.load_book(converted)
        provenance=ai.source_map_for(files,scan)
        assert provenance and any(b['source_pages']==[3] and 'migration' in b['text'] for b in blocks)
        with ZipFile(converted) as z:payload={name:z.read(name) for name in z.namelist()}
        # Remove page 2 text while retaining the source OCR evidence in the book.
        for name in list(payload):
            if name.endswith('.xhtml') and '/s' in name:
                tree=ET.fromstring(payload[name])
                for parent in tree.iter():
                    for node in list(parent):
                        if node.tag.endswith('}p') and 'education' in ''.join(node.itertext()):parent.remove(node)
                payload[name]=ET.tostring(tree,encoding='utf-8')
        dropped=root/'dropped.epub'
        with ZipFile(dropped,'w') as z:
            for name,data in payload.items():z.writestr(name,data)
        check,mapper=ai.create_review(dropped,scan,root/'reports',max_requests=20)
        assert any(f['kind']=='missing_text' and f['pages']==[2] for f in check['findings'])
        assert mapper.index, 'Recorded OCR did not enable image-only page matching'
        block=next(b for b in check['blocks'] if b['source_pages']==[3] and b['tag']=='p')
        class ScanFlag:
            def screen(self,chunk):
                return {'findings':[dict(block_id=block['id'],kind='meaning',before='',after='',reason='Inspect scan.',confidence='low')]} if any(v['block_id']==block['id'] for v in chunk) else {'findings':[]}
            def verify(self,proposal,evidence):return dict(verdict='uncertain',after='',reason='Inspect.',pages=[evidence[0]['page']])
        ai.run_review(check,mapper,ScanFlag())
        assert any(f['block_id']==block['id'] and f['pages']==[3] and 'provenance' in f['mapping'] for f in check['findings'])
        assert ai.plan_review(dropped,scan)['exact_page_map']
        from sota_folio.convert.epub.cleanup import clean_tree
        merged=ET.fromstring('<html><body><p data-source-pages="1">A sufficiently long paragraph that continues without stopping</p><p data-source-pages="2">on the following source page.</p></body></html>')
        clean_tree(merged)
        assert merged.find('.//p').get('data-source-pages')=='1 2'
        # A short beginning on one page must not be outweighed by its long
        # continuation on the next. Short corrected words still need crops.
        boundary=root/'boundary.pdf'
        opening='Any element of quality that a human being acquires from'
        continuation='birth on entails a measure of cost. Whenever it is worthwhile to incur this cost, there is an incentive to invest in the quality component. '
        with pymupdf.open() as document:
            page=document.new_page();page.insert_text((60,100),opening)
            page=document.new_page();page.insert_textbox((60,60,500,700),continuation*6,fontsize=10)
            document.save(boundary)
        mapping=ai.PDFMapper(boundary)
        paragraph=opening+' '+continuation*6
        assert mapping.locate(paragraph)[0]==[2]
        pages,kind=mapping.locate_passage(paragraph.replace('element','elzzment'), 'elzzment','element')
        assert 1 in pages and 'proposed edit' in kind
        evidence=ai.render_evidence(boundary,[1],root/'boundary-evidence','elzzment',alternatives=('element',))
        assert any(e['view']=='matched passage crop' for e in evidence)
    print('AI recovery passed: bad-quote isolation, rate-limit retry, resume without duplicate calls, reserved source budget, corrected-word crops, scanned-page provenance and missing-page detection.')


if __name__=='__main__':main()
