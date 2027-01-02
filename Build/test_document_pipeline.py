"""Document imports, conservative cleanup and EPUB/HTML/Markdown/AZW3 exports."""
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from io import BytesIO
import re,base64,hashlib,json,xml.etree.ElementTree as ET
from urllib.parse import unquote
from PIL import Image,ImageDraw
from sota_folio.convert.pipeline import convert_book
from sota_folio.convert.epub.cleanup import clean_epub
from sota_folio.convert.epub.structure import validate_epub
from Build.test_mobi_conversion import read_text
from sota_folio.convert.documents import W
from sota_folio.convert.epub.repair import parse_book_xml
from sota_folio.convert.kfx.writer import inspect_kfx, make_kindle_thumbnail


def test_markdown_figure_and_quote(root):
    source = root / 'figure.html'
    Image.new('RGB', (60, 40), 'blue').save(root / 'figure.png')
    source.write_text(
        '<html><body><h1>Study</h1><figure><img src="figure.png" alt="Observed results">'
        '<figcaption>Figure 1. Margins.</figcaption></figure>'
        '<blockquote>Opening <em>quoted words</em>.<p>Second paragraph.</p></blockquote>'
        '</body></html>', encoding='utf-8')
    epub, markdown = root / 'figure.epub', root / 'figure.md'
    convert_book(source, epub)
    convert_book(epub, markdown)
    text = markdown.read_text(encoding='utf-8')
    reference = re.search(r'!\[Observed results\]\(([^)]+)\)', text)
    assert reference and (root / unquote(reference[1])).is_file(), text
    assert 'Figure 1. Margins.' in text
    assert '> Opening *quoted words*.' in text and '> Second paragraph.' in text
    round_trip = root / 'figure-round-trip.epub'
    convert_book(markdown, round_trip)
    with ZipFile(round_trip) as archive:
        tree = ET.fromstring(archive.read('OEBPS/book.xhtml'))
    assert tree.find('.//{*}img').get('alt') == 'Observed results'
    assert 'Opening quoted words.' in ''.join(tree.find('.//{*}blockquote').itertext())


def test_word_content_controls(root):
    source, output = root / 'controls.docx', root / 'controls.epub'
    with ZipFile(source, 'w') as archive:
        archive.writestr('word/document.xml', f'''
          <w:document xmlns:w="{W}"><w:body>
            <w:p><w:r><w:t>Ordinary paragraph.</w:t></w:r></w:p>
            <w:sdt><w:sdtPr/><w:sdtContent>
              <w:p><w:r><w:t>Controlled paragraph.</w:t></w:r></w:p>
              <w:sdt><w:sdtContent>
                <w:p><w:r><w:t>Nested controlled paragraph.</w:t></w:r></w:p>
              </w:sdtContent></w:sdt>
              <w:tbl><w:tr><w:tc>
                <w:p><w:r><w:t>Controlled table cell.</w:t></w:r></w:p>
              </w:tc></w:tr></w:tbl>
            </w:sdtContent></w:sdt>
          </w:body></w:document>''')
    convert_book(source, output)
    with ZipFile(output) as archive:
        tree = ET.fromstring(archive.read('OEBPS/book.xhtml'))
    assert [p.text for p in tree.findall('.//{*}body/{*}p')] == [
        'Ordinary paragraph.', 'Controlled paragraph.', 'Nested controlled paragraph.']
    assert tree.findtext('.//{*}td/{*}p') == 'Controlled table cell.'


def test_word_note_separators(root):
    source, output = root / 'notes.docx', root / 'notes.epub'
    with ZipFile(source, 'w') as archive:
        archive.writestr('word/document.xml', f'''
          <w:document xmlns:w="{W}"><w:body><w:p>
            <w:r><w:t>Statement with sources.</w:t><w:footnoteReference w:id="1"/><w:endnoteReference w:id="2"/></w:r>
          </w:p></w:body></w:document>''')
        for kind, note_id in [('footnote', 1), ('endnote', 2)]:
            archive.writestr(f'word/{kind}s.xml', f'''
              <w:{kind}s xmlns:w="{W}">
                <w:{kind} w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:{kind}>
                <w:{kind} w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:{kind}>
                <w:{kind} w:id="{note_id}"><w:p><w:r><w:t>Source {kind}.</w:t></w:r></w:p></w:{kind}>
              </w:{kind}s>''')
    convert_book(source, output)
    assert validate_epub(output)['status'] == 'passed'
    with ZipFile(output) as archive:
        tree = ET.fromstring(archive.read('OEBPS/book.xhtml'))
    assert len(tree.findall('.//{*}aside')) == 2
    for kind, note_id in [('footnote', 1), ('endnote', 2)]:
        identifier = f'{kind}Reference-{note_id}'
        anchor = tree.find(f'.//{{*}}a[@id="ref-{identifier}"]')
        note = tree.find(f'.//{{*}}aside[@id="{identifier}"]')
        assert anchor.get('href') == f'#{identifier}'
        assert note.findtext('{*}p') == f'Source {kind}.'
        assert note.find('{*}a').get('href') == f'#ref-{identifier}'

def test_epub_recovery(root):
    source = root / 'broken.epub'
    package = '''<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
      <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
        <dc:title>Document 04</dc:title><dc:creator>Test Author</dc:creator>
        <dc:identifier id="uid">urn:uuid:2c41ee67-a54d-4d4a-b509-2c946ea40b2a</dc:identifier><dc:language>en</dc:language>
      </metadata>
      <manifest>
        <item id="chapter" href="text/chapter.xhtml" media-type="application/xhtml+xml"/>
        <item id="nav" href="text/nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
        <item id="ncx" href="index/toc.ncx" media-type="application/x-dtbncx+xml"/>
      </manifest><spine toc="ncx"><itemref idref="chapter"/></spine>
    </package>'''
    with ZipFile(source, 'w') as archive:
        archive.writestr('mimetype', 'application/epub+zip')
        archive.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="EPUB/content.opf"/></rootfiles></container>')
        archive.writestr('EPUB/package.opf', package)
        archive.writestr('EPUB/index/toc.ncx', '''<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap>
          <navPoint id="n1"><navLabel><text>Chapter</text></navLabel><content src="../text/chapter.xhtml#repeat"/>
            <navPoint id="n2"><navLabel><text>Note</text></navLabel><content src="../text/chapter.xhtml#legacy"/></navPoint>
            <navPoint id="n3"><navLabel><text>Section</text></navLabel><content src="../text/chapter.xhtml#absent"/></navPoint>
          </navPoint></navMap></ncx>''')
        archive.writestr('EPUB/text/chapter.xhtml', '''<html xmlns="http://www.w3.org/1999/xhtml"><body>
          <h1 id="repeat">Chapter</h1><p>W\x18at&#1; and &#x110000; remain visible.
          <p id="repeat">Second paragraph.<a name="legacy"></a><a href="#LEGACY">Note</a>
          <a href="../missing.xhtml">Keep this link label</a>
        </body></html>''')
    before = source.read_bytes()
    output = root / 'recovered.epub'
    report = convert_book(source, output)
    assert validate_epub(output)['status'] == 'passed'
    assert report['cleanup']['invalid_xml_characters_replaced'] == 3
    assert report['cleanup']['duplicate_anchors_renamed'] == 1
    assert report['cleanup']['named_anchors_restored'] == 1
    assert report['cleanup']['html_documents_repaired'] == 1
    assert any('EPUB/package.opf' in item for item in report['warnings'])
    assert any('EPUB/index/toc.ncx' in item for item in report['warnings'])
    audit = json.loads(Path(report['report_path']).read_text(encoding='utf-8'))
    # Structurally valid, but a missing link was reduced to a label.
    assert audit['preflight']['issues'] and audit['status'] == 'needs review'
    assert audit['validation']['status'] == 'passed'
    assert any(r['original'] == '#LEGACY' and r['replacement'] == '#legacy' for r in audit['repairs'])
    assert any(r['original'] == '../missing.xhtml' and r['replacement'] is None for r in audit['repairs'])
    with ZipFile(output) as archive:
        nav = ET.fromstring(archive.read('EPUB/text/nav.xhtml'))
        assert nav.find('.//{*}ol/{*}li/{*}ol/{*}li/{*}a').get('href') == 'chapter.xhtml#legacy'
        assert list(nav.iterfind('.//{*}a'))[-1].get('href') == 'chapter.xhtml'
        chapter = ET.fromstring(archive.read('EPUB/text/chapter.xhtml'))
        assert 'W\ufffdat\ufffd and \ufffd' in ''.join(chapter.itertext())
        assert chapter.find('.//{*}h1').get('id') == 'repeat'
        assert chapter.find('.//{*}p[@id="repeat-2"]') is not None
        assert next(a for a in chapter.iterfind('.//{*}a') if a.text == 'Keep this link label').get('href') is None
    azw3 = root / 'recovered.azw3'
    convert_book(source, azw3)
    assert 'W\ufffdat\ufffd and \ufffd'.encode() in read_text(azw3)
    assert source.read_bytes() == before

    # Required metadata uses strict XML recovery, including UTF-16.
    stats = {}
    sample = '<title>Math ∑ and 漢字\ufffe\u0002&#xD800;😀</title>'.encode('utf-16')
    assert parse_book_xml(sample, 'sample.opf', stats).text == 'Math ∑ and 漢字\ufffd\ufffd\ufffd😀'
    assert stats['invalid_xml_characters_replaced'] == 3

    ambiguous = root / 'ambiguous.epub'
    with ZipFile(source) as existing, ZipFile(ambiguous, 'w') as archive:
        for name in existing.namelist():
            archive.writestr(name, existing.read(name))
        archive.writestr('EPUB/alternative.opf', package)
    rejected = root / 'ambiguous-output.epub'
    try:
        convert_book(ambiguous, rejected)
    except ValueError as error:
        assert 'unique replacement' in str(error)
        audit = json.loads(Path(error.conversion_report).read_text(encoding='utf-8'))
        assert audit['status'] == 'failed' and audit['preflight']['issues']
    else:
        raise AssertionError('Ambiguous EPUB package selection should require a corrected source.')
    assert not rejected.exists()


def test_unencrypted_kfx_output(root):
    document = root / 'test-kfx.md'
    document.write_text('# Chapter One\n\nThis book has searchable text.\n\n## Details\n\nAnother paragraph.\n',
                        encoding='utf-8')
    epub, azw3 = root / 'test-kfx.epub', root / 'test-kfx.azw3'
    convert_book(document, epub)
    convert_book(epub, azw3)
    for source in (epub, azw3):
        before = source.read_bytes()
        output = root / (source.suffix[1:] + '-output.kfx')
        report = convert_book(source, output)
        assert report['validation']['format'] == 'KFX' and report['validation']['drm_scheme'] == 0
        toc = inspect_kfx(output)['toc']
        assert toc[0]['title'] == 'Chapter One'
        assert toc[0]['children'][0]['title'] == 'Details'
        assert source.read_bytes() == before

    protected = root / 'blocked-kfx.epub'
    with ZipFile(epub) as source, ZipFile(protected, 'w') as archive:
        for name in source.namelist():
            archive.writestr(name, source.read(name))
        archive.writestr('META-INF/encryption.xml', """
          <encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
            <EncryptedData xmlns="http://www.w3.org/2001/04/xmlenc#">
              <EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/>
              <CipherData><CipherReference URI="OEBPS/book.xhtml"/></CipherData>
            </EncryptedData>
          </encryption>""")
    blocked = root / 'blocked-kfx.kfx'
    try:
        convert_book(protected, blocked)
    except ValueError as error:
        assert 'unencrypted' in str(error)
    else:
        raise AssertionError('Protected EPUB was accepted for KFX export')
    assert not blocked.exists()


def test_cover_repair(root):
    source = root / 'missing cover.epub'
    clean = root / 'text cover.epub'
    pkg = '''<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
      <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Cover &amp; Chapters</dc:title>
        <dc:creator>Author Name</dc:creator><dc:language>en</dc:language>
        <dc:identifier id="uid">test-cover</dc:identifier></metadata>
      <manifest><item id="cover" href="text/old_cover.xhtml" media-type="application/xhtml+xml"/>
        <item id="body" href="text/body.xhtml" media-type="application/xhtml+xml"/>
        <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/></manifest>
      <spine toc="ncx"><itemref idref="cover"/><itemref idref="body"/></spine></package>'''
    chapter = '''<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Chapter</title></head>
      <body><h1 id="chapter">Chapter</h1><p>Original body text.</p>
        <a href="old_cover.xhtml#removed">Cover</a>
        <a href="another-missing-page.xhtml">Cover</a>
        <a href="https://example.test/cover.xhtml">Cover</a></body></html>'''
    with ZipFile(source, 'w') as archive:
        archive.writestr('mimetype', 'application/epub+zip')
        archive.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="EPUB/content.opf"/></rootfiles></container>')
        archive.writestr('EPUB/content.opf', pkg)
        archive.writestr('EPUB/text/body.xhtml', chapter)
        archive.writestr('EPUB/toc.ncx', '''<ncx><navMap>
          <navPoint id="cover"><navLabel><text>Cover</text></navLabel><content src="text/old_cover.xhtml"/></navPoint>
          <navPoint id="chapter"><navLabel><text>Chapter</text></navLabel><content src="text/body.xhtml#chapter"/></navPoint>
        </navMap></ncx>''')
    before = source.read_bytes()
    report = convert_book(source, clean)
    assert report['cleanup']['cover_repairs'] == 3
    assert {issue['kind'] for issue in report['repairs']} >= {'missing_cover_page', 'broken_cover_link'}
    assert report['validation']['cover']['action'] == 'generated'
    with ZipFile(clean) as archive:
        cover = ET.fromstring(archive.read('EPUB/recovered-cover.xhtml'))
        assert cover.findtext('.//{*}h1') == 'Cover & Chapters'
        assert cover.findtext('.//{*}p') == 'Author Name'
        body = ET.fromstring(archive.read('EPUB/text/body.xhtml'))
        assert body.findtext('.//{*}p') == 'Original body text.'
        assert [a.get('href') for a in body.findall('.//{*}a')] == [
            '../recovered-cover.xhtml#recovered-cover-start', None, 'https://example.test/cover.xhtml']
        assert ET.fromstring(archive.read('EPUB/recovered-nav.xhtml')).find('.//{*}a').get('href') == 'recovered-cover.xhtml#recovered-cover-start'
        package = ET.fromstring(archive.read('EPUB/content.opf'))
        assert [i.get('idref') for i in package.findall('{*}spine/{*}itemref')] == ['recovered-cover', 'body']
        [art] = [item for item in package.findall('{*}manifest/{*}item') if 'cover-image' in item.get('properties', '').split()]
        with Image.open(BytesIO(archive.read('EPUB/' + art.get('href')))) as thumbnail_source:
            thumbnail_source.load()
            assert thumbnail_source.format == 'JPEG'
    assert not clean_epub(clean, root / 'unchanged cover.epub')['cleanup'].get('cover_repairs')
    azw3 = root / 'text cover.azw3'
    result = convert_book(clean, azw3)
    assert result['validation']['thumbnail']['status'] == 'embedded'
    assert b'Author Name' in read_text(azw3) and b'Original body text.' in read_text(azw3)
    kfx = root / 'text cover.kfx'
    result = convert_book(clean, kfx)
    assert not result['validation'].get('cover_warning')
    assert inspect_kfx(kfx)['toc'][0]['title'] == 'Cover'
    with Image.open(make_kindle_thumbnail(kfx, root)) as thumbnail:
        assert thumbnail.format == 'JPEG' and thumbnail.width <= 330 and thumbnail.height <= 500
    assert source.read_bytes() == before

    # A real cover page takes priority. If its only illustration is absent,
    # the page itself becomes the text cover and retains its anchor.
    art_manifest = '''
      <item id="art" href="art.jpg" media-type="image/jpeg" properties="cover-image"/>
      <item id="cover" href="text/cover.xhtml" media-type="application/xhtml+xml"/>'''
    pkg = pkg.replace('<item id="cover" href="text/old_cover.xhtml" media-type="application/xhtml+xml"/>', art_manifest)
    pkg = pkg.replace('</spine></package>',
                      '</spine><guide><reference type="cover" href="text/cover.xhtml"/></guide></package>')
    for present in (True, False):
        existing = root / f'cover-art-{present}.epub'
        image = BytesIO()
        Image.new('RGB', (30, 40), 'blue').save(image, 'JPEG')
        with ZipFile(source) as old, ZipFile(existing, 'w') as archive:
            for name in old.namelist():
                data = old.read(name)
                archive.writestr(name, pkg if name == 'EPUB/content.opf' else data)
            archive.writestr('EPUB/text/cover.xhtml',
                '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Cover</title></head>'
                '<body><img id="portrait" src="../art.jpg" alt="Original artwork"/></body></html>')
            if present:
                archive.writestr('EPUB/art.jpg', image.getvalue())
        fixed = root / f'cover-art-fixed-{present}.epub'
        clean_epub(existing, fixed, optimize_images=False)
        with ZipFile(fixed) as archive:
            assert 'EPUB/recovered-cover.xhtml' not in archive.namelist()
            cover = ET.fromstring(archive.read('EPUB/text/cover.xhtml'))
            if present:
                assert archive.read('EPUB/art.jpg') == image.getvalue() and cover.find('.//{*}img') is not None
            else:
                assert cover.findtext('.//{*}h1') == 'Cover & Chapters'
                assert cover.find('.//*[@id="portrait"]') is not None
            body = ET.fromstring(archive.read('EPUB/text/body.xhtml'))
            assert body.find('.//{*}a').get('href') == 'cover.xhtml'

    # A marked but corrupt asset must not hide valid artwork in the cover page.
    damaged = root / 'wrong cover reference.epub'
    artwork = BytesIO()
    Image.new('RGBA', (44, 65), (24, 60, 96, 144)).save(artwork, 'PNG')
    with ZipFile(root / 'cover-art-True.epub') as old, ZipFile(damaged, 'w') as archive:
        for name in old.namelist():
            payload = old.read(name)
            if name == 'EPUB/content.opf':
                payload = payload.replace(b'</manifest>', b'<item id="portrait" href="jacket.png" media-type="image/png"/></manifest>')
            elif name == 'EPUB/text/cover.xhtml':
                payload = payload.replace(b'../art.jpg', b'../jacket.png')
            elif name == 'EPUB/art.jpg':
                payload = b'invalid JPEG'
            archive.writestr(name, payload)
        archive.writestr('EPUB/jacket.png', artwork.getvalue())
    fixed = root / 'corrected cover reference.epub'
    report = convert_book(damaged, fixed, {'optimize_images': False})
    assert report['validation']['cover']['action'] == 'metadata repaired'
    with ZipFile(fixed) as archive:
        package = ET.fromstring(archive.read('EPUB/content.opf'))
        cover_ids = [item.get('id') for item in package.findall('{*}manifest/{*}item')
                     if 'cover-image' in item.get('properties', '').split()]
        assert cover_ids == ['portrait']
        assert archive.read('EPUB/jacket.png') == artwork.getvalue()

def test_missing_resource_tolerance(root):
    source = root / 'missing resources.epub'
    output = root / 'partial input.epub'
    metadata = '''<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
      <dc:title>Document 03</dc:title><dc:creator>Test Author</dc:creator>
      <dc:identifier id="uid">partial-book</dc:identifier><dc:language>en</dc:language></metadata>'''
    package = f'''<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
      {metadata}<manifest>
        <item id="nav" href="Text/nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
        <item id="chapter1" href="text/first.xhtml" media-type="application/xhtml+xml"/>
        <item id="chapter2" href="Text/second.xhtml" media-type="application/xhtml+xml"/>
        <item id="chapter3" href="Text/third.xhtml" media-type="application/xhtml+xml"/>
        <item id="image" href="images/kept.png" media-type="image/png"/>
        <item id="missing-image" href="Images/gone.png" media-type="image/png"/>
        <item id="style" href="missing.css" media-type="text/css"/>
      </manifest><spine><itemref idref="chapter1"/><itemref idref="chapter2"/><itemref idref="chapter3"/></spine>
      <guide><reference type="title-page" href="Text/unavailable-note.xhtml"/></guide>
      </package>'''
    chapter = '''<html xmlns="http://www.w3.org/1999/xhtml"><head><title>First</title>
      <link rel="stylesheet" href="../missing.css"/><link rel="themeData" href="../missing.xml"/></head><body>
      <h1 id="first">First chapter</h1><p>The text before the missing image.</p>
      <figure><img id="chart" src="../Images/gone.png" alt="Trend over time"/>
        <figcaption>Figure caption retained.</figcaption></figure>
      <p><img src="../images/kept.png" alt="Real illustration"/></p>
      <p><a href="second.xhtml#old">Read the second chapter</a></p>
      <p><a href="third.xhtml#real">Working link</a><a href="missing-reference.pdf">Original dead link label</a></p>
      </body></html>'''
    nav = '''<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
      <head><title>Contents</title></head><body><nav epub:type="toc"><ol>
      <li><a href="first.xhtml#first">First chapter</a>
        <ol><li><a href="second.xhtml#old">Second chapter</a></li></ol></li>
      <li><a href="third.xhtml#real">Third chapter</a></li>
      <li><a href="appendix.xhtml">Appendix</a></li>
      </ol></nav></body></html>'''
    art = BytesIO()
    Image.new('RGB', (25, 35), 'blue').save(art, 'PNG')
    container = '<container><rootfiles><rootfile full-path="EPUB/content.opf"/></rootfiles></container>'
    with ZipFile(source, 'w') as archive:
        archive.writestr('mimetype', 'application/epub+zip')
        archive.writestr('META-INF/container.xml', container)
        archive.writestr('EPUB/content.opf', package)
        archive.writestr('EPUB/Text/first.xhtml', chapter)
        archive.writestr('EPUB/Text/nav.xhtml', nav)
        archive.writestr('EPUB/Text/third.xhtml',
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Third</title></head>'
            '<body><h1 id="real">Third chapter</h1><p>Later text survives.</p></body></html>')
        archive.writestr('EPUB/Images/kept.png', art.getvalue())
    original = source.read_bytes()
    report = convert_book(source, output, {'optimize_images': False})
    repairs = report['repairs']
    assert sum(row['kind'] == 'missing_section' for row in repairs) == 2
    assert sum(row['kind'] == 'missing_illustration' for row in repairs) == 1
    assert sum(row['kind'] == 'resource_path' for row in repairs) >= 3
    assert validate_epub(output)['status'] == 'passed'
    with ZipFile(output) as archive:
        assert archive.read('EPUB/Images/kept.png') == art.getvalue()
        assert 'EPUB/Images/gone.png' not in archive.namelist()
        second = ET.fromstring(archive.read('EPUB/Text/second.xhtml'))
        assert second.findtext('.//{*}h1') == 'Second chapter'
        assert second.findtext('.//{*}p') == '[This section is missing from the source file.]'
        first = ET.fromstring(archive.read('EPUB/Text/first.xhtml'))
        assert first.findtext('.//{*}figcaption') == 'Figure caption retained.'
        assert first.findtext('.//*[@id="chart"]') == '[Illustration unavailable: Trend over time]'
        links = {node.text: node.get('href') for node in first.findall('.//{*}a')}
        assert links['Working link'] == 'third.xhtml#real'
        assert links['Original dead link label'] is None
        assert links['Read the second chapter'] == 'second.xhtml#ebook-converter-missing-section'
    again = convert_book(output, root / 'partial again.epub')
    assert not again['cleanup'].get('missing_resources_handled')
    for format in ('azw3', 'kfx'):
        dest = root / ('partial input.' + format)
        convert_book(source, dest)
        if format == 'azw3':
            content = read_text(dest)
            assert b'[Illustration unavailable: Trend over time]' in content
            assert b'This section is missing from the source file.' in content
            assert b'Later text survives.' in content
        else:
            toc = inspect_kfx(dest)['toc']
            assert toc[0]['children'][0]['title'] == 'Second chapter'
            assert toc[-1]['title'] == 'Appendix'
    assert source.read_bytes() == original

    empty = root / 'all chapters missing.epub'
    with ZipFile(source) as before, ZipFile(empty, 'w') as after:
        for member in before.infolist():
            if member.filename not in {'EPUB/Text/first.xhtml', 'EPUB/Text/third.xhtml'}:
                after.writestr(member, before.read(member))
    missing = root / 'must not save.epub'
    try:
        convert_book(empty, missing)
    except ValueError as error:
        assert 'no readable source content' in str(error)
    else:
        raise AssertionError('A book of only placeholders should be rejected')
    assert not missing.exists()

def test_library_metadata(root):
    from sota_folio.convert.kfx.writer import _library_warnings

    expected = ('书名', '作者')
    assert not _library_warnings(expected, {'title':'书名', 'authors':['作者']})
    assert len(_library_warnings(expected, {'title':'<ABCD>', 'authors':['wrong']})) == 2
    assert len(_library_warnings(expected, {})) == 2
    assert not _library_warnings(('Title', 'A & B'), {'title':'Title','authors':['A','B']})
    plain = root / 'library.txt'
    plain.write_text('A chapter with readable words.', encoding='utf8')
    source = root / 'library.epub'
    convert_book(plain, source)
    book = root / 'encoded.epub'
    with ZipFile(source) as old, ZipFile(book, 'w') as new:
        for member in old.infolist():
            data = old.read(member)
            if member.filename.endswith('.opf'):
                pkg = ET.fromstring(data)
                pkg.find('{*}metadata/{*}title').text = '<' + 'Microsoft Word - 《书名》 .doc'.encode('gb18030').hex() + '>'
                pkg.find('{*}metadata/{*}creator').text = '<' + '作者'.encode('utf-16').hex() + '>'
                data = ET.tostring(pkg, encoding='utf8')
            new.writestr(member, data)
    dest = root / 'encoded.kfx'
    report = convert_book(book, dest)
    assert not report['validation']['metadata_warnings'], report
    saved = inspect_kfx(dest)['metadata']
    assert saved['title'] == '书名' and saved['authors'] == ['作者'], saved


def test_portable_symbols(root):
    from sota_folio.pdf.converter import pdf_title
    from sota_folio.convert.epub.cleanup import list_glyph
    assert pdf_title('<'+ 'Microsoft Word - 《书名》 .doc'.encode('gb18030').hex()+'>', 'fallback') == '书名'
    assert pdf_title('<ABC>', 'fallback') == 'fallback'
    assert list_glyph('symbol', '\uf0b7') == '•'
    assert list_glyph('symbol', '\uf0a7') is None
    source = root / 'Symbols.txt'
    source.write_text('\uf0b7 Item one\n\nSearchable text \uf8ef and \U000f0002 survives.', encoding='utf8')
    for ext in ('epub', 'kfx', 'azw3'):
        dest = source.with_suffix('.'+ext)
        report = convert_book(source, dest)
        assert report['cleanup']['unresolved_symbols'] >= 2, report
        assert report['cleanup']['portable_bullets'] >= 1
        assert any('U+F8EF' in msg for msg in report['warnings'])
        assert dest.is_file()


def test_kfx_image_optimization(root):
    from sota_folio.convert.kfx.images import compress_kfx_images

    original_art = root / 'large uncompressed image.png'
    Image.new('RGB', (240, 240), 'navy').save(original_art, compress_level=0)
    source = root / 'KFX image test.html'
    source.write_text('<h1>Chapter</h1><p>Searchable text.</p>'
                      '<img src="large%20uncompressed%20image.png" alt="Square"/>', encoding='utf-8')
    epub = root / 'KFX image test.epub'
    book = root / 'Original image book.kfx'
    output = root / 'Smaller image book.kfx'
    convert_book(source, epub)
    unoptimized = root / 'Unoptimized PNG.epub'
    with ZipFile(epub) as before, ZipFile(unoptimized, 'w') as after:
        for member in before.infolist():
            data = original_art.read_bytes() if member.filename.lower().endswith('.png') else before.read(member)
            after.writestr(member, data)
    convert_book(unoptimized, book, {'optimize_images': False})
    before = book.read_bytes()
    report = compress_kfx_images(book, output)
    assert report['optimized_images'] == 1 and report['jpeg_images'] == 0
    assert report['output_bytes'] < report['original_bytes']
    assert output.stat().st_size == report['output_bytes']
    assert book.read_bytes() == before
    for key in ('spine', 'toc'):
        assert inspect_kfx(book)[key] == inspect_kfx(output)[key]
    from sota_folio.convert.kfx.images import _container, RAW_MEDIA, _grayscale_image
    from sota_folio.convert.kfx.equations import candidates, replacement
    alpha = BytesIO()
    Image.new("RGBA", (18, 20), (25, 150, 230, 77)).save(alpha, "PNG")
    mono = Image.open(BytesIO(_grayscale_image(alpha.getvalue())))
    assert mono.mode == "LA" and mono.getchannel("A").getextrema() == (77, 77)
    def media(path):
        data = path.read_bytes()
        for e in _container(data)[2]:
            if e.kind == RAW_MEDIA:
                im = Image.open(BytesIO(data[e.start+21:e.start+e.length]))
                im.load()
                yield im.size, im.mode
    default = root / "Default grayscale.kfx"
    noise = Image.effect_noise((800, 900), 36)
    Image.merge("RGB", (noise, noise, Image.new("L", noise.size, 255))).save(root / "blue.png")
    page = root / "Blue.html"
    page.write_text('<h1>Chapter</h1><p>Artwork.</p><img src="blue.png"/>', encoding="utf8")
    result = convert_book(page, default)
    assert result["validation"]["image_optimization"]["grayscale_images"] == 1
    assert (noise.size, "L") in media(default)
    color = root / "Color.kfx"
    convert_book(page, color, {"kfx_grayscale": False})
    assert default.stat().st_size < color.stat().st_size
    assert any(size == noise.size and mode in ("RGB", "P") for size, mode in media(color)), list(media(color))
    gray = root / "Grayscale.kfx"
    summary = compress_kfx_images(book, gray, grayscale=True)
    assert summary["grayscale_images"] and gray.stat().st_size < len(before)
    assert all(mode in ("L", "LA") for size, mode in media(gray))
    assert [size for size, mode in media(book)] == [size for size, mode in media(gray)]
    assert inspect_kfx(book)["toc"] == inspect_kfx(gray)["toc"]
    direct = root / "Direct grayscale.kfx"
    convert_book(unoptimized, direct, {"optimize_images":False, "kfx_grayscale":True})
    assert all(mode in ("L", "LA") for size, mode in media(direct))
    with ZipFile(unoptimized) as z:
        key = next(k for k, path in candidates(z) if path.endswith(".png"))
    math = '<math display="block"><mfrac><mn>1</mn><mn>2</mn></mfrac></math>'
    digest = hashlib.sha256(unoptimized.read_bytes()).digest()
    result = convert_book(unoptimized, root / "Math.kfx", {"equation_review":(digest, {key:math})})
    assert result["validation"]["navigation"]["source_mathml_display"] == 1, result
    assert not result["validation"]["navigation"]["issues"]
    assert replacement("x < y").text == "x < y"
    for invalid in ("<script/>", "<math><mfrac><mn>3</mn></mfrac></math>"):
        try:
            replacement(invalid)
        except ValueError:
            continue
        raise AssertionError("Unsafe or incomplete math accepted")
    assert book.read_bytes() == before
    from sota_folio.convert.kfx.ink import compress_drawing
    drawing = Image.new("L", (800, 860), 255)
    pen = ImageDraw.Draw(drawing)
    for x in range(8, 780, 13):
        pen.line((x, 20, x+12, 840), fill=x % 210, width=2)
    pen.line((30, 5, 750, 5), fill=229)
    artwork = root / "ink.jpg"
    drawing.save(artwork, quality=99)
    reduced = compress_drawing(artwork.read_bytes())
    assert reduced and len(reduced) < artwork.stat().st_size
    with Image.open(BytesIO(reduced)) as result:
        assert result.size == drawing.size and result.convert("L").getpixel((55, 5)) < 255
    for protected in (Image.new("RGB", drawing.size, "orange"), Image.linear_gradient("L")):
        stream = BytesIO()
        protected.save(stream, "JPEG")
        assert compress_drawing(stream.getvalue()) is None
    html = root / "Illustrations.html"
    html.write_text('<h1>Chapter</h1><p>Text with a drawing.</p><img src="ink.jpg" alt="Lines"/>', encoding="utf8")
    baseline = root / "Lines.kfx"
    convert_book(html, baseline)
    direct_ink = root / "Direct ink.kfx"
    data = convert_book(html, direct_ink, {"kfx_adaptive_ink":True})
    assert data["validation"]["image_optimization"]["ink_images"] == 1, data
    compact = root / "Ink.kfx"
    assert compress_kfx_images(baseline, compact, adaptive_ink=True)["ink_images"] == 1
    assert compact.stat().st_size < baseline.stat().st_size
    assert [size for size, mode in media(baseline)] == [size for size, mode in media(compact)]
    assert inspect_kfx(baseline)["metadata"] == inspect_kfx(compact)["metadata"]
    unchanged = root / "Already optimized.kfx"
    assert compress_kfx_images(compact, unchanged, adaptive_ink=True)["skipped"]
    assert not unchanged.exists()
    unknown = root / 'Unknown KFX.kfx'
    unknown.write_bytes(b'Something else')
    refused = root / 'No unknown copy.kfx'
    assert compress_kfx_images(unknown, refused)['skipped']
    assert not refused.exists()

def main():
 with TemporaryDirectory() as temp:
  root = Path(temp)
  test_markdown_figure_and_quote(root)
  test_word_content_controls(root)
  test_word_note_separators(root)
  test_epub_recovery(root)
  test_cover_repair(root)
  test_missing_resource_tolerance(root)
  test_library_metadata(root)
  test_portable_symbols(root)
  test_kfx_image_optimization(root)
  test_unencrypted_kfx_output(root)
 with TemporaryDirectory() as temp:
  root=Path(temp);image=root/'diagram.png';im=Image.new('RGB',(240,160),'white');draw=ImageDraw.Draw(im);draw.line((20,130,220,130),fill='black',width=2);draw.line((20,130,20,10),fill='black',width=2);draw.text((30,20),'Figure 1: axes, labels, x = y + 2',fill='black');im.save(image)
  png=image.read_bytes();digest=hashlib.sha256(im.tobytes()).hexdigest()
  html=root/'book.html';html.write_text('''<html><head><title>Document 01</title><meta name="author" content="Test Author"><style>@font-face{font-family:Fake;src:url(fake.ttf)} p{font-family:Fake;font-size:18px;line-height:2}.em{font:bold 12px Fake}</style></head><body><h1 id="one">Chapter One</h1><p>This is a deliberately broken sentence that should continue</p><p>naturally into its next fragment without a forced paragraph break.</p><div class="advertisement"><img src="https://ads.example.invalid/banner.png" alt="Advertisement">Buy now</div><figure><img src="diagram.png" alt="Real diagram with labelled axes"><figcaption>Real illustration caption</figcaption></figure><table><tr><th>Item</th><th>Value</th></tr><tr><td>A</td><td>42</td></tr></table><h2 id="two">Second section</h2><p>Equation x<sup>2</sup> + y<sub>1</sub> = 4.</p><p><a href="#one">Back to first section</a> and <a href="https://example.org/research">real research link</a></p><p><a rel="sponsored" href="https://ads.example.org">Sponsor link text</a></p></body></html>''',encoding='utf-8')
  epub=root/'clean.epub';report=convert_book(html,epub)
  assert report['cleanup']['promotional_blocks_removed']>=1
  assert report['cleanup']['paragraphs_joined']>=1
  assert report['cleanup']['promotional_links_removed']==1
  assert validate_epub(epub)['status']=='passed'
  with ZipFile(epub) as z:
   body=ET.fromstring(z.read('OEBPS/book.xhtml'));opf=ET.fromstring(z.read('OEBPS/content.opf'))
   assert opf.findtext('.//{*}creator')=='Test Author'
   assert 'Buy now' not in ''.join(body.itertext())
   assert len(body.findall('.//{*}table'))==1 and len(body.findall('.//{*}img'))==1
   assert body.findall('.//{*}sup') and body.findall('.//{*}sub')
   styles=''.join(n.text or '' for n in body.findall('.//{*}style'))
   assert 'font-family' not in styles and 'font-size' not in styles and 'line-height' not in styles and '@font-face' not in styles
   assert 'font-weight:bold' in styles
   data=z.read('OEBPS/'+body.find('.//{*}img').get('src'))
   with Image.open(BytesIO(data)) as final:assert hashlib.sha256(final.convert('RGB').tobytes()).hexdigest()==digest
  azw=root/'clean.azw3';convert_book(epub,azw);assert b'Chapter One' in read_text(azw)
  exported=root/'portable.html';convert_book(epub,exported)
  page=exported.read_text(encoding='utf-8');assert 'data:image/png;base64,' in page and '42' in page and 'Chapter One' in page
  md=root/'portable.md';md_report=convert_book(epub,md);value=md.read_text(encoding='utf-8');assert '| A | 42 |' in value
  assert 'x<sup' in value and value.count(' + y')==1,value
  assert Path(md_report['assets_folder']).is_dir() and list(Path(md_report['assets_folder']).glob('*.png'))
  back=root/'markdown.epub';convert_book(md,back)
  assert validate_epub(back)['status']=='passed'
  with ZipFile(back) as z:assert ET.fromstring(z.read('OEBPS/content.opf')).findtext('.//{*}creator')=='Test Author'
  text=root/'wrapped.txt';text.write_text('Chapter 1 Beginnings\n\nThis hard-wrapped paragraph continues indepen-\ndently across lines.\n\nA separate paragraph.\n',encoding='utf-8');convert_book(text,root/'text.epub')
  with ZipFile(root/'text.epub') as z:
   doc=ET.fromstring(z.read('OEBPS/book.xhtml'));assert 'independently' in ''.join(doc.itertext());assert doc.findall('.//{*}h1');assert ET.fromstring(z.read('OEBPS/content.opf')).findtext('.//{*}creator')=='Unknown'
  # A real DOCX package: heading, emphasis, hyperlink, inline picture and table.
  docx=root/'book.docx'
  with ZipFile(docx,'w') as z:
   z.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
   z.writestr('_rels/.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
   z.writestr('docProps/core.xml','<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Word sample</dc:title><dc:creator>Word Author</dc:creator></cp:coreProperties>')
   z.writestr('word/styles.xml','<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:style w:styleId="Heading1"><w:name w:val="heading 1"/></w:style></w:styles>')
   z.writestr('word/_rels/document.xml.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="image" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/diagram.png"/><Relationship Id="link" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://example.org/research" TargetMode="External"/></Relationships>')
   z.writestr('word/media/diagram.png',png)
   z.writestr('word/document.xml','''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><w:body><w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Word chapter</w:t></w:r></w:p><w:p><w:r><w:rPr><w:b/></w:rPr><w:t>Bold meaning</w:t></w:r><w:r><w:t xml:space="preserve"> and normal text.</w:t></w:r><w:hyperlink r:id="link"><w:r><w:t>Research</w:t></w:r></w:hyperlink></w:p><w:p><w:r><w:drawing><a:graphic><a:graphicData><a:blip r:embed="image"/></a:graphicData></a:graphic></w:drawing></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Item</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>42</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>''')
  word=root/'word.epub';convert_book(docx,word)
  with ZipFile(word) as z:
   tree=ET.fromstring(z.read('OEBPS/book.xhtml'));assert tree.findall('.//{*}h1') and tree.findall('.//{*}strong') and tree.findall('.//{*}table') and tree.findall('.//{*}img')
   assert ET.fromstring(z.read('OEBPS/content.opf')).findtext('.//{*}creator')=='Word Author'
  wrapped=root/'wrapped.md';wrapped.write_text('# Chapter One\n\nThis word continues indepen-\ndently in Markdown.\n\n## Next\n',encoding='utf-8');convert_book(wrapped,root/'wrapped.epub')
  with ZipFile(root/'wrapped.epub') as z:assert b'independently' in z.read('OEBPS/book.xhtml')
  # Promotion-only chapter removal must also prune its navigation entry.
  promoted=root/'with-ad.epub'
  with ZipFile(epub) as old,ZipFile(promoted,'w') as new:
   for name in old.namelist():
    data=old.read(name)
    if name=='OEBPS/content.opf':
     pkg=ET.fromstring(data);ET.SubElement(pkg.find('{*}manifest'),'{http://www.idpf.org/2007/opf}item',{'id':'ad','href':'ad.xhtml','media-type':'application/xhtml+xml'});ET.SubElement(pkg.find('{*}spine'),'{http://www.idpf.org/2007/opf}itemref',{'idref':'ad'});data=ET.tostring(pkg)
    elif name=='OEBPS/nav.xhtml':
     nav=ET.fromstring(data);li=ET.SubElement(nav.find('.//{*}ol'),'{http://www.w3.org/1999/xhtml}li');ET.SubElement(li,'{http://www.w3.org/1999/xhtml}a',{'href':'ad.xhtml'}).text='Advertisement';data=ET.tostring(nav)
    new.writestr(name,data,compress_type=0 if name=='mimetype' else 8)
   new.writestr('OEBPS/ad.xhtml','<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ad</title></head><body><div class="advertisement">Advertisement</div></body></html>')
  clean_epub(promoted,root/'pruned.epub')
  with ZipFile(root/'pruned.epub') as z:
   assert 'OEBPS/ad.xhtml' not in z.namelist()
   assert b'ad.xhtml' not in z.read('OEBPS/nav.xhtml')
  # Existing EPUBs often have ../ and percent-escaped resource paths.
  nested=root/'nested.epub'
  with ZipFile(epub) as old,ZipFile(nested,'w') as new:
   for name in old.namelist():
    data=old.read(name)
    if name=='OEBPS/book.xhtml':
     name='OEBPS/text/book.xhtml';data=data.replace(b'src="assets/',b'src="../assets/')
    elif name=='OEBPS/content.opf':data=data.replace(b'href="book.xhtml"',b'href="text/book.xhtml"')
    elif name=='OEBPS/nav.xhtml':data=data.replace(b'href="book.xhtml',b'href="text/book.xhtml')
    new.writestr(name,data,compress_type=0 if name=='mimetype' else 8)
  validate_epub(nested)
  # Shared PDF route accepts the cleanup settings without losing author metadata.
  import pymupdf
  pdf=root/'simple.pdf';d=pymupdf.open();page=d.new_page();page.insert_text((72,100),'A simple PDF paragraph with searchable words.');d.set_metadata({'title':'PDF sample'});d.save(pdf);d.close()
  convert_book(pdf,root/'pdf.epub',{'reader_formatting':True,'join_broken_paragraphs':True,'ocr':'off','ocr_language':'en-US'})
  with ZipFile(root/'pdf.epub') as z:assert ET.fromstring(z.read('OEBPS/content.opf')).findtext('.//{*}creator')=='Unknown'
  assert not list(root.glob('.*.tmp')) and not list(root.glob('.export-*'))
  assert html.read_text(encoding='utf-8').startswith('<html>') and image.read_bytes()==png
 print('Document pipeline passed: DOCX/TXT/Markdown/HTML imports, minimal reader styling, paragraph repair, conservative promo removal, image pixels/tables/links/emphasis, metadata, and EPUB/AZW3/HTML/Markdown exports.')
if __name__=='__main__':main()






