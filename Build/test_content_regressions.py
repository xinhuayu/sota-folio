"""Regression checks for text and contents/export defects found in review."""

from pathlib import Path
import json
import subprocess
import tempfile
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET
from zipfile import ZipFile, ZIP_STORED

from Build.test_azw3_structure import index_entries, uint
from sota_folio.convert.azw3.writer import convert_epub, read_navigation, resource
from sota_folio.convert.documents import decode_text
from sota_folio.convert.export import export_epub
from sota_folio.convert.kfx.writer import _prepare_index, inspect_kfx
from sota_folio.convert.mobi.reader import _decode_markup
from sota_folio.convert.epub.structure import validate_epub
from sota_folio.convert.pipeline import convert_book
from sota_folio.kindle.transfer import _helper_timeout, _timeout_message, _wait_helper
from sota_folio.pdf.converter import FOLIO
from sota_folio.pdf.text import book_vocabulary, join_text
from sota_folio.review.integrity import digest, load_book, save_reviewed_copy, serialize_document

XHTML_PAGE = '''<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>{title}</title><link rel="stylesheet" href="style.css" type="text/css"/></head>
<body><!-- kept comment --><section epub:type="chapter"><h1 id="{anchor}">{title}</h1><p>{text}</p>{extra}</section></body>
</html>'''
NAV = '''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>Contents</title></head>
<body><nav epub:type="toc"><ol>
<li><a href="a.xhtml">Part One</a><ol><li><a href="a.xhtml">Chapter 1</a></li></ol></li>
<li><a href="b.xhtml#two">Chapter 2</a></li>
</ol></nav></body></html>'''
OPF = '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:uuid:5f0c3c1e-0000-4000-8000-000000000001</dc:identifier>
<dc:title>Regression book</dc:title><dc:creator>Test</dc:creator><dc:language>en</dc:language>
<meta property="dcterms:modified">2026-01-01T00:00:00Z</meta></metadata>
<manifest>
<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
<item id="a" href="a.xhtml" media-type="application/xhtml+xml"/>
<item id="b" href="b.xhtml" media-type="application/xhtml+xml"/>
<item id="css" href="style.css" media-type="text/css"/>
</manifest>
<spine><itemref idref="a"/><itemref idref="b"/></spine>
</package>'''
CONTAINER = '''<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>'''
CSS = 'body{background:url("data:image/gif;base64,R0lGODlhAQABAAAAACw=")} h1{background:url(https://example.invalid/x.png)}'


def make_epub(path, *, nav=NAV, css=CSS, first_text='First chapter text.',
              extra='', doctype='<!DOCTYPE html>'):
    with ZipFile(path, 'w') as book:
        book.writestr('mimetype', 'application/epub+zip', compress_type=ZIP_STORED)
        book.writestr('META-INF/container.xml', CONTAINER)
        book.writestr('OEBPS/content.opf', OPF)
        book.writestr('OEBPS/nav.xhtml', nav)
        book.writestr('OEBPS/style.css', css)
        book.writestr('OEBPS/a.xhtml', XHTML_PAGE.format(
            title='Chapter 1', anchor='one', text=first_text, extra=extra).replace('<!DOCTYPE html>', doctype))
        book.writestr('OEBPS/b.xhtml', XHTML_PAGE.format(
            title='Chapter 2', anchor='two', text='Second chapter text.', extra='<hr/>'))


def check_text_rules():
    assert join_text('twenty-', 'five', True) == 'twenty-five'
    assert join_text('self-', 'evident', True) == 'self-evident'
    assert join_text('indepe-', 'ndently', True) == 'independently'
    assert join_text('self-', 'ish', True) == 'selfish'
    assert join_text('self-', 'less', True) == 'selfless'
    assert join_text('twenty-', 'fold', True) == 'twentyfold'
    assert join_text('half-', 'hearted', True) == 'half-hearted'
    words = book_vocabulary(['a co-operate example', 'present day'])
    assert join_text('co-', 'operate', True, words) == 'co-operate'
    assert join_text('pre-', 'sent', True, words) == 'present'
    assert all(FOLIO.fullmatch(t) for t in ('12', 'iv', 'xiv', 'xc'))
    assert not any(FOLIO.fullmatch(t) for t in ('IV', 'I', 'mild', 'civil', 'mix', 'dim'))


def check_encodings(root):
    sample = ('朱镕基和喆的故事。' * 30 + '这是一个普通的中文文本文件，用于测试编码检测。' * 20)
    assert decode_text(sample.encode('gbk')) == sample
    mixed = '這是一本繁體中文書籍，內容包括歷史背景、文化研究與相關文獻。' * 100 + '日本語の「あ」。'
    source = root / 'traditional.txt'
    source.write_bytes(mixed.encode('big5'))
    epub = root / 'traditional.epub'
    convert_book(source, epub)
    _, _, blocks = load_book(epub)
    assert any('日本語の「あ」。' in block['text'] for block in blocks)
    extension = '𠵱'.encode('big5hkscs')
    with patch('chardet.detect', return_value={'encoding': 'Big5', 'confidence': .99}):
        assert decode_text(extension) == '𠵱'
    legacy = (b'<html><head><meta http-equiv="content-type" content="text/html; charset=windows-1252" />'
              b'</head><body>Caf\xe9</body></html>')
    assert 'Café' in _decode_markup(legacy)


def check_reviewed_xhtml_keeps_markup():
    original = XHTML_PAGE.format(title='Chapter 1', anchor='one', text='A substantialy long line.',
                                 extra='').encode('utf-8')
    tree = ET.fromstring(original)
    paragraph = tree.find('.//{*}p')
    paragraph.text = paragraph.text.replace('substantialy', 'substantially')
    saved = serialize_document(original, tree, [('substantialy', 'substantially')])
    assert saved == original.replace(b'substantialy', b'substantially'), 'Edit was not spliced in place'
    # Force the fallback path: an edit that cannot be located in the source text.
    fallback = serialize_document(original, tree, [('not present', 'x')])
    assert b'<!DOCTYPE html>' in fallback and b'html:' not in fallback and b'ns0:' not in fallback
    assert b'epub:type="chapter"' in fallback


def check_reviewed_epub_keeps_internal_doctype(root):
    original = root / 'internal-dtd.epub'
    destination = root / 'reviewed-dtd.epub'
    doctype = '<!DOCTYPE html [<!ENTITY first "First"><!ENTITY year "2026">]>'
    make_epub(original, first_text='&first; chapter text. &year;', doctype=doctype)
    assert validate_epub(original)['status'] == 'passed'
    _, _, blocks = load_book(original)
    block = next(block for block in blocks if block['text'] == 'First chapter text. 2026')
    import pymupdf
    pdf = root / 'reference.pdf'
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 90), 'Revised chapter text. 2026')
        document.save(pdf)
    report = dict(
        epub=str(original), epub_sha256=digest(original), pdf=str(pdf), pdf_sha256=digest(pdf),
        findings=[dict(block_id=block['id'], decision='approved', verdict='supported',
                       before='First chapter text.', after='Revised chapter text.')],
    )
    # The decoded quote spans an entity, so it cannot use the in-place splice.
    with patch('sota_folio.review.integrity.write_report'):
        assert save_reviewed_copy(report, destination)['approved_edits'] == 1
    assert validate_epub(destination)['status'] == 'passed'
    with ZipFile(destination) as archive:
        page = archive.read('OEBPS/a.xhtml')
        assert doctype.encode() in page
        assert ET.fromstring(page).findtext('.//{*}p') == 'Revised chapter text. 2026'

    original_wide = XHTML_PAGE.format(title='Test', anchor='one', text='Old', extra='')
    original_wide = original_wide.replace('utf-8', 'utf-16').replace('<!DOCTYPE html>', doctype)
    wide = original_wide.encode('utf-16')
    tree = ET.fromstring(wide)
    tree.find('.//{*}p').text = 'New'
    assert doctype.encode() in serialize_document(wide, tree, [('Old', 'New')])


def check_pdf_dehyphenation(root):
    import pymupdf as fitz

    source = root / 'split words.pdf'
    epub = root / 'split words.epub'
    with fitz.open() as doc:
        page = doc.new_page(width=580, height=760)
        page.insert_text((70, 71), 'Change and choice', fontsize=18)
        for y, text in [
            (130, 'Most people explained the results patiently. In this case the student was self-'),
            (144, 'ish on occasion and showed little interest in the community project.'),
            (185, 'The supervisors wrote that the lesson was self-'),
            (199, 'evident to all members of the review committee.'),
        ]:
            page.insert_text((70, y), text, fontsize=11)
        doc.save(source)
    convert_book(source, epub, {'ocr': 'off', 'ocr_language': 'en-US',
                                'chapters': [{'page': 1, 'level': 1, 'title': 'Change and choice'}]})
    _, _, blocks = load_book(epub)
    paragraphs = ' '.join(block['text'] for block in blocks)
    assert 'selfish on occasion' in paragraphs and 'self-evident to all members' in paragraphs


def check_shared_contents_target(root):
    epub = root / 'nav.epub'
    make_epub(epub)
    with ZipFile(epub) as archive:
        entries = read_navigation(archive, 'OEBPS/nav.xhtml', None)
        assert [e.label for e in entries] == ['Part One', 'Chapter 1', 'Chapter 2']
        assert entries[1].parent == 0 and entries[0].parent is None
        package = ET.fromstring(archive.read('OEBPS/content.opf'))
        ncx = _prepare_index(archive, 'OEBPS/content.opf', package, 'OEBPS/nav.xhtml', None,
                             read_navigation, resource)
    tree = ET.fromstring(next(iter(ncx.values())))
    top = tree.findall('{*}navMap/{*}navPoint')
    assert [p.findtext('{*}navLabel/{*}text') for p in top] == ['Part One', 'Chapter 2']
    assert top[0].find('{*}navPoint/{*}navLabel/{*}text').text == 'Chapter 1'

    azw3 = root / 'nav.azw3'
    convert_epub(epub, azw3)
    data = azw3.read_bytes()
    count = int.from_bytes(data[76:78], 'big')
    offsets = [uint(data, 78 + n * 8) for n in range(count)] + [len(data)]
    records = [data[a:b] for a, b in zip(offsets, offsets[1:])]
    navigation = index_entries(records, uint(records[0], 0xF4))
    assert len(navigation) == 3, 'A contents entry sharing a destination was lost'
    for number, (_, values) in enumerate(navigation):
        assert (values.get(21) or [None])[0] != number, 'A contents entry is its own parent'


def check_contents_group_without_link(root):
    epub = root / 'grouped.epub'
    make_epub(epub, nav=NAV.replace('<a href="a.xhtml">Part One</a>', '<span>Part One</span>'))
    with ZipFile(epub) as archive:
        entries = read_navigation(archive, 'OEBPS/nav.xhtml', None)
    assert [(entry.label, entry.parent) for entry in entries] == [
        ('Part One', None), ('Chapter 1', 0), ('Chapter 2', None),
    ]
    kfx = root / 'grouped.kfx'
    report = convert_book(epub, kfx)
    assert report['validation']['missing_contents_entries'] == []
    toc = inspect_kfx(kfx)['toc']
    assert [entry['title'] for entry in toc] == ['Part One', 'Chapter 2']
    assert [entry['title'] for entry in toc[0]['children']] == ['Chapter 1']
    assert toc[0]['href'] == toc[0]['children'][0]['href']


def check_svg_and_stylesheet_report(root):
    epub = root / 'svg-urls.epub'
    remote = '//example.invalid/figure.png'
    make_epub(epub, css=CSS + ' p{background:url(missing-bg.png)}',
              extra='<svg xmlns="http://www.w3.org/2000/svg" width="30" height="30">'
                    f'<image href="{remote}" width="30" height="30"/></svg>')
    for suffix in ('html', 'md'):
        exported = root / f'svg-urls.{suffix}'
        report = convert_book(epub, exported)
        assert remote in exported.read_text(encoding='utf-8')
        warning = 'A stylesheet resource is missing and was left unchanged: missing-bg.png'
        assert (warning in report['warnings']) == (suffix == 'html')
        if suffix == 'html':
            assert warning in Path(report['report_path']).read_text(encoding='utf-8')


def check_export_keeps_inline_css_urls(root):
    epub = root / 'export.epub'
    make_epub(epub)
    result = export_epub(epub, root / 'export.html')
    html = (root / 'export.html').read_text(encoding='utf-8')
    assert 'data:image/gif;base64,R0lGODlhAQABAAAAACw=' in html
    assert 'https://example.invalid/x.png' in html
    result = export_epub(epub, root / 'export.md')
    assert result['assets_folder'] is None, 'Markdown copied stylesheet resources it never uses'


def check_kindle_timeout(root):
    assert _helper_timeout({'action': 'discover'}) == 30
    book = root / 'small.kfx'
    book.write_bytes(b'x' * 1024)
    request = {'action': 'copy', 'source': str(book), 'replace_existing': True}
    initial = _helper_timeout(request)
    size_path = root / 'existing-size.txt'
    size_path.write_text(str(1024 ** 3), encoding='ascii')
    budget = _helper_timeout(request, 1024 ** 3)
    assert initial == 660 and budget > initial + 4096
    process = Mock()
    process.wait.side_effect = [subprocess.TimeoutExpired('kindle_usb', initial), 0]
    with patch('sota_folio.kindle.transfer.monotonic', side_effect=[10, 10 + initial]):
        assert _wait_helper(process, request, size_path) == 0
    assert [call.kwargs['timeout'] for call in process.wait.call_args_list] == [initial, budget - initial]

    process.wait.reset_mock()
    process.wait.side_effect = subprocess.TimeoutExpired('kindle_usb', initial)
    with patch('sota_folio.kindle.transfer.monotonic', side_effect=[10, 10 + initial]):
        try:
            _wait_helper(process, request, root / 'missing-size.txt')
        except subprocess.TimeoutExpired:
            pass
        else:
            raise AssertionError('A stalled transfer without an existing size must time out')
    process.wait.assert_called_once_with(timeout=initial)


def check_kindle_recovery_lookup(root):
    backups = root / 'backups'
    request = dict(replace_existing=True, backup_folder=str(backups),
                   name='Next.kfx', transfer_id='current-transfer')
    for directory, name in [('previous-edition', 'Previous.kfx'), ('same-name-retry', request['name'])]:
        unrelated = backups / directory
        unrelated.mkdir(parents=True)
        (unrelated / name).write_bytes(b'old unrelated book')
        (unrelated / 'Transfer.json').write_text(
            json.dumps(dict(status='replaced and SHA256 verified', target=name)), encoding='utf-8')
    message = _timeout_message(request)
    assert 'Previous.kfx' not in message and 'verified original' not in message

    current = backups / request['transfer_id']
    current.mkdir()
    backup = current / request['name']
    backup.write_bytes(b'original book')
    (current / 'Transfer.json').write_text(
        json.dumps(dict(status='original backed up and SHA256 verified', target=request['name'])),
        encoding='utf-8-sig')
    message = _timeout_message(request)
    assert str(backup) in message and 'backed up' in message and 'Previous.kfx' not in message
    assert str(backup) not in _timeout_message(dict(request, name='Different.kfx'))


def main():
    check_text_rules()
    check_reviewed_xhtml_keeps_markup()
    with tempfile.TemporaryDirectory(prefix='content-regressions-') as temporary:
        root = Path(temporary)
        check_encodings(root)
        check_pdf_dehyphenation(root)
        check_reviewed_epub_keeps_internal_doctype(root)
        check_shared_contents_target(root)
        check_contents_group_without_link(root)
        check_export_keeps_inline_css_urls(root)
        check_svg_and_stylesheet_report(root)
        check_kindle_timeout(root)
        check_kindle_recovery_lookup(root)
    print('Content regressions passed: compound hyphens, Roman folios, '
          'Big5, GBK and cp1252 decoding, reviewed EPUB markup, shared and grouped contents, '
          'SVG and stylesheet exports, Kindle timeout and recovery.')


if __name__ == '__main__':
    main()
