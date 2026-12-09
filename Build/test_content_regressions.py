"""Regression checks for text and contents/export defects found in review."""

from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET
from zipfile import ZipFile, ZIP_STORED

from Build.test_azw3_structure import index_entries, uint
from sota_folio.convert.azw3.writer import convert_epub, read_navigation, resource
from sota_folio.convert.documents import decode_text
from sota_folio.convert.export import export_epub
from sota_folio.convert.kfx.writer import _prepare_index
from sota_folio.convert.mobi.reader import _decode_markup
from sota_folio.kindle.transfer import _helper_timeout, _timeout_message
from sota_folio.pdf.converter import FOLIO
from sota_folio.pdf.text import book_vocabulary, join_text
from sota_folio.review.integrity import serialize_document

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


def make_epub(path):
    with ZipFile(path, 'w') as book:
        book.writestr('mimetype', 'application/epub+zip', compress_type=ZIP_STORED)
        book.writestr('META-INF/container.xml', CONTAINER)
        book.writestr('OEBPS/content.opf', OPF)
        book.writestr('OEBPS/nav.xhtml', NAV)
        book.writestr('OEBPS/style.css', CSS)
        book.writestr('OEBPS/a.xhtml', XHTML_PAGE.format(
            title='Chapter 1', anchor='one', text='First chapter text.', extra=''))
        book.writestr('OEBPS/b.xhtml', XHTML_PAGE.format(
            title='Chapter 2', anchor='two', text='Second chapter text.', extra='<hr/>'))


def check_text_rules():
    assert join_text('twenty-', 'five', True) == 'twenty-five'
    assert join_text('self-', 'evident', True) == 'self-evident'
    assert join_text('indepe-', 'ndently', True) == 'independently'
    words = book_vocabulary(['a co-operate example', 'present day'])
    assert join_text('co-', 'operate', True, words) == 'co-operate'
    assert join_text('pre-', 'sent', True, words) == 'present'
    assert all(FOLIO.fullmatch(t) for t in ('12', 'iv', 'xiv', 'xc'))
    assert not any(FOLIO.fullmatch(t) for t in ('IV', 'I', 'mild', 'civil', 'mix', 'dim'))


def check_encodings():
    sample = ('朱镕基和喆的故事。' * 30 + '这是一个普通的中文文本文件，用于测试编码检测。' * 20)
    assert decode_text(sample.encode('gbk')) == sample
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
    book = root / 'large.kfx'
    book.write_bytes(bytes(64 * 1024 * 1024))
    assert _helper_timeout({'action': 'discover'}) == 30
    assert _helper_timeout({'action': 'copy', 'source': str(book)}) > 660 + 1800,         'A large book on a slow Kindle needs more than the fixed limit'
    backups = root / 'backups'
    session = backups / 'session'
    session.mkdir(parents=True)
    (session / 'Transfer.json').write_text('{"status": "original backed up and SHA256 verified"}', encoding='utf-8')
    message = _timeout_message({'replace_existing': True, 'backup_folder': str(backups)}, 0)
    assert str(session) in message and 'backed up' in message
    assert 'not changed' in _timeout_message({'replace_existing': True, 'backup_folder': str(root / 'none')}, 0)


def main():
    check_text_rules()
    check_encodings()
    check_reviewed_xhtml_keeps_markup()
    with tempfile.TemporaryDirectory(prefix='content-regressions-') as temporary:
        root = Path(temporary)
        check_shared_contents_target(root)
        check_export_keeps_inline_css_urls(root)
        check_kindle_timeout(root)
    print('Content regressions passed: compound hyphens, Roman folios, '
          'GBK and cp1252 decoding, in-place reviewed edits, shared contents targets, CSS data URLs, Kindle timeout recovery.')


if __name__ == '__main__':
    main()
