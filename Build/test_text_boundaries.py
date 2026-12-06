"""Regression for Kindle's fixed 4096-byte text-position grid."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import struct
import sota_folio.convert.azw3.writer as converter
from sota_folio.convert.azw3._kf8.palmdoc import palmdoc_decompress
from Build.test_compact_azw3 import decode_huffman


def main():
    prefix = b'<html><head><title>Boundary</title></head><body aid="0000">'
    suffix = b'</body></html>'
    fragment = ('a' * 4095 + '\u754c\u00e9\U0001f600' + 'Multibyte: \u754c\u00e9\U0001f600. ' * 1700).encode('utf-8')
    skeleton = prefix + suffix
    text = skeleton + fragment
    chunk = converter.Chunk(0, len(skeleton), len(prefix), len(skeleton), len(fragment))
    images = SimpleNamespace(records=[], cover=-1, thumbnail=-1)
    native_compress = converter.compress_records
    with TemporaryDirectory() as directory:
        for use_huff in (False, True):
            target = Path(directory) / 'boundary.azw3'
            encoder = native_compress if use_huff else lambda records: ([], [])
            with patch.object(converter, 'compress_records', encoder):
                converter.write_kf8(target, text, [chunk], [], [], images, 'Boundary', '', 'en', text_compression='compact' if use_huff else 'palmdoc')
            data = target.read_bytes()
            count = struct.unpack_from('>H', data, 76)[0]
            offsets = [struct.unpack_from('>I', data, 78 + i * 8)[0] for i in range(count)] + [len(data)]
            records = [data[a:b] for a, b in zip(offsets, offsets[1:])]
            header = records[0]
            compression = struct.unpack_from('>H', header, 0)[0]
            text_count = struct.unpack_from('>H', header, 8)[0]
            decoder = palmdoc_decompress
            if use_huff:
                assert compression == 0x4448
                first, size = struct.unpack_from('>II', header, 0x70)
                dictionaries = records[first:first + size]
                decoder = lambda value: decode_huffman(value, dictionaries)
            else:
                assert compression == 2
            decoded = []
            for i, record in enumerate(records[1:1 + text_count]):
                overlap_size = record[-1] & 3
                trailer_size = overlap_size + 1
                block = decoder(record[:-trailer_size])
                assert len(block) == min(4096, len(text) - i * 4096)
                assert block == text[i * 4096:(i + 1) * 4096]
                overlap = record[-trailer_size:-1]
                assert overlap == text[(i + 1) * 4096:(i + 1) * 4096 + overlap_size]
                visible = block + overlap
                start = 0
                while start < len(visible) and visible[start] & 0xc0 == 0x80:
                    start += 1
                visible[start:].decode('utf-8')
                decoded.append(block)
            assert b''.join(decoded) == text
    print('Fixed text grid and UTF-8 overlap passed in PalmDOC and HUFF/CDIC files.')


if __name__ == '__main__':
    main()
