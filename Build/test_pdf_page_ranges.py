from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from io import BytesIO
import hashlib
import struct
import pymupdf
from PIL import Image
from sota_folio.pdf.converter import convert, validate_pdf_page_range
from sota_folio.convert.azw3._kf8.palmdoc import palmdoc_decompress


def main():
    assert validate_pdf_page_range(4, '', '') == (1, 4)
    assert validate_pdf_page_range(4, '2', '') == (2, 4)
    assert validate_pdf_page_range(4, '', '3') == (1, 3)
    for start, end in [('0', ''), ('-1', ''), ('2.5', ''), ('abc', ''), ('3', '2'), ('', '5')]:
        try:
            validate_pdf_page_range(4, start, end)
        except ValueError:
            pass
        else:
            raise AssertionError((start, end))
    with TemporaryDirectory() as temporary:
        folder = Path(temporary)
        source = folder / 'range.pdf'
        markers = ['ALPHAFIRST', 'BETASECOND', 'GAMMATHIRD', 'DELTAFOURTH']
        with pymupdf.open() as doc:
            for i, marker in enumerate(markers):
                page = doc.new_page()
                page.insert_text((55, 200), marker + ' A distinct paragraph of readable body text for this selected page.', fontsize=12)
                page.draw_rect(pymupdf.Rect(60, 300, 180, 400), color=(i / 4, 0, 0), fill=(i / 4, 0.5, 0.2))
            doc.save(source)
        original_hash = hashlib.sha256(source.read_bytes()).digest()
        for extension in ('.epub', '.azw3'):
            for label, bounds, expected in [('middle', (2, 3), [1, 2]), ('single', (2, 2), [1]), ('first', (None, 2), [0, 1]), ('last', (3, None), [2, 3]), ('all', (None, None), [0, 1, 2, 3])]:
                output = folder / (label + extension)
                cfg = {'ocr': 'off', 'ocr_language': 'en', 'start_page': bounds[0], 'end_page': bounds[1]}
                report = convert(source, output, cfg)
                if extension == '.epub':
                    with ZipFile(output) as archive:
                        text = b' '.join(archive.read(n) for n in archive.namelist() if n.endswith('.xhtml'))
                        actual_cover = Image.open(BytesIO(archive.read('OEBPS/cover.png'))).convert('RGB')
                        with pymupdf.open(source) as doc:
                            page = doc[expected[0]]
                            scale = min(2.5, 1000 / max(page.rect.width, page.rect.height))
                            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale))
                            expected_cover = Image.open(BytesIO(pix.tobytes('png'))).convert('RGB')
                            assert actual_cover.size == expected_cover.size
                            assert actual_cover.tobytes() == expected_cover.tobytes()
                else:
                    data = output.read_bytes()
                    count = struct.unpack_from('>H', data, 76)[0]
                    offsets = [struct.unpack_from('>I', data, 78 + i * 8)[0] for i in range(count)] + [len(data)]
                    header = data[offsets[0]:offsets[1]]
                    assert struct.unpack_from('>H', header, 0)[0] == 2
                    ntext = struct.unpack_from('>H', header, 8)[0]
                    text = b''
                    for i in range(1, ntext + 1):
                        record = data[offsets[i]:offsets[i + 1]]
                        text += palmdoc_decompress(record[:-(1 + (record[-1] & 3))])
                for i, marker in enumerate(markers):
                    assert (marker.encode() in text) == (i in expected), (label, extension, marker)
                assert report['start_page'] == expected[0] + 1
                assert report['end_page'] == expected[-1] + 1
        for bounds in [(0, 2), (3, 2), (1, 5)]:
            for extension in ('.epub', '.azw3'):
                output = folder / ('invalid' + extension)
                try:
                    convert(source, output, {'start_page': bounds[0], 'end_page': bounds[1], 'ocr': 'off'})
                except ValueError:
                    pass
                else:
                    raise AssertionError(bounds)
                assert not output.exists()
        assert not list(folder.glob('.azw3-*'))
        assert hashlib.sha256(source.read_bytes()).digest() == original_hash
    print('PDF page ranges passed for EPUB and AZW3: inclusive, single, open ends, full book, invalid ranges, cleanup and original preservation.')


if __name__ == '__main__':
    main()
