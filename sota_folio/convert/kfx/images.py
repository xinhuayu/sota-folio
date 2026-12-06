"""Optimize image payloads in standalone KFX files from the bundled writer."""

from collections import Counter
from hashlib import sha1
from io import BytesIO
from pathlib import Path
from statistics import median
from typing import NamedTuple
import re
import struct
import zlib

from PIL import Image, ImageChops, ImageStat, JpegImagePlugin

from sota_folio.images import JPEG, PNG, VISUAL_METADATA, optimize_image
from sota_folio.files import staged_book


ENTRY = struct.Struct("<IIQQ")
CONTAINER = b"CONT\x02\x00"
UNENCRYPTED_ENTITY = bytes.fromhex("454e5459010015000000e00100ead6039a20039b20")
WRITER_MARKER = b'{key:"kfxgen_application_version",value:"boko"}'
PAYLOAD_DIGEST = re.compile(rb'(?<=kfxgen_payload_sha1",value:")[a-f0-9]{40}')
RAW_MEDIA = 417


class UnsupportedKfx(ValueError):
    """The optimizer only handles standalone, unencrypted boko containers."""


class Entity(NamedTuple):
    identifier: int
    kind: int
    start: int
    length: int


def _var_uint(data, offset):
    value = 0
    for _ in range(8):
        byte = data[offset]
        offset += 1
        value = (value << 7) | (byte & 127)
        if byte & 128:
            return value, offset
    raise ValueError("Invalid KFX variable-length integer.")


def _integer_fields(data):
    if not data.startswith(b"\xe0\x01\x00\xea") or data[4] >> 4 != 13:
        raise ValueError("Invalid KFX container information.")
    length = data[4] & 15
    length, pos = _var_uint(data, 5) if length == 14 else (length, 5)
    if pos + length != len(data):
        raise ValueError("Invalid KFX container information length.")
    result = {}
    while pos < len(data):
        symbol, pos = _var_uint(data, pos)
        code, length = data[pos] >> 4, data[pos] & 15
        length, pos = _var_uint(data, pos + 1) if length == 14 else (length, pos + 1)
        if pos + length > len(data):
            raise ValueError("Truncated KFX container field.")
        if code == 2:
            result[symbol] = int.from_bytes(data[pos:pos + length], "big")
        pos += length
    return result


def _container(data):
    if len(data) < 18 or not data.startswith(CONTAINER):
        raise UnsupportedKfx("Choose a standalone KFX created by this converter.")
    header, metadata, size = struct.unpack_from("<III", data, 6)
    trailer_offset = metadata + size
    if not 18 <= metadata < trailer_offset < header <= len(data):
        raise ValueError("KFX container offsets are invalid.")
    trailer = data[trailer_offset:header]
    if WRITER_MARKER not in trailer:
        raise UnsupportedKfx("Image optimization is available for standalone KFX from the bundled writer.")
    try:
        fields = _integer_fields(data[metadata:trailer_offset])
    except IndexError:
        raise ValueError("KFX container information is truncated.") from None
    if fields.get(410) != 0 or fields.get(411) != 0:
        raise UnsupportedKfx("KFX uses encryption or unsupported container compression.")
    table, table_length = fields.get(413), fields.get(414)
    if table != 18 or not table_length or table_length % ENTRY.size or table + table_length > metadata:
        raise ValueError("KFX entity index is invalid.")
    digest = PAYLOAD_DIGEST.search(trailer)
    view = memoryview(data)
    if digest is None or digest[0] != sha1(view[header:]).hexdigest().encode("ascii"):
        raise ValueError("KFX payload checksum did not match.")
    entities = []
    position = 0
    for index in range(table, table + table_length, ENTRY.size):
        identifier, kind, offset, length = ENTRY.unpack_from(data, index)
        start = header + offset
        if offset != position or length < len(UNENCRYPTED_ENTITY) or start + length > len(data):
            raise ValueError("KFX entity sizes or offsets are invalid.")
        if view[start:start + len(UNENCRYPTED_ENTITY)] != UNENCRYPTED_ENTITY:
            raise UnsupportedKfx("KFX contains unsupported fragment compression or encryption.")
        entities.append(Entity(identifier, kind, start, length))
        position += length
    if header + position != len(data):
        raise ValueError("KFX contains unaccounted payload bytes.")
    return header, trailer_offset + digest.start(), entities


def _high_quality_jpeg(data):
    if len(data) < 60_000:
        return data
    with Image.open(BytesIO(data)) as source:
        if (source.mode not in {"L", "RGB"} or source.width * source.height > 20_000_000
                or not source.quantization or median(source.quantization[0]) >= 10
                or source.info.get("adobe_transform") == 0):
            return data
        options = {key: source.info[key] for key in ("icc_profile", "exif", "dpi", "comment")
                   if key in source.info}
        sampling = JpegImagePlugin.get_sampling(source)
        with BytesIO() as stream:
            source.save(stream, "JPEG", quality=92, subsampling=sampling, optimize=True,
                        progressive=bool(source.info.get("progressive")), **options)
            candidate = stream.getvalue()
        if len(candidate) >= len(data) * .86:
            return data
        with Image.open(BytesIO(candidate)) as decoded:
            if (decoded.size != source.size or decoded.mode != source.mode
                    or JpegImagePlugin.get_sampling(decoded) != sampling
                    or any(decoded.info.get(key) != source.info.get(key) for key in VISUAL_METADATA)):
                return data
            if max(ImageStat.Stat(ImageChops.difference(source, decoded)).rms) > 2.75:
                return data
            diff = ImageChops.difference(source.convert("L"), decoded.convert("L"))
            # Check local differences as well as the whole image, so a small
            # diagram label can't be obscured by low average error elsewhere.
            for top in range(0, source.height, 96):
                for left in range(0, source.width, 96):
                    tile = diff.crop((left, top, min(left + 96, source.width), min(top + 96, source.height)))
                    size = tile.width * tile.height
                    histogram = tile.histogram()
                    if (sum(histogram[19:]) > max(2, size * .004)
                            or sum(value * value * count for value, count in enumerate(histogram)) > size * 16):
                        return data
    return candidate


def _optimize(data, high_quality):
    header, checksum, fields = _container(data)
    view = memoryview(data)
    output = bytearray(data[:header])
    edited = {}
    counts = Counter()
    for index, entity in enumerate(fields):
        body = view[entity.start:entity.start + entity.length]
        prefix = len(UNENCRYPTED_ENTITY)
        if entity.kind == RAW_MEDIA and len(body) - prefix >= 8192:
            signature = bytes(body[prefix:prefix + 8])
            if signature.startswith((JPEG, PNG)):
                original = bytes(body[prefix:])
                try:
                    best = optimize_image(original)
                    extra = _high_quality_jpeg(original) if high_quality and signature.startswith(JPEG) else original
                except (OSError, ValueError, zlib.error, Image.DecompressionBombError) as error:
                    if getattr(error, "winerror", None) is not None:
                        raise
                    best = extra = original
                if min(len(best), len(extra)) < len(original):
                    lossy = len(extra) < len(best)
                    body = UNENCRYPTED_ENTITY + (extra if lossy else best)
                    edited[index] = body
                    counts["jpeg_images" if lossy else "optimized_images"] += 1
        ENTRY.pack_into(output, 18 + index * ENTRY.size, entity.identifier,
                        entity.kind, len(output) - header, len(body))
        output.extend(body)
    if not edited:
        return data, counts
    output[checksum:checksum + 40] = sha1(memoryview(output)[header:]).hexdigest().encode("ascii")
    new_header, new_checksum, new_entities = _container(output)
    end_table = 18 + len(fields) * ENTRY.size
    if ((header, checksum, len(fields)) != (new_header, new_checksum, len(new_entities))
            or output[:18] != data[:18]
            or output[end_table:checksum] != data[end_table:checksum]
            or output[checksum + 40:header] != data[checksum + 40:header]):
        raise ValueError("KFX metadata changed during optimization.")
    for index, (old, new) in enumerate(zip(fields, new_entities)):
        expected = edited.get(index, view[old.start:old.start + old.length])
        if old[:2] != new[:2] or output[new.start:new.start + new.length] != expected:
            raise ValueError("KFX reading or image records changed unexpectedly.")
    return output, counts


def compress_kfx_images(source, destination, *, high_quality=False):
    """Save a verified smaller copy while retaining the original file."""
    source, destination = Path(source), Path(destination)
    if source.suffix.lower() != ".kfx" or destination.suffix.lower() != ".kfx":
        raise ValueError("Choose KFX input and output files.")
    if source.resolve() == destination.resolve() or destination.exists():
        raise FileExistsError("Choose a new output file. The existing file was kept.")
    original = source.read_bytes()
    report = {"output": str(destination), "original_bytes": len(original), "output_bytes": len(original),
              "jpeg_images": 0, "optimized_images": 0, "high_quality": high_quality, "warnings": []}
    try:
        data, counts = _optimize(original, high_quality)
    except UnsupportedKfx as error:
        report["skipped"] = str(error)
        return report
    if len(data) >= len(original):
        report["skipped"] = "No smaller copy passed the image checks."
        return report
    report.update(counts, output_bytes=len(data))
    with staged_book(destination, False, report["warnings"]) as staged:
        staged.write_bytes(data)
    return report

