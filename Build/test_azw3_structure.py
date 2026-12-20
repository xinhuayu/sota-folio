"""Check KF8 reading and navigation indexes using a small generated EPUB."""

from pathlib import Path
import struct
import tempfile
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from sota_folio.marks import KNOWN_SITES
from sota_folio.convert.azw3._kf8.palmdoc import palmdoc_decompress
from Build.test_compact_azw3 import decode_huffman
from sota_folio.convert.epub.watermarks import clean_epub_watermarks


def uint(data, offset):
    return struct.unpack_from(">I", data, offset)[0]


def variable_integer(data, offset):
    value = 0
    while True:
        byte = data[offset]
        offset += 1
        value = value * 128 + (byte & 127)
        if byte & 128:
            return value, offset


def index_entries(records, index):
    header, data = records[index:index + 2]
    assert header[:4] == data[:4] == b"INDX"
    assert uint(data, 12) == 1, "Missing INDX data-record marker"
    tag_offset = uint(header, 180)
    assert header[tag_offset:tag_offset + 4] == b"TAGX"
    tags = [
        tuple(header[pos:pos + 4])
        for pos in range(tag_offset + 12, tag_offset + uint(header, tag_offset + 4), 4)
    ]
    idxt = uint(data, 20)
    assert data[idxt:idxt + 4] == b"IDXT"
    entries = []
    for number in range(uint(data, 24)):
        offset = struct.unpack_from(">H", data, idxt + 4 + number * 2)[0]
        size = data[offset]
        label = data[offset + 1:offset + 1 + size]
        control = data[offset + 1 + size]
        offset += size + 2
        values = {}
        for tag, width, mask, end in tags:
            if end:
                continue
            shift = (mask & -mask).bit_length() - 1
            count = (control & mask) >> shift
            assert mask == 1 << shift or count != mask >> shift, "Unexpected variable-length index group"
            values[tag] = []
            for _ in range(count * width):
                value, offset = variable_integer(data, offset)
                values[tag].append(value)
        entries.append((label, values))
    return entries


def check_book(path):
    data = path.read_bytes()
    count = struct.unpack_from(">H", data, 76)[0]
    offsets = [uint(data, 78 + number * 8) for number in range(count)] + [len(data)]
    records = [data[start:end] for start, end in zip(offsets, offsets[1:])]
    header = records[0]
    exth = 16 + uint(header, 20)
    assert header[exth:exth + 4] == b"EXTH"
    position = exth + 12
    metadata = {}
    for _ in range(uint(header, exth + 8)):
        kind, length = struct.unpack_from(">II", header, position)
        metadata[kind] = header[position + 8:position + length]
        position += length
    assert metadata.get(501) == b"PDOC", "AZW3 output must default to a personal document"
    chunks = index_entries(records, uint(header, 0xF8))
    skeletons = index_entries(records, uint(header, 0xFC))
    navigation = index_entries(records, uint(header, 0xF4))
    guides = index_entries(records, uint(header, 0x104))
    assert len(chunks) == len(skeletons) == 4
    assert [values[4][0] for _, values in chunks] == list(range(4))
    text_count = struct.unpack_from(">H", header, 8)[0]
    compression = struct.unpack_from(">H", header, 0)[0]
    if compression == 0x4448:
        first_dictionary, count = struct.unpack_from(">II", header, 0x70)
        dictionaries = records[first_dictionary:first_dictionary + count]
        raw = b"".join(decode_huffman(record[:-1], dictionaries) for record in records[1:1 + text_count])
    else:
        assert compression == 2
        raw = b"".join(palmdoc_decompress(record[:-1]) for record in records[1:1 + text_count])
    raw = raw[:uint(header, 4)]
    documents = []
    for number, ((_, skeleton), (label, chunk)) in enumerate(zip(skeletons, chunks)):
        assert skeleton[1] == [1, 1]
        start, length, copy_start, copy_length = skeleton[6]
        assert (start, length) == (copy_start, copy_length)
        assert chunk[3] == [number]
        assert chunk[6][0] == 0
        insert = int(label) - start
        part = raw[start:start + length]
        fragment = raw[start + length:start + length + chunk[6][1]]
        complete = part[:insert] + fragment + part[insert:]
        ET.fromstring(complete)
        assert KNOWN_SITES[0].encode() not in complete.lower()
        documents.append(complete)
    assert b"First chapter text" in documents[0]
    assert b"</span>" in documents[0], "Empty non-void elements need explicit end tags"
    assert len(navigation) == 3
    assert navigation[2][1][21] == [1], "Nested navigation parent lost"
    assert navigation[1][1][22] == navigation[1][1][23] == [2]
    assert any(label == b"toc" and values[6] == [3, 0] for label, values in guides)


def main():
    with tempfile.TemporaryDirectory(prefix="ebook-structure-check-") as temporary:
        folder = Path(temporary)
        source = folder / "source.epub"
        output = folder / "cleaned.azw3"
        chapters = (
            '<p>First chapter text.</p><span id="page1"/><p>More body text.</p>',
            '<h1>Notes</h1><p id="notes">First note.</p>',
            '<p id="second">Second note.</p>',
        )
        with ZipFile(source, "w") as archive:
            archive.writestr("mimetype", "application/epub+zip")
            archive.writestr("META-INF/container.xml",
                            '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
            archive.writestr("book.opf", """<package><metadata><title>Structure test</title>
                <creator>Test author</creator><language>en</language></metadata><manifest>
                <item id="one" href="one.xhtml" media-type="application/xhtml+xml"/>
                <item id="notes" href="notes.xhtml" media-type="application/xhtml+xml"/>
                <item id="second" href="second.xhtml" media-type="application/xhtml+xml"/>
                <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
                </manifest><spine><itemref idref="one"/><itemref idref="notes"/>
                <itemref idref="second"/></spine></package>""")
            for name, body in zip(("one", "notes", "second"), chapters):
                archive.writestr(name + ".xhtml",
                    '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>' + name +
                    '</title></head><body>' + body +
                    f'<div><p>{KNOWN_SITES[0]}</p></div></body></html>')
            archive.writestr("nav.xhtml", """<html xmlns="http://www.w3.org/1999/xhtml"
                xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Contents</title></head>
                <body><nav epub:type="toc"><ol>
                <li><a href="one.xhtml">Chapter One</a></li>
                <li><a href="notes.xhtml#notes">Notes</a><ol>
                <li><a href="second.xhtml#second">Second note</a></li>
                </ol></li></ol></nav></body></html>""")
        report = clean_epub_watermarks(source, output)
        assert report["watermark_blocks"] == 3
        check_book(output)
        initial = output.read_bytes()
        assert struct.unpack_from(">H", initial, uint(initial, 78))[0] == 2
        repeated = folder / "repeated.epub"
        with ZipFile(source) as original, ZipFile(repeated, "w") as archive:
            for item in original.infolist():
                data = original.read(item)
                if item.filename == "one.xhtml":
                    data = data.replace(b"First chapter text.", b"First chapter text. " * 5000)
                archive.writestr(item, data)
        repeated_output = folder / "repeated.azw3"
        clean_epub_watermarks(repeated, repeated_output, text_compression="compact")
        check_book(repeated_output)
        data = repeated_output.read_bytes()
        header_start = uint(data, 78)
        assert struct.unpack_from(">H", data, header_start)[0] == 0x4448
        assert not list(folder.glob(".azw3-*.tmp"))
    print("AZW3 reading structure, chapter sequences, nested TOC, contents destination, and cleanup passed.")


if __name__ == "__main__":
    main()

