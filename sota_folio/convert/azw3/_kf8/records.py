"""KF8 record encoding adapted from Convertext 0.4.0 (MIT; see LICENSE)."""

import random
import struct
import time
from typing import Optional

def _encint(value: int) -> bytes:
    """Encode integer as forward VWI (variable width integer). Last byte has bit 7 set."""
    byts = bytearray()
    while True:
        byts.append(value & 0x7F)
        value >>= 7
        if value == 0:
            break
    byts[0] |= 0x80
    byts.reverse()
    return bytes(byts)



def _to_base32(i: int) -> str:
    """Convert integer to 4-digit uppercase base-32 string."""
    digits = "0123456789ABCDEFGHIJKLMNOPQRSTUV"
    if i == 0:
        return "0000"
    result = []
    n = i
    while n > 0:
        result.append(digits[n % 32])
        n //= 32
    return ''.join(reversed(result)).rjust(4, '0')



def _align4(data: bytes) -> bytes:
    extra = len(data) % 4
    if extra == 0:
        return data
    return data + b'\x00' * (4 - extra)



def _split_text_records(text_data: bytes) -> list:
    """Keep the fixed byte grid used by Kindle position lookup."""
    return [text_data[i:i + 4096] for i in range(0, len(text_data), 4096)] or [b'']


def _text_record_trailers(text_data: bytes) -> list:
    """Append UTF-8 continuation bytes separately from compressed text.

    Overlap completes the final character for rendering, while the next
    record still starts at its exact 4096-byte logical position.
    """
    trailers = []
    for start in range(0, len(text_data), 4096):
        end = min(start + 4096, len(text_data))
        stop = end
        while stop < len(text_data) and text_data[stop] & 0xC0 == 0x80:
            stop += 1
        overlap = text_data[end:stop]
        trailers.append(overlap + bytes([len(overlap)]))
    return trailers or [b'\0']



def _build_tagx(tags: list, control_byte_count: int = 1) -> bytes:
    """Build TAGX block. tags: list of (tag_number, values_per_entry, bitmask, end_flag)."""
    tag_data = b''
    for tag, vpe, mask, end in tags:
        tag_data += struct.pack('BBBB', tag, vpe, mask, end)
    length = 12 + len(tag_data)
    return b'TAGX' + struct.pack('>II', length, control_byte_count) + tag_data



def _build_indx_header(tagx: bytes, last_key: str, entry_count: int,
                        total_entries: int, num_cncx: int = 0) -> bytes:
    """Build INDX header record (192-byte header + TAGX + geometry + IDXT)."""
    header = bytearray(192)
    header[0:4] = b'INDX'
    struct.pack_into('>I', header, 4, 192)
    struct.pack_into('>I', header, 16, 2)            # index header marker (Calibre puts it here)
    struct.pack_into('>I', header, 24, 1)            # num data records = 1
    struct.pack_into('>I', header, 28, 65001)        # UTF-8
    struct.pack_into('>I', header, 32, 0xFFFFFFFF)
    struct.pack_into('>I', header, 36, total_entries)
    struct.pack_into('>I', header, 52, num_cncx)
    struct.pack_into('>I', header, 180, 192)         # tagx offset

    tagx_aligned = _align4(tagx)

    # Geometry: [1 byte len][key bytes][2 bytes entry count][padding]
    key_bytes = last_key.encode('utf-8')
    geo_entry = struct.pack('B', len(key_bytes)) + key_bytes + struct.pack('>H', entry_count)
    geo_aligned = _align4(geo_entry)

    # IDXT: "IDXT" + uint16 offset to geometry entry
    geo_offset = 192 + len(tagx_aligned)
    idxt = b'IDXT' + struct.pack('>H', geo_offset)
    idxt = _align4(idxt)

    # Fill idxt_offset
    idxt_offset = 192 + len(tagx_aligned) + len(geo_aligned)
    struct.pack_into('>I', header, 20, idxt_offset)

    return bytes(header) + tagx_aligned + geo_aligned + idxt



def _build_indx_data(entries: list) -> bytes:
    """Build INDX data record (192-byte header + entries + IDXT)."""
    header = bytearray(192)
    header[0:4] = b'INDX'
    struct.pack_into('>I', header, 4, 192)
    struct.pack_into('>I', header, 12, 1)            # INDX data-record marker
    struct.pack_into('>I', header, 24, len(entries))
    header[28:36] = b'\xFF' * 8

    # Entry data
    entry_data = b''.join(entries)
    entry_aligned = _align4(entry_data)

    if 192 + len(entry_aligned) + 4 + 2 * len(entries) > 65535:
        raise ValueError('This book has too many entries for one KF8 index.')

    # IDXT offsets
    idxt = b'IDXT'
    pos = 192
    for entry in entries:
        idxt += struct.pack('>H', pos)
        pos += len(entry)
    idxt = _align4(idxt)

    idxt_offset = 192 + len(entry_aligned)
    struct.pack_into('>I', header, 20, idxt_offset)

    return bytes(header) + entry_aligned + idxt



def _build_cncx(strings: list):
    """Build CNCX record. Returns (record_bytes, list_of_offsets)."""
    data = bytearray()
    offsets = []
    for s in strings:
        offsets.append(len(data))
        encoded = s.encode('utf-8')[:500].decode('utf-8', 'ignore').encode('utf-8')
        data += _encint(len(encoded))
        data += encoded
    if len(data) > 65535:
        raise ValueError('This book has too many labels for one KF8 index.')
    return _align4(bytes(data)), offsets



def _build_skel_indx(chunk_infos: list) -> list:
    """Build skeleton INDX records: [header_record, data_record]."""
    skel_tags = [(1, 1, 3, 0), (6, 2, 12, 0), (0, 0, 0, 1)]
    tagx = _build_tagx(skel_tags)

    entries = []
    for i, ci in enumerate(chunk_infos):
        label = f'SKEL{i:010d}'
        label_enc = struct.pack('B', len(label)) + label.encode('ascii')
        cb = b'\x0A'
        # KF8 skeleton records store each count and geometry pair twice.
        geometry = _encint(ci.pre_start) + _encint(ci.pre_length)
        vals = _encint(1) + _encint(1) + geometry + geometry
        entries.append(label_enc + cb + vals)

    last_key = f'SKEL{len(chunk_infos)-1:010d}'
    header_rec = _build_indx_header(tagx, last_key, len(entries), len(entries), num_cncx=0)
    data_rec = _build_indx_data(entries)
    return [header_rec, data_rec]



def _build_chunk_indx(chunk_infos: list) -> list:
    """Build chunk INDX records: [header_record, data_record, cncx_record]."""
    chunk_tags = [(2, 1, 1, 0), (3, 1, 2, 0), (4, 1, 4, 0), (6, 2, 8, 0), (0, 0, 0, 1)]
    tagx = _build_tagx(chunk_tags)

    cncx_strings = [f"P-//*[@aid='{_to_base32(i)}']" for i in range(len(chunk_infos))]
    cncx_rec, cncx_offsets = _build_cncx(cncx_strings)

    entries = []
    for i, ci in enumerate(chunk_infos):
        label = f'{ci.pre_start + ci.insert_offset:010d}'
        label_enc = struct.pack('B', len(label)) + label.encode('ascii')
        # All 4 tags are single-bit masks, so 0x0F = all present with 1 entry each
        cb = b'\x0F'
        vals = (
            _encint(cncx_offsets[i]) +     # cncx_offset
            _encint(i) +                    # file_number (skeleton index)
            _encint(i) +                    # sequence_number across all skeletons
            _encint(0) +                   # offset relative to insertion point
            _encint(ci.content_length)     # length of content to insert from rawml
        )
        entries.append(label_enc + cb + vals)

    last_key = f'{chunk_infos[-1].pre_start + chunk_infos[-1].insert_offset:010d}'
    header_rec = _build_indx_header(tagx, last_key, len(entries), len(entries), num_cncx=1)
    data_rec = _build_indx_data(entries)
    return [header_rec, data_rec, cncx_rec]



def _build_fdst(flow_ends: list[int]) -> bytes:
    """Map the main markup and stylesheets to contiguous byte ranges."""
    header = b'FDST' + struct.pack('>II', 12, len(flow_ends))
    return header + b''.join(
        struct.pack('>II', start, end)
        for start, end in zip([0, *flow_ends], flow_ends)
    )



def _build_fcis_kf8(text_length: int) -> bytes:
    """Build FCIS record for KF8 (52 bytes, matching Calibre's output exactly)."""
    return (b'FCIS\x00\x00\x00\x14\x00\x00\x00\x10'
            b'\x00\x00\x00\x02\x00\x00\x00\x00'
            + struct.pack('>I', text_length)
            + b'\x00\x00\x00\x00\x00\x00\x00\x28'
            b'\x00\x00\x00\x00\x00\x00\x00\x28'
            b'\x00\x00\x00\x08\x00\x01\x00\x01\x00\x00\x00\x00')



def _kf8_record_layout(num_text, num_images, ncx_count, guide_count, huff_count=0):
    """Compute all record indices for KF8 file layout."""
    i = num_text + 1
    huff_idx = i if huff_count else -1
    i += huff_count
    chunk_idx = i; i += 3        # header + data + cncx
    skel_idx = i; i += 2         # header + data
    ncx_idx = i if ncx_count else -1
    i += ncx_count
    guide_idx = i if guide_count else -1
    i += guide_count
    first_image = i if num_images else -1
    i += num_images
    fdst_idx = i; i += 1
    flis_idx = i; i += 1
    fcis_idx = i; i += 1
    total = i + 1                # +1 for EOF
    return {
        'first_non_text': num_text + 1, 'first_image': first_image,
        'huff_idx': huff_idx,
        'chunk_idx': chunk_idx, 'skel_idx': skel_idx,
        'ncx_idx': ncx_idx, 'guide_idx': guide_idx,
        'fdst_idx': fdst_idx, 'flis_idx': flis_idx, 'fcis_idx': fcis_idx,
        'total': total,
    }



def _build_ncx_indx(toc_entries: list) -> list:
    """Build NCX INDX records for Kindle chapter navigation.
    Returns [header_rec, data_rec, cncx_rec] or [] if no entries."""
    if not toc_entries:
        return []

    ncx_tags = [
        (1, 1, 1, 0),   # byte offset
        (2, 1, 2, 0),   # section length
        (3, 1, 4, 0),   # label
        (4, 1, 8, 0),   # nesting level
        (21, 1, 16, 0), # parent
        (22, 1, 32, 0), # first child
        (23, 1, 64, 0), # last child
        (6, 2, 128, 0), # fragment index and byte offset
        (0, 0, 0, 1),
    ]
    tagx = _build_tagx(ncx_tags)

    labels = [e['label'] for e in toc_entries]
    cncx_rec, cncx_offsets = _build_cncx(labels)

    entries = []
    for i, e in enumerate(toc_entries):
        key = f'{i:03d}'
        key_enc = struct.pack('B', len(key)) + key.encode('ascii')
        mask = 0x8F
        hierarchy = b''
        for field, flag in (("parent", 16), ("first_child", 32), ("last_child", 64)):
            if field in e:
                mask |= flag
                hierarchy += _encint(e[field])
        cb = bytes([mask])
        vals = (
            _encint(e['offset']) +
            _encint(e['length']) +
            _encint(cncx_offsets[i]) +
            _encint(e.get('depth', 0)) + hierarchy +
            _encint(e['fragment']) + _encint(e['position'])
        )
        entries.append(key_enc + cb + vals)

    last_key = f'{len(toc_entries)-1:03d}'
    header_rec = _build_indx_header(tagx, last_key, len(entries), len(entries), num_cncx=1)
    data_rec = _build_indx_data(entries)
    return [header_rec, data_rec, cncx_rec]



def _build_guide_indx(entries):
    """Encode Kindle Go To destinations, including the contents page."""
    if not entries:
        return []
    tagx = _build_tagx([(1, 1, 1, 0), (6, 2, 2, 0), (0, 0, 0, 1)])
    labels, offsets = _build_cncx([entry["label"] for entry in entries])
    encoded = []
    for entry, label_offset in zip(entries, offsets):
        key = entry["type"].encode("ascii")
        values = _encint(label_offset) + _encint(entry["fragment"]) + _encint(entry["position"])
        encoded.append(bytes([len(key)]) + key + b'\x03' + values)
    return [
        _build_indx_header(tagx, entries[-1]["type"], len(entries), len(entries), num_cncx=1),
        _build_indx_data(encoded), labels,
    ]


def _write_palmdb_header(f, title: str, total_records: int, offsets: list):
    """Write 78-byte PalmDB header + record info list + 2-byte gap."""
    name = ''.join(c if 32 <= ord(c) < 128 else '_' for c in title).replace(' ', '_')
    f.write(name[:31].encode('ascii').ljust(32, b'\x00'))

    now = int(time.time()) + 2082844800  # PalmOS epoch (1904-01-01)
    f.write(struct.pack('>HH', 0, 0))
    f.write(struct.pack('>III', now, now, 0))
    f.write(struct.pack('>III', 0, 0, 0))
    f.write(b'BOOKMOBI')
    f.write(struct.pack('>I', (2 * total_records) - 1))
    f.write(struct.pack('>IH', 0, total_records))

    for i, off in enumerate(offsets):
        f.write(struct.pack('>I', off))
        f.write(b'\x00' + struct.pack('>I', 2 * i)[1:])

    f.write(b'\x00\x00')



def _build_record0_kf8(text_length: int, num_text_records: int, exth: bytes,
                         title: str, first_non_text: int, chunk_idx: int,
                         skel_idx: int, fdst_idx: int, flis_idx: int,
                         fcis_idx: int, first_image: int = -1,
                        ncx_idx: int = -1, guide_idx: int = -1,
                        flow_count: int = 1, compression: int = 2,
                        huff_idx: int = -1, huff_count: int = 0, uid=None, locale=9) -> bytes:
    """Build record 0: PalmDOC (16B) + KF8 MOBI header (264B) + EXTH + title."""
    title_bytes = title.encode('utf-8')
    mobi_len = 264
    title_offset = 16 + mobi_len + len(exth)
    uid = random.randint(0, 0xFFFFFFFF) if uid is None else uid

    h = bytearray()

    # PalmDOC header (16 bytes, offsets 0x00-0x0F)
    h += struct.pack('>H', compression)                 # 0x00: native Kindle text compression
    h += struct.pack('>H', 0)                           # 0x02: unused
    h += struct.pack('>I', text_length)                 # 0x04: text length
    h += struct.pack('>H', num_text_records)            # 0x08: text record count
    h += struct.pack('>H', 4096)                        # 0x0A: record size
    h += struct.pack('>HH', 0, 0)                       # 0x0C: no encryption

    # MOBI KF8 header (264 bytes, offsets 0x10-0x117)
    h += b'MOBI'                                        # 0x10: magic
    h += struct.pack('>I', mobi_len)                    # 0x14: header length = 264
    h += struct.pack('>I', 2)                           # 0x18: type = book
    h += struct.pack('>I', 65001)                       # 0x1C: encoding = UTF-8
    h += struct.pack('>I', uid)                         # 0x20: unique ID
    h += struct.pack('>I', 8)                           # 0x24: version = 8 (KF8)
    h += b'\xff' * 40                                   # 0x28-0x4F: unused indices
    h += struct.pack('>I', first_non_text)              # 0x50: first non-book record
    h += struct.pack('>I', title_offset)                # 0x54: full name offset
    h += struct.pack('>I', len(title_bytes))            # 0x58: full name length
    h += struct.pack('>I', locale)                      # 0x5C: locale
    h += struct.pack('>II', 0, 0)                       # 0x60: input/output language
    h += struct.pack('>I', 8)                           # 0x68: min version = 8
    h += struct.pack('>I', first_image if first_image >= 0 else 0xFFFFFFFF)  # 0x6C: first image
    h += struct.pack('>II', max(huff_idx, 0), huff_count) # 0x70-0x77: Huffman records
    h += b'\x00' * 8                                    # 0x78-0x7F: reserved
    h += struct.pack('>I', 0x40)                        # 0x80: EXTH flags (has EXTH)
    h += b'\x00' * 32                                   # 0x84-0xA3: unknown
    h += struct.pack('>I', 0xFFFFFFFF)                  # 0xA4: unknown
    h += struct.pack('>I', 0xFFFFFFFF)                  # 0xA8: DRM offset (none)
    h += struct.pack('>I', 0)                           # 0xAC: DRM count
    h += struct.pack('>I', 0)                           # 0xB0: DRM size
    h += struct.pack('>I', 0)                           # 0xB4: DRM flags
    h += b'\x00' * 8                                    # 0xB8-0xBF: unknown
    # KF8-specific fields
    h += struct.pack('>I', fdst_idx)                    # 0xC0: FDST record index
    h += struct.pack('>I', flow_count)                  # 0xC4: FDST flow count
    h += struct.pack('>I', fcis_idx)                    # 0xC8: FCIS record
    h += struct.pack('>I', 1)                           # 0xCC: FCIS count
    h += struct.pack('>I', flis_idx)                    # 0xD0: FLIS record
    h += struct.pack('>I', 1)                           # 0xD4: FLIS count
    h += b'\x00' * 8                                    # 0xD8-0xDF: unknown
    h += struct.pack('>I', 0xFFFFFFFF)                  # 0xE0: SRCS (none)
    h += struct.pack('>I', 0)                           # 0xE4: SRCS count
    h += struct.pack('>II', 0xFFFFFFFF, 0xFFFFFFFF)     # 0xE8-0xEF: unknown
    h += struct.pack('>I', 1)                           # 0xF0: extra data flags (overlap byte per record)
    h += struct.pack('>I', ncx_idx if ncx_idx >= 0 else 0xFFFFFFFF)  # 0xF4: NCX index
    h += struct.pack('>I', chunk_idx)                   # 0xF8: chunk index
    h += struct.pack('>I', skel_idx)                    # 0xFC: skeleton index
    h += struct.pack('>I', 0xFFFFFFFF)                  # 0x100: DATP (none)
    h += struct.pack('>I', guide_idx if guide_idx >= 0 else 0xFFFFFFFF)  # 0x104: guide
    # 16 bytes of trailing unknowns to reach 264-byte MOBI header
    h += struct.pack('>I', 0xFFFFFFFF)                  # 0x108: unknown5
    h += struct.pack('>I', 0)                           # 0x10C: unknown6
    h += struct.pack('>I', 0xFFFFFFFF)                  # 0x110: unknown7
    h += struct.pack('>I', 0)                           # 0x114: unknown8

    assert len(h) == 16 + 264, f"Header size {len(h)}, expected {16 + 264}"

    h += exth
    h += title_bytes
    # Pad to 8192 bytes after title for Kindle firmware compatibility
    # (Calibre uses the same 8KB padding — firmware may assume minimum rec0 size)
    current_len = len(h)
    target_len = max(current_len, 16 + mobi_len) + 8192
    h += b'\x00' * (target_len - len(h))

    return bytes(h)



def _build_exth(title: str, author: str, language: str = 'en',
                metadata: Optional[dict] = None, cover_offset: int = -1,
                thumb_offset: int = -1, num_images: int = 0) -> bytes:
    """Build EXTH header with KF8-compatible metadata."""
    metadata = metadata or {}

    def rec(code, payload):
        return struct.pack('>II', code, 8 + len(payload)) + payload

    records = [
        *(rec(100, name.encode('utf-8')) for name in metadata.get('creators') or [author]),
        rec(204, struct.pack('>I', 202)),               # creator software = kindlegen Mac
        rec(205, struct.pack('>I', 2)),                 # creator major
        rec(206, struct.pack('>I', 9)),                 # creator minor
        rec(207, struct.pack('>I', 0)),                 # creator build
        rec(501, metadata.get('cde', 'PDOC').encode('ascii')),
        rec(503, title.encode('utf-8')),
        rec(524, language.encode('utf-8')),
        rec(125, struct.pack('>I', num_images)),
    ]
    if metadata.get('asin'):
        records.extend(rec(code, metadata['asin'].encode('ascii')) for code in (113, 504))
    for code, key in [(101, 'publisher'), (103, 'description'), (105, 'subject')]:
        val = metadata.get(key)
        if val:
            records.append(rec(code, val.encode('utf-8')[:500]))
    date = metadata.get('date')
    if date:
        records.append(rec(106, date.encode('utf-8')))
    if cover_offset >= 0:
        records.append(rec(201, struct.pack('>I', cover_offset)))
    if thumb_offset >= 0:
        records.append(rec(202, struct.pack('>I', thumb_offset)))

    data = b''.join(records)
    raw_len = 12 + len(data)
    padding = (4 - (raw_len % 4)) % 4

    result = b'EXTH'
    result += struct.pack('>I', raw_len + padding)
    result += struct.pack('>I', len(records))
    result += data
    result += b'\x00' * padding

    return result

