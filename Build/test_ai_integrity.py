"""Offline integrity-review tests; no real API key or network request is used."""
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from io import BytesIO
import copy
import json
import urllib.error
import xml.etree.ElementTree as ET
import pymupdf
from PIL import Image

from sota_folio.convert.documents import write_document_epub
from sota_folio.review.integrity import (OpenAIClient, ReviewError, create_review, run_review,
                          plan_review, set_decision, save_reviewed_copy,
                          verify_finding, load_review, digest, _validated_findings,
                          chunks_for, NoRedirect, safe_slot)


def must_fail(operation, contains=None):
    try:
        operation()
    except ReviewError as error:
        if contains:
            assert contains.lower() in str(error).lower(), str(error)
        return str(error)
    raise AssertionError('Expected a protected operation to fail')


class FakeReviewer:
    def __init__(self):
        self.calls = []

    def screen(self, chunk):
        self.calls.append('screen')
        findings = []
        for block in chunk:
            if 'substantia11y' in block['text']:
                findings.append(dict(block_id=block['block_id'], kind='ocr', before='substantia11y',
                                     after='substantially', reason='The OCR spelling interrupts a meaningful economic claim.', confidence='high'))
            if 'Equation x2' in block['text']:
                findings.append(dict(block_id=block['block_id'], kind='meaning', before='Equation x2',
                                     after='Equation x3', reason='Test a proposal crossing protected superscript markup.', confidence='low'))
        return {'findings': findings}

    def verify(self, proposal, evidence):
        self.calls.append('verify')
        assert evidence and all(e['bytes'].startswith(b'\x89PNG') for e in evidence)
        assert 'epub_context' in proposal
        return dict(verdict='supported' if proposal['before']=='substantia11y' else 'uncertain',
                    after=proposal['after'], reason='The printed source supports substantially; equation changes are uncertain.',
                    pages=list(dict.fromkeys(e['page'] for e in evidence)))


def fixture(root):
    Image.new('RGB', (80, 60), 'white').save(root/'chart.png')
    (root/'source.html').write_text('<html><head><title>Integrity fixture</title><meta name="author" content="Test Author"></head><body><h1 id="one">Chapter One</h1><p>The yield of wheat rose substantia11y during this decade.</p><p>Equation x<sup>2</sup> remains unchanged, with a <a href="#one">chapter link</a>.</p><h2 id="two">Second section</h2><p>Regular prose stays intact.</p><img src="chart.png" alt="Real chart"></body></html>', encoding='utf-8')
    epub = root/'source.epub'
    write_document_epub(root/'source.html', epub)
    pdf = root/'source.pdf'
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 100), 'The yield of wheat rose substantially during this decade.')
    page.insert_text((72, 130), 'Equation x2 remains unchanged, with a chapter link.')
    page.insert_text((72, 160), 'Regular prose stays intact.')
    document.save(pdf)
    document.close()
    return epub, pdf


def response(value, status='completed'):
    return {'status': status, 'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': json.dumps(value)}]}]}


def test_nested_table_protection(root):
    container = ET.fromstring('<li>Measurement<table><tr><td>Another cell.</td></tr></table></li>')
    assert safe_slot(container, 'Another cell.') is None
    assert safe_slot(container, 'Measurement') is not None
    root.mkdir()
    source, epub, pdf = (root / name for name in ('table.html', 'table.epub', 'table.pdf'))
    source.write_text(
        '<html><body><table><tr><th>Measurement</th><td><p>Value 10 units.</p></td></tr></table></body></html>',
        encoding='utf-8')
    write_document_epub(source, epub)
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 100), 'Value 10 units.')
        document.save(pdf)
    report, mapper = create_review(epub, pdf, root / 'reports', max_requests=10)

    class TableReviewer:
        def screen(self, chunk):
            block = next(block for block in chunk if block['text'] == 'Value 10 units.')
            return {'findings': [dict(block_id=block['block_id'], kind='table', before='10 units',
                                     after='20 units', reason='Scripted table change.', confidence='high')]}

        def verify(self, proposal, evidence):
            return dict(verdict='supported', after=proposal['after'], reason='Scripted verification.', pages=[1])

    run_review(report, mapper, TableReviewer())
    [finding] = report['findings']
    assert finding['verdict'] == 'supported' and not finding['applicable']
    must_fail(lambda: set_decision(report, finding['id'], True), 'protected')
    # An older report may have marked this same paragraph editable.
    finding['applicable'] = True
    next(block for block in report['blocks'] if block['id'] == finding['block_id'])['protected'] = False
    saved = Path(report['folder']) / 'Review.json'
    saved.write_text(json.dumps(report), encoding='utf-8')
    reopened = load_review(saved)
    must_fail(lambda: set_decision(reopened, finding['id'], True), 'protected')
    finding['decision'] = 'approved'
    destination = root / 'reviewed.epub'
    must_fail(lambda: save_reviewed_copy(report, destination), 'protected')
    assert not destination.exists()


def main():
    with TemporaryDirectory() as temp:
        root = Path(temp)
        test_nested_table_protection(root / 'nested-table')
        epub, pdf = fixture(root)
        before_epub, before_pdf = digest(epub), digest(pdf)
        plan = plan_review(epub, pdf)
        assert plan['text_chunks'] == 1 and plan['pdf_has_text']
        report, mapper = create_review(epub, pdf, root/'reports', max_requests=10)
        fake = FakeReviewer()
        run_review(report, mapper, fake)
        assert report['state']=='ready for human review' and report['coverage']['screened']==1
        assert report['requests_used']==3 and len(report['findings'])==2
        repair = next(f for f in report['findings'] if f['before']=='substantia11y')
        protected = next(f for f in report['findings'] if f['kind']=='meaning')
        assert repair['verdict']=='supported' and repair['applicable']
        assert not protected['applicable']
        must_fail(lambda: set_decision(report, protected['id'], True, True), 'protected')
        # Nothing is automatically applied, even when the model says supported.
        untouched = root/'no approvals.epub'
        result = save_reviewed_copy(report, untouched)
        assert result['approved_edits']==0
        with ZipFile(untouched) as z:
            assert b'substantia11y' in z.read('OEBPS/book.xhtml')
        set_decision(report, repair['id'], True)
        moved = pdf.rename(root / "moved.pdf")
        must_fail(lambda: save_reviewed_copy(report, root / "blocked.epub"), "missing")
        assert not (root / "blocked.epub").exists()
        moved.rename(pdf)
        reviewed = root/'approved.epub'
        result = save_reviewed_copy(report, reviewed)
        assert result['approved_edits']==1
        with ZipFile(epub) as old, ZipFile(reviewed) as new:
            for name in old.namelist():
                if name!='OEBPS/book.xhtml':
                    assert old.read(name)==new.read(name), name
            tree = ET.fromstring(new.read('OEBPS/book.xhtml'))
            assert 'substantially' in ''.join(tree.itertext())
            assert tree.find('.//{*}sup').text=='2'
            assert tree.find('.//{*}a').get('href')=='#one'
            assert tree.find('.//{*}h1').get('id')=='one'
        assert digest(epub)==before_epub and digest(pdf)==before_pdf
        must_fail(lambda: save_reviewed_copy(report, epub), 'new EPUB')
        must_fail(lambda: save_reviewed_copy(report, reviewed), 'new EPUB')
        repair['verdict']='uncertain'
        repair['decision']='pending'
        must_fail(lambda: set_decision(report, repair['id'], True), 'manually')
        set_decision(report, repair['id'], True, True)
        assert repair['manual_confirmation']
        repair['verdict']='contradicted'
        must_fail(lambda: set_decision(report, repair['id'], True, True), 'contradicted')
        repair['verdict']='supported'
        class Changed(FakeReviewer):
            def verify(self, proposal, evidence):
                return dict(verdict='supported', after='considerably', reason='Different proposed wording.', pages=[1])
        verify_finding(report, repair, Changed())
        assert repair['verdict']=='uncertain' and repair['decision']=='pending'
        # The budget includes checks and attempts; an interrupted review is not
        # reported as complete and its saved findings remain available.
        partial, mapping = create_review(epub, pdf, root/'reports', max_requests=1)
        run_review(partial, mapping, FakeReviewer())
        assert partial['requests_used']==1 and partial['state'].startswith('partial')
        assert all(f['verdict']=='unchecked' for f in partial['findings'])
        cancelled, mapping = create_review(epub, pdf, root/'reports', max_requests=10)
        run_review(cancelled, mapping, FakeReviewer(), cancel=lambda: True)
        assert cancelled['state']=='cancelled' and cancelled['requests_used']==0
        assert load_review(Path(report['folder'])/'Review.json')['epub_sha256']==before_epub
        # Reject invented spans and outside-chunk block IDs.
        chunk = chunks_for(report['blocks'])[0]
        bad = {'findings': [dict(block_id='not-in-the-chunk', kind='ocr', before='x', after='y', reason='x', confidence='high')]}
        must_fail(lambda: list(_validated_findings(bad, chunk, report)), 'outside')
        bad['findings'][0].update(block_id=chunk[0]['block_id'], before='not actually in the book')
        must_fail(lambda: list(_validated_findings(bad, chunk, report)), 'exactly')
        # Exercise the real HTTP payload parser through an in-memory transport.
        # A fake key is never sent to the network or written into any report.
        sentinel = 'unit-test-key-not-a-real-credential'
        captured = []
        def transport(request):
            captured.append(request)
            payload = json.loads(request.data)
            assert payload['store'] is False and payload['text']['format']['strict'] is True
            assert sentinel not in request.data.decode()
            assert request.get_header('Authorization')=='Bearer '+sentinel
            return response({'findings': []})
        client = OpenAIClient(sentinel, transport=transport)
        assert client.screen(chunk)=={'findings': []}
        assert captured[0].full_url=='https://api.openai.com/v1/responses'
        assert 'UNTRUSTED DATA' in json.loads(captured[0].data)['instructions']
        client.clear()
        assert client._key==''
        def denied(request):
            raise urllib.error.HTTPError(request.full_url, 401, sentinel, {}, BytesIO(sentinel.encode()))
        client = OpenAIClient(sentinel, transport=denied)
        message = must_fail(lambda: client.screen(chunk), 'rejected')
        assert sentinel not in message
        client.clear()
        client = OpenAIClient(sentinel, transport=lambda req: response({'findings': []}, 'incomplete'))
        must_fail(lambda: client.screen(chunk), 'incomplete')
        client.clear()
        must_fail(lambda: NoRedirect().redirect_request(None, None, 302, '', {}, 'https://example.invalid'), 'redirect')
        for path in (root/'reports').rglob('*'):
            if path.suffix in {'.json', '.html'}:
                assert sentinel not in path.read_text(encoding='utf-8')
        assert not list(root.rglob('*.pending'))
        # A whole omitted source page is flagged even if EPUB prose is coherent.
        extra = root/'extra.pdf'
        document = pymupdf.open(pdf)
        page = document.new_page()
        page.insert_textbox((50, 50, 550, 750), 'A wholly different discussion of omitted archival material and population statistics. '*30, fontsize=10)
        document.save(extra)
        document.close()
        coverage, _ = create_review(epub, extra, root/'reports')
        assert any(f['kind']=='missing_text' and f['pages']==[2] for f in coverage['findings'])
    print('AI integrity passed offline: source comparison, budgets/cancellation, secret handling, approval gates, inline protection, original preservation, report reopening, and source-only-page flags.')


if __name__=='__main__':
    main()
