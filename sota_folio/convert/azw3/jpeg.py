"""Create a KF8 copy with PNG and SVG images converted to JPEG."""

import base64
import html
import os
import re
import struct
import xml.etree.ElementTree as ET
from io import BytesIO
from pathlib import Path

import pymupdf
from PIL import Image

from sota_folio.convert.azw3._kf8.huffcdic import HuffmanCodec
from sota_folio.convert.azw3._kf8.palmdoc import palmdoc_compress, palmdoc_decompress
from sota_folio.convert.azw3._kf8.records import _to_base32
from sota_folio.convert.azw3.images import PALM_HEADER_SIZE, RECORD_ENTRY_SIZE, _read_record_table
from sota_folio.images import JPEG, PNG
from sota_folio.files import staged_book

NO_INDEX = 0xFFFFFFFF
SVG_TAG = rb"(?:[A-Za-z_][\w.-]*:)?svg"
SVG_START = re.compile(rb"(?:\s|\xef\xbb\xbf)*(?:<\?xml[^?]*\?>\s*)?<" + SVG_TAG + rb"(?=[\s>/])", re.I)
SVG_ELEMENT = re.compile(
    rb"<(?P<tag>" + SVG_TAG + rb")(?=[\s>/])(?:[^>]*?/>|[^>]*>.*?</(?P=tag)\s*>)", re.I | re.S
)
EMBED = re.compile(rb"kindle:embed:([0-9A-V]+)", re.I)
IMAGE_REFERENCE = re.compile(
    rb"kindle:(embed|flow):([0-9A-V]+)\?mime=image/(png|svg\+xml)(?![A-Za-z0-9+.-])", re.I
)
SVG_HREF = re.compile(rb"""(\b(?:xlink:)?href\s*=\s*)(["'])(.*?)\2""", re.I | re.S)
SVG_URL = re.compile(rb"""url\(\s*["']?([^)"']+)["']?\s*\)""", re.I)
RECORD_POINTERS = (
    *range(0x28, 0x54, 4), 0x70, 0x78, 0xC0, 0xC8, 0xD0,
    0xE0, 0xF4, 0xF8, 0xFC, 0x100, 0x104,
)


def _u32(data, offset):
    return struct.unpack_from(">I", data, offset)[0]


def _jpeg(image):
    rgba = image.convert("RGBA")
    rgb = Image.new("RGB", rgba.size, "white")
    rgb.paste(rgba, mask=rgba.getchannel("A"))
    options = {k: image.info[k] for k in ("icc_profile", "dpi") if k in image.info}
    with BytesIO() as output:
        # Full chroma resolution keeps colored labels and thin diagram lines legible.
        rgb.save(output, "JPEG", quality=90, subsampling=0, optimize=True, **options)
        return output.getvalue()


def _text_record(data, flags):
    end = len(data)
    for bit in range(1, flags.bit_length()):
        if not flags & (1 << bit):
            continue
        length = 0
        for byte in data[max(0, end - 4):end]:
            if byte & 0x80:
                length = 0
            length = (length << 7) | (byte & 0x7F)
        if not 0 < length <= end:
            raise ValueError("This AZW3 has an invalid text trailer.")
        end -= length
    trailer_start = end
    if flags & 1:
        if not end:
            raise ValueError("This AZW3 has an invalid text overlap.")
        end -= (data[end - 1] & 3) + 1
        if end < 0:
            raise ValueError("This AZW3 has an invalid text overlap.")
    return data[:end], data[end:trailer_start], data[trailer_start:]


def _flow_ranges(header, records, raw_size):
    count = _u32(header, 0xC4)
    if count <= 1:
        return [(0, raw_size)]
    index = _u32(header, 0xC0)
    if index >= len(records):
        raise ValueError("This AZW3 has a missing flow table.")
    entry = records[index]
    if not entry.startswith(b"FDST") or len(entry) < 12 + count * 8 or _u32(entry, 8) != count:
        raise ValueError("This AZW3 has an invalid flow table.")
    flows = list(struct.iter_unpack(">II", entry[12:12 + count * 8]))
    if any(start >= end or end > raw_size for start, end in flows):
        raise ValueError("This AZW3 has an invalid markup flow.")
    if flows[0][0] != 0 or any(a[1] != b[0] for a, b in zip(flows, flows[1:])):
        raise ValueError("This AZW3 has noncontiguous markup flows.")
    return flows


def _exth_integer_offset(header, wanted):
    start = 16 + _u32(header, 0x14)
    if header[start:start+4] != b"EXTH" or len(header) < start + 12:
        return None
    limit = min(len(header), start + _u32(header, start + 4))
    cursor = start + 12
    for _ in range(_u32(header, start + 8)):
        if cursor + 8 > limit:
            break
        code, length = struct.unpack_from(">II", header, cursor)
        if length < 8 or cursor + length > limit:
            break
        if code == wanted and length == 12:
            return cursor + 8
        cursor += length
    return None


def _resource_end(header, records, first, raw):
    if first == NO_INDEX:
        index = _u32(header, 0x50)
        if not 0 < index < len(records):
            raise ValueError("Cannot locate a place for rasterized SVG images.")
        return index, index
    referenced = max((int(match[1], 32) for match in EMBED.finditer(raw)), default=0)
    if first + referenced > len(records):
        raise ValueError("This AZW3 has an invalid embedded resource reference.")
    minimum = max(
        (i + 1 for i in range(first, len(records))
         if records[i].startswith((PNG, JPEG, b"GIF8", b"FONT")) or SVG_START.match(records[i])),
        default=first + referenced,
    )
    minimum = max(minimum, first + referenced)
    count_offset = _exth_integer_offset(header, 125)
    if count_offset is not None:
        end = first + _u32(header, count_offset)
        if minimum <= end <= len(records):
            return first, end
    end = next(
        (index for index in range(minimum, len(records))
         if records[index].startswith((b"FDST", b"FCIS", b"FLIS", b"INDX", b"DATP", b"\xe9\x8e\r\n"))),
        len(records),
    )
    return first, end


def _svg_jpeg(data, records, first_resource, cover_index):
    if re.search(rb"<!DOCTYPE|<!ENTITY|<foreignObject\b|@import", data, re.I):
        raise ValueError("An SVG uses features that cannot be rendered safely by this tool.")

    def image_href(match):
        uri = match[3].strip()
        if uri.startswith((b"#", b"data:image/")):
            return match[0]
        native = re.fullmatch(rb"kindle:embed:([0-9A-V]+)(?:\?mime=[^\s]+)?", uri, re.I)
        index = first_resource + int(native[1], 32) - 1 if native else NO_INDEX
        if not native and re.fullmatch(rb"(?:\.\./)?images/cover\.(?:jpe?g|png)", uri, re.I):
            tag_start = data.rfind(b"<", 0, match.start())
            tag_end = data.find(b">", match.end())
            tag = data[tag_start:tag_end] if tag_start >= 0 and tag_end >= 0 else b""
            if re.search(rb"""\b(?:role=["']doc-cover|id=["']coverimage)["']""", tag, re.I):
                index = cover_index
        if not first_resource <= index < len(records):
            raise ValueError("An SVG refers to an image outside this AZW3.")
        image = records[index]
        mime = b"jpeg" if image.startswith(JPEG) else b"png" if image.startswith(PNG) else None
        if mime is None:
            raise ValueError("An SVG contains an unsupported embedded image format.")
        return match[1] + match[2] + b"data:image/" + mime + b";base64," + base64.b64encode(image) + match[2]

    normalized = SVG_HREF.sub(image_href, data)
    if any(not m[1].strip().startswith((b"#", b"data:image/")) for m in SVG_URL.finditer(normalized)):
        raise ValueError("An SVG uses an external image or stylesheet.")
    prefix = re.search(rb"<([A-Za-z_][\w.-]*:)svg(?=[\s>/])", normalized, re.I)
    if prefix:
        normalized = re.sub(rb"(</?)" + re.escape(prefix[1]), rb"\1", normalized)
    opening = re.search(rb"<svg(?=[\s>/])[^>]*", normalized, re.I)
    if opening is None:
        raise ValueError("This AZW3 contains an invalid SVG image.")
    namespaces = b""
    if not re.search(rb"\bxmlns\s*=", opening[0]):
        namespaces += b' xmlns="http://www.w3.org/2000/svg"'
    if b"xlink:" in normalized and b"xmlns:xlink" not in normalized:
        namespaces += b' xmlns:xlink="http://www.w3.org/1999/xlink"'
    point = opening.start() + 4
    normalized = normalized[:point] + namespaces + normalized[point:]
    try:
        root = ET.fromstring(normalized)
        with pymupdf.open(stream=normalized, filetype="svg") as svg:
            page = svg[0]
            extent = max(page.rect.width, page.rect.height)
            if extent <= 0:
                raise ValueError("Empty SVG image.")
            scale = min(3, 2400 / extent)
            pixels = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=True)
            with Image.open(BytesIO(pixels.tobytes("png"))) as image:
                return _jpeg(image), root
    except (ET.ParseError, RuntimeError, OSError, ValueError) as error:
        raise ValueError("An SVG image could not be rendered.") from error


def _inline_image(root, uri):
    title = root.get("aria-label") or root.findtext("{*}title", default="")
    attributes = {"src": uri.decode("ascii"), "alt": title}
    for key in ("id", "aid", "class", "width", "height", "style"):
        if key in root.attrib:
            attributes[key] = root.attrib[key]
    markup = " ".join(f'{key}="{html.escape(value, quote=True)}"' for key, value in attributes.items())
    return f"<img {markup}/>".encode("utf-8")


def _edit_references(raw, png, svg, flows):
    """Keep markup byte counts stable so existing chapter indices stay valid."""
    edits = []
    for match in IMAGE_REFERENCE.finditer(raw):
        resource = int(match[2], 32)
        mode, mime = match[1].lower(), match[3].lower()
        if mode == b"embed" and mime == b"png" and resource in png:
            uri = match[0][:-3] + b"jpeg"
        elif mode == b"embed" and mime == b"svg+xml" and resource in svg:
            uri = match[0][:-7] + b"jpeg"
        elif mode == b"flow" and mime == b"svg+xml" and resource in flows:
            uri = flows[resource]
        else:
            raise ValueError("An image reference could not be matched to its AZW3 resource.")
        start, end = match.span()
        delta = len(uri) - (end - start)
        if delta <= 0:
            # Whitespace after a quote or at the end of a CSS url is syntactic.
            quote = raw[end:end+1]
            if quote in (b'"', b"'"):
                end += 1
                uri += quote
            elif quote != b")":
                raise ValueError("Unsupported SVG image reference.")
            uri += b" " * -delta
        else:
            assert delta == 1
            if raw[start-5:start] == b" url(":
                start -= 5
                uri = b"url(" + uri
            else:
                tag_end = raw.find(b">", end, end + 1024)
                space = None
                if tag_end >= 0:
                    closing = re.search(rb"\s+/?\Z", raw[end:tag_end])
                    if closing:
                        space = end + closing.start()
                    else:
                        after = re.match(
                            rb"(?:[ \t]*</(?:figure|div)>| [^<>\r\n]{0,100}</h[1-6]>)?\n",
                            raw[tag_end+1:tag_end+145], re.I
                        )
                        if after:
                            space = tag_end + after.end()
                if space is not None:
                    uri += raw[end:space]
                    end = space + 1
                elif match[2].startswith(b"0") and len(match[2]) > 1:
                    # The embed identifier is a base-32 integer. Leading zeros
                    # are optional, including in minified markup.
                    uri = b"kindle:embed:" + match[2][1:] + b"?mime=image/jpeg"
                else:
                    raise ValueError("This AZW3 leaves no room to update an image reference.")
        if len(uri) != end - start or (edits and start < edits[-1][1]):
            raise ValueError("This AZW3 contains overlapping image references.")
        edits.append((start,end,uri))
    return _apply_edits(raw, edits)


def _apply_edits(data, edits):
    result = bytearray(data)
    for start, end, replacement in edits:
        if len(replacement) != end - start:
            raise ValueError("A JPEG reference cannot fit its original AZW3 markup.")
        result[start:end] = replacement
    return bytes(result)


def _convert_markup(raw, ranges, records, header, first_resource):
    png = {}
    svg = {}
    converted = {}
    cover_offset = _exth_integer_offset(header, 201)
    cover_index = first_resource + _u32(header, cover_offset) if cover_offset is not None else NO_INDEX
    start = first_resource if first_resource != NO_INDEX else len(records)
    for i in range(start, len(records)):
        resource = i - first_resource + 1
        record = records[i]
        if record.startswith(PNG):
            with Image.open(BytesIO(record)) as image:
                if getattr(image, "is_animated", False):
                    raise ValueError("An animated PNG cannot be converted to a still JPEG without losing frames.")
                converted[i] = _jpeg(image)
            png[resource] = i
        elif SVG_START.match(record):
            converted[i], _ = _svg_jpeg(record, records, first_resource, cover_index)
            svg[resource] = i

    first, insert = first_resource, len(records)
    extra = []

    def add_svg(data):
        nonlocal first, insert
        if not extra:
            first, insert = _resource_end(header, records, first_resource, raw)
        jpg, root = _svg_jpeg(data, records, first_resource, cover_index)
        resource = insert - first + len(extra) + 1
        extra.append(jpg)
        return f"kindle:embed:{_to_base32(resource)}?mime=image/jpeg".encode(), root

    rewritten_flows = {}
    edits = []
    for index,(a,b) in enumerate(ranges[1:],1):
        if SVG_START.match(raw[a:b]):
            rewritten_flows[index], _ = add_svg(raw[a:b])
            # Keep all FDST byte ranges. The converted image is now an embed.
            edits.append((a,b,b"/* */".ljust(b-a)))
    raw = _apply_edits(raw, edits)
    edits = []
    for match in SVG_ELEMENT.finditer(raw):
        uri, root = add_svg(match[0])
        edits.append((*match.span(), _inline_image(root, uri).ljust(len(match[0]))))
    raw = _edit_references(_apply_edits(raw, edits), png, svg, rewritten_flows)
    if re.search(
        rb"<" + SVG_TAG + rb"(?=[\s>/])|kindle:(?:flow|embed):[0-9A-V]+\?mime=image/(?:png|svg\+xml)",
        raw, re.I
    ):
        raise ValueError("This AZW3 uses an image layout that could not be fully converted.")
    return raw, converted, extra, first, insert


def _insert_records(table, records, header, extra, first, insert):
    if not extra:
        return table, records
    count = len(extra)
    if len(records) + count > 65535:
        raise ValueError("This AZW3 has too many records for the JPEG copy.")
    for field in RECORD_POINTERS:
        value = _u32(header, field)
        if insert <= value < len(records) and not (field == 0x50 and value == insert):
            struct.pack_into(">I", header, field, value + count)
    struct.pack_into(">I", header, 0x6C, first)
    offset = _exth_integer_offset(header, 125)
    if offset is not None:
        struct.pack_into(">I", header, offset, insert - first + count)
    records[0] = bytes(header)

    entries = PALM_HEADER_SIZE + RECORD_ENTRY_SIZE * len(records)
    at = PALM_HEADER_SIZE + RECORD_ENTRY_SIZE * insert
    max_uid = max(
        int.from_bytes(table[i+5:i+8], "big")
        for i in range(PALM_HEADER_SIZE, entries, RECORD_ENTRY_SIZE)
    )
    if max_uid + count >= 0xFFFFFF:
        raise ValueError("This AZW3 has no free record identifiers.")
    added = b"".join(b"\0" * 5 + (max_uid + n + 1).to_bytes(3,"big") for n in range(count))
    table[at:at] = added
    struct.pack_into(">H", table, 76, len(records) + count)
    struct.pack_into(">I", table, 68, max(_u32(table, 68), max_uid + count + 1))
    records[insert:insert] = extra
    return table, records


def _exact_output_path(path):
    resolved = path.parent.resolve() / path.name
    if os.name != "nt" or str(resolved).startswith("\\\\?\\"):
        return resolved
    # Preserve the original basename even when the new folder makes the path
    # longer than the legacy Win32 path limit.
    if resolved.drive.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + str(resolved)[2:])
    return Path("\\\\?\\" + str(resolved))


def jpeg_compatible_azw3(source, destination, *, only_smaller=False):
    """Save a separate JPEG-compatible book, optionally only when smaller."""
    if source.suffix.lower() != ".azw3" or destination.suffix.lower() != ".azw3":
        raise ValueError("Choose an AZW3 book and an AZW3 output filename.")
    if only_smaller and source.resolve().parent == destination.parent.resolve():
        raise ValueError("Choose a different folder to keep the source book.")
    if not only_smaller and source.resolve() == destination.resolve():
        raise ValueError("Choose a different output filename to preserve the original.")
    warnings = []
    with source.open("rb") as book:
        size = book.seek(0, 2)
        book.seek(0)
        table, boundaries, first_resource = _read_record_table(book, size)
        book.seek(boundaries[0])
        records = [book.read(b-a) for a,b in zip(boundaries, boundaries[1:])]
    if any(len(r) != b-a for r,a,b in zip(records,boundaries,boundaries[1:])):
        raise ValueError("The AZW3 changed while it was being read.")
    header = bytearray(records[0])
    if len(header) < 0x108:
        raise ValueError("This book has an unsupported KF8 header.")
    compression = struct.unpack_from(">H", header)[0]
    if compression not in (1, 2, 0x4448):
        raise ValueError("This AZW3 uses an unsupported text compression type.")
    count = struct.unpack_from(">H", header, 8)[0]
    if not 0 < count < len(records):
        raise ValueError("This AZW3 has an invalid text record count.")
    flags = struct.unpack_from(">H", header, 0xF2)[0]
    parts = [_text_record(r, flags) for r in records[1:count+1]]
    if compression == 0x4448:
        first_dictionary, dictionary_count = struct.unpack_from(">II", header, 0x70)
        if (first_dictionary <= count or dictionary_count < 2
                or first_dictionary + dictionary_count > len(records)):
            raise ValueError("This AZW3 has an invalid Huffman dictionary.")
        codec = HuffmanCodec(records[first_dictionary:first_dictionary + dictionary_count])
        decode, encode = codec.decompress, codec.compress
    else:
        decode = palmdoc_decompress if compression == 2 else bytes
        encode = palmdoc_compress if compression == 2 else bytes
    decoded = [decode(part[0]) for part in parts]
    raw = b"".join(decoded)
    ranges = _flow_ranges(header, records, len(raw))
    updated, jpeg_records, extra, first, insert = _convert_markup(raw, ranges, records, header, first_resource)

    start = 0
    for i, (old, (_, overlap, trailer)) in enumerate(zip(decoded, parts), 1):
        original_overlap = overlap
        end = start + len(old)
        chunk = updated[start:end]
        if flags & 1 and updated[end:end+3] != raw[end:end+3]:
            continuation = re.match(rb"[\x80-\xbf]{0,3}", updated[end:end+3])[0]
            overlap = continuation + bytes([(overlap[-1] & 0xFC) | len(continuation)])
        if chunk != old or overlap != original_overlap:
            records[i] = encode(chunk) + overlap + trailer
        start = end
    for i, image in jpeg_records.items():
        records[i] = image
    table, records = _insert_records(table, records, header, extra, first, insert)
    offset = len(table)
    for i, record in enumerate(records):
        struct.pack_into(">I", table, PALM_HEADER_SIZE+i*RECORD_ENTRY_SIZE, offset)
        offset += len(record)
    report = {
        "output": str(destination), "output_bytes": offset, "original_bytes": size,
        "jpeg_images": len(jpeg_records) + len(extra), "warnings": warnings,
    }
    if only_smaller and offset >= size:
        report["skipped"] = "The JPEG copy would be the same size." if offset == size else (
            "The JPEG copy would be larger."
        )
        return report
    target = _exact_output_path(destination) if only_smaller else destination
    try:
        with staged_book(target, False, warnings) as staged:
            with staged.open("wb") as output:
                output.write(table)
                output.writelines(records)
    except FileExistsError:
        if not only_smaller:
            raise
        report["skipped"] = "The output folder already contains this filename."
    return report
