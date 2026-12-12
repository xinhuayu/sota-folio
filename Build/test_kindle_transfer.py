from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
from tempfile import TemporaryDirectory
from unittest.mock import patch
from PIL import Image

from sota_folio.convert.kfx.writer import _run, write_kfx
from sota_folio.kindle.transfer import copy_to_folder, copy_to_kindle


def make_covered_kfx(root):
    epub = root / 'Cover source.epub'
    native = root / 'Library cover.kfx'
    with ZipFile(epub, 'w') as archive, BytesIO() as cover:
        image = Image.new('RGBA', (720, 1080), (32, 64, 128, 255))
        image.paste((0, 0, 0, 0), (0, 0, 80, 80))
        image.save(cover, 'PNG')
        archive.writestr('mimetype', 'application/epub+zip')
        archive.writestr('META-INF/container.xml',
                         '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
                         '<rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/>'
                         '</rootfiles></container>')
        archive.writestr('book.opf', '''<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="book-id">
          <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
           <dc:title>Library cover test</dc:title><dc:creator>Test Author</dc:creator>
           <dc:identifier id="book-id">urn:uuid:95403b0a-a8bd-4983-a668-6808849f441b</dc:identifier>
           <dc:language>en</dc:language>
          </metadata>
          <manifest><item id="cover" href="cover.png" media-type="image/png" properties="cover-image"/>
           <item id="body" href="body.xhtml" media-type="application/xhtml+xml"/>
          </manifest><spine><itemref idref="body"/></spine></package>''')
        archive.writestr('body.xhtml', '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Chapter</title></head>'
                         '<body><p>The body of the sample book.</p></body></html>')
        archive.writestr('cover.png', cover.getvalue())
    write_kfx(epub, native, root)
    return native


def check_cover_transfer(root, device, portable):
    source = make_covered_kfx(root)
    source_bytes = source.read_bytes()
    # The filename must come from the Kindle metadata, not the chosen upload name.
    fields = dict(line.split(':', 1) for line in _run('kfx-dump', '-f', 'metadata', source).splitlines() if ':' in line)
    cover_name = f"thumbnail_{fields['content_id'].strip()}_{fields['cde_content_type'].strip()}_portrait.jpg"
    index_dir = root / 'system' / 'Search Indexes'
    index_dir.mkdir(parents=True)
    index = index_dir / 'Index.db'
    index.write_bytes(b'original index bytes')
    target = root / 'system' / 'thumbnails' / cover_name

    with patch('sota_folio.kindle.transfer.discover_kindles', return_value=[device]):
        result = copy_to_kindle(source, device, name='Name chosen for USB.kfx')
        book = Path(result['kindle_copy'])
        assert result['kindle_verified'] and result['kindle_thumbnail'] == 'added'
        assert book.read_bytes() == source_bytes
        with Image.open(target) as thumb:
            assert thumb.mode == 'RGB' and thumb.format == 'JPEG'
            assert 0 < thumb.width <= 330 and 0 < thumb.height <= 500
            assert all(channel >= 240 for channel in thumb.getpixel((5, 5)))
            assert thumb.getpixel((thumb.width // 2, thumb.height // 2))[2] > 100

        original_jpeg = target.read_bytes()
        assert copy_to_kindle(source, device, name=book.name)['kindle_thumbnail'] == 'already present'
        target.write_bytes(b'previous thumbnail')
        repeated = copy_to_kindle(source, device, name=book.name)
        assert repeated['kindle_already_present'] and 'differs' in repeated['kindle_thumbnail_warning']
        assert target.read_bytes() == b'previous thumbnail'
        # Explicit replacement refreshes a stale cache only after verifying the book.
        from sota_folio.kindle.transfer import _copy_mounted_thumbnail
        with TemporaryDirectory() as tmp:
            thumb = Path(tmp) / target.name
            thumb.write_bytes(original_jpeg)
            backups = Path(tmp) / 'backups'
            assert _copy_mounted_thumbnail(thumb, book, sha256(source_bytes).hexdigest(), backups) == 'refreshed'
            assert target.read_bytes() == original_jpeg
            assert next(backups.rglob(target.name)).read_bytes() == b'previous thumbnail'

        with patch('sota_folio.kindle.transfer._copy_mounted_thumbnail', side_effect=OSError('cache write failed')):
            result = copy_to_kindle(source, device, name=book.name)
            assert result['kindle_verified'] and result['kindle_thumbnail_warning'] == 'cache write failed'
        assert book.read_bytes() == source.read_bytes() == source_bytes
        assert index.read_bytes() == b'original index bytes'

    def receive(request):
        jpeg = Path(request['thumbnail'])
        assert jpeg.name == cover_name and jpeg.is_file()
        assert request['thumbnail_book_sha256'] == sha256(source_bytes).hexdigest()
        return {'kindle_verified': True, 'kindle_thumbnail': 'added'}

    with patch('sota_folio.kindle.transfer.discover_kindles', return_value=[portable]), patch(
        'sota_folio.kindle.transfer._shell', side_effect=receive
    ) as transfer:
        assert copy_to_kindle(source, portable)['kindle_thumbnail'] == 'added'
        assert not Path(transfer.call_args.args[0]['thumbnail']).exists()


def main():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / 'Book.azw3'
        source.write_bytes(b'new book' * 100)
        docs = root / 'documents'
        docs.mkdir()
        target = docs / source.name
        target.write_bytes(b'original book')
        assert copy_to_folder(source, docs)['kindle_skipped']
        assert target.read_bytes() == b'original book'
        assert len(list(docs.iterdir())) == 1
        target.unlink()
        assert copy_to_folder(source, docs)['kindle_verified']
        assert copy_to_folder(source, docs)['kindle_already_present']
        device = dict(id='test', kind='folder', path=str(docs))
        epub = root / 'Book.epub'
        epub.write_bytes(b'epub test')
        with patch('sota_folio.kindle.transfer.discover_kindles', return_value=[device]):
            result = copy_to_kindle(epub, device)
            assert Path(result['kindle_copy']).parent == root / 'EPUB Books'
            assert Path(result['kindle_copy']).read_bytes() == epub.read_bytes()
            assert copy_to_kindle(epub, device)['kindle_already_present']
        native = root / 'New Kindle book.kfx'
        native.write_bytes(b'KFX test')
        with patch('sota_folio.kindle.transfer.discover_kindles', return_value=[device]):
            copied = copy_to_kindle(native, device)
            assert Path(copied['kindle_copy']) == docs / native.name
            assert Path(copied['kindle_copy']).read_bytes() == native.read_bytes()
            assert copied.get('kindle_thumbnail_warning') and not copied.get('kindle_thumbnail')
            assert copy_to_kindle(native, device)['kindle_already_present']
        portable = dict(id='mtp', kind='mtp', path='')
        with patch('sota_folio.kindle.transfer.discover_kindles', return_value=[portable]), patch(
            'sota_folio.kindle.transfer._shell', return_value={'kindle_verified': True}
        ) as native_transfer:
            assert copy_to_kindle(native, portable, name='Exact Name.kfx')['kindle_verified']
            sent = native_transfer.call_args.args[0]
            assert sent['action'] == 'copy' and sent['name'] == 'Exact Name.kfx'
        with patch('sota_folio.kindle.transfer.discover_kindles', return_value=[]):
            try:
                copy_to_kindle(source, device)
            except OSError:
                pass
            else:
                raise AssertionError('Disconnected device accepted')
        assert source.read_bytes() == b'new book' * 100
        check_cover_transfer(root, device, portable)
    print('Kindle transfer: copies verified, conflicts skipped without duplicates, EPUB routed, KFX covers verified, search index preserved.')


if __name__ == '__main__':
    main()

