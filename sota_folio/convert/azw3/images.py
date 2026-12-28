"""Optimize image records in an existing KF8 book without rebuilding its text."""

import struct

from sota_folio.images import JPEG, PNG, optimize_image, standard_jpeg
from sota_folio.files import staged_book

PALM_HEADER_SIZE = 78
RECORD_ENTRY_SIZE = 8


def _read_record_table(book, file_size):
    header = book.read(PALM_HEADER_SIZE)
    if len(header) != PALM_HEADER_SIZE or header[60:68] != b"BOOKMOBI":
        raise ValueError("This file is not a Kindle AZW3 book.")
    if any(header[52:60]) or any(header[72:76]):
        raise ValueError("This AZW3 has an unsupported record layout.")
    count = struct.unpack_from(">H", header, 76)[0]
    table_size = count * RECORD_ENTRY_SIZE
    table = book.read(table_size)
    if count < 2 or len(table) != table_size:
        raise ValueError("This AZW3 has an incomplete record table.")
    offsets = [struct.unpack_from(">I", table, i)[0] for i in range(0, table_size, RECORD_ENTRY_SIZE)]
    if (
        offsets[0] < book.tell() or offsets[-1] > file_size
        or offsets != sorted(offsets) or offsets[1] - offsets[0] < 112
    ):
        raise ValueError("This AZW3 has an invalid record table.")
    gap = book.read(offsets[0] - book.tell())
    info = book.read(112)
    if info[16:20] != b"MOBI" or struct.unpack_from(">I", info, 36)[0] != 8:
        raise ValueError("This tool supports standalone KF8 (.azw3) books.")
    if struct.unpack_from(">H", info, 12)[0] != 0:
        raise ValueError("This AZW3 is protected by DRM.")
    first_resource = struct.unpack_from(">I", info, 108)[0]
    text_record_count = struct.unpack_from(">H", info, 8)[0]
    if first_resource != 0xFFFFFFFF and not text_record_count < first_resource < count:
        raise ValueError("This AZW3 has an invalid image resource index.")
    return bytearray(header + table + gap), offsets + [file_size], first_resource


def _cover_records(info, first_resource):
    """Records that keep their color: the cover and its thumbnail."""
    from sota_folio.convert.azw3.jpeg import _exth_integer_offset
    offsets = (_exth_integer_offset(info, code) for code in (201, 202))
    return {first_resource + struct.unpack_from(">I", info, offset)[0] for offset in offsets if offset is not None}


def compress_azw3_images(source, destination, *, standard_jpegs=False, grayscale_jpegs=False):
    """Save a new book and report exact bytes saved. Never replace an existing file."""
    if source.suffix.lower() != ".azw3" or destination.suffix.lower() != ".azw3":
        raise ValueError("Choose an AZW3 book and an AZW3 output filename.")
    if source.resolve() == destination.resolve():
        raise ValueError("Choose a different output filename to preserve the original.")

    warnings = []
    optimized = standard = 0
    covers = set()
    with source.open("rb") as original:
        original_size = original.seek(0, 2)
        original.seek(0)
        header, boundaries, first_resource = _read_record_table(original, original_size)
        original.seek(boundaries[0])
        with staged_book(destination, False, warnings) as staged:
            with staged.open("wb") as output:
                output.write(header)
                for index, (start, end) in enumerate(zip(boundaries, boundaries[1:])):
                    data = original.read(end - start)
                    if len(data) != end - start:
                        raise ValueError("The source AZW3 changed during compression.")
                    if index == 0:
                        covers = _cover_records(data, first_resource)
                    if index >= first_resource and data.startswith((JPEG, PNG)):
                        # An achromatic RGB thumbnail still needs three channels on Kindle.
                        new_data = data if index in covers and data.startswith(JPEG) else optimize_image(data)
                        if len(new_data) < len(data):
                            data = new_data
                            optimized += 1
                        if standard_jpegs:
                            # Quick to decode, with the same brightness and dimensions.
                            new_data = standard_jpeg(data, grayscale=grayscale_jpegs and index not in covers)
                            if new_data != data:
                                data = new_data
                                standard += 1
                    table_offset = PALM_HEADER_SIZE + index * RECORD_ENTRY_SIZE
                    struct.pack_into(">I", header, table_offset, output.tell())
                    output.write(data)
                output_size = output.tell()
                output.seek(0)
                output.write(header)

    return {
        "output": str(destination),
        "output_bytes": output_size,
        "original_bytes": original_size,
        "optimized_images": optimized,
        **({"standard_jpegs": standard} if standard_jpegs else {}),
        "warnings": warnings,
    }
