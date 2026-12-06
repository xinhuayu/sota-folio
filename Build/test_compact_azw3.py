"""Check lossless text compression, image reuse, and inactive markup cleanup."""

from io import BytesIO
from zipfile import ZipFile
import random
import struct
import xml.etree.ElementTree as ET

from PIL import Image, ImageDraw

from sota_folio.convert.azw3._kf8.huffcdic import compress_records, HuffmanCodec
from sota_folio.convert.azw3._kf8.palmdoc import _compress, palmdoc_compress, palmdoc_decompress
from sota_folio.convert.azw3.writer import Chapters, ImageRecords


def decode_huffman(data, dictionaries):
    """Read literal HUFF/CDIC entries independently of the encoder."""
    huff = dictionaries[0]
    first, second = struct.unpack_from(">II", huff, 8)
    prefixes = struct.unpack_from(">256I", huff, first)
    bounds = struct.unpack_from(">64I", huff, second)
    phrases = []
    for record in dictionaries[1:]:
        total, width = struct.unpack_from(">II", record, 8)
        count = min(1 << width, total - len(phrases))
        for index in range(count):
            offset = 16 + struct.unpack_from(">H", record, 16 + index * 2)[0]
            size = struct.unpack_from(">H", record, offset)[0]
            assert size & 0x8000, "Expected a literal dictionary entry"
            phrases.append(record[offset + 2:offset + 2 + (size & 0x7fff)])
    output = bytearray()
    bit = 0
    while bit < len(data) * 8:
        start = bit // 8
        word = int.from_bytes(data[start:start + 5].ljust(5, b"\0"), "big")
        word = (word >> (8 - bit % 8)) & 0xffffffff
        prefix = prefixes[word >> 24]
        length = prefix & 31
        maximum = prefix >> 8
        if not prefix & 128:
            while (word >> (32 - length)) < bounds[(length - 1) * 2]:
                length += 1
            maximum = bounds[(length - 1) * 2 + 1]
        bit += length
        if bit > len(data) * 8:
            break
        output.extend(phrases[maximum - (word >> (32 - length))])
    return bytes(output)


def main():
    random_source = random.Random(7)
    samples = [
        b"", bytes(range(256)) * 16, b"a" * 4096,
        ("Equation x = 2 + 3. Diagram labels: alpha, beta, gamma. 中文正文。" * 70).encode(),
        b"0123456789 abcdefghij 01234567XX abcZZZZZZZ 0123456789 abcdefghij" * 60,
    ]
    samples.extend(random_source.randbytes(4096) for _ in range(8))
    saved = 0
    for data in samples:
        before = _compress(data, longest_match=False)
        after = palmdoc_compress(data)
        assert palmdoc_decompress(after) == data
        assert len(after) <= len(before)
        saved += len(before) - len(after)
    assert saved > 0, "The repeated-text regression did not exercise a better match"
    for original in samples:
        blocks = [original[index:index + 4096] for index in range(0, len(original), 4096)] or [b""]
        packed, dictionaries = compress_records(blocks)
        if not any(blocks):
            assert not dictionaries
        else:
            assert [decode_huffman(record, dictionaries) for record in packed] == blocks
            codec = HuffmanCodec(dictionaries)
            assert [codec.decompress(record) for record in packed] == blocks
            for block in blocks:
                assert decode_huffman(codec.compress(block), dictionaries) == block

    image = Image.new("RGBA", (200, 100), "white")
    draw = ImageDraw.Draw(image)
    draw.text((15, 15), "E = mc^2", fill="black")
    draw.line((10, 80, 190, 30), fill="black", width=1)
    buffer = BytesIO()
    image.save(buffer, "PNG", compress_level=0)
    png = buffer.getvalue()
    archive_data = BytesIO()
    with ZipFile(archive_data, "w") as archive:
        archive.writestr("equation.png", png)
        archive.writestr("diagram.png", png)
    archive_data.seek(0)
    with ZipFile(archive_data) as archive:
        records = ImageRecords(
            archive, {"equation.png": "image/png", "diagram.png": "image/png"}, True
        )
        assert records.embed("equation.png") == records.embed("diagram.png")
        assert len(records.records) == 1
        with Image.open(BytesIO(records.records[0])) as optimized:
            assert optimized.size == image.size
            assert optimized.convert("RGBA").tobytes() == image.tobytes()
        document = Chapters(archive, [], records)
        tree = ET.fromstring(
            '<html><head><script>unused()</script></head>'
            '<body onload="unused()"><p id="equation" onclick="unused()">'
            '<a href="https://example.org">x = 2 + 3</a>'
            '<img src="equation.png" alt="Equation diagram"/></p></body></html>'
        )
        document.clean(tree, "chapter.xhtml", [], set())
        assert tree.find("head/script") is None
        assert tree.find("body").get("onload") is None
        paragraph = tree.find("body/p")
        assert paragraph.get("onclick") is None
        assert paragraph.get("id") == "equation"
        assert paragraph.find("a").get("href") == "https://example.org"
        assert paragraph.find("img").get("alt") == "Equation diagram"
        assert "".join(paragraph.itertext()) == "x = 2 + 3"
    print("PalmDOC and native Huffman round trips, identical image pixels, and retained links passed.")


if __name__ == "__main__":
    main()
