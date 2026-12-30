"""Conservative repairs for standalone Boko KFX containers."""
from hashlib import sha1, sha256
from pathlib import Path
import re
from zipfile import ZipFile

from sota_folio.convert.kfx.images import ENTRY, RAW_MEDIA, UNENCRYPTED_ENTITY as PREFIX, _container, _var_uint
from sota_folio.convert.kfx.resize import _integer, read_record
from sota_folio.convert.kfx.writer import _run, inspect_kfx, make_kindle_thumbnail, _embedded_cover
from .cover import bounded_jpeg, text_cover, rgb
from io import BytesIO
from PIL import Image

REUSE = "Restore broken opening page from embedded cover"
TITLE_PAGE = "Replace broken opening cover with a generated title and author cover"
IDS = ("book_id", "content_id", "ASIN", "asset_id", "cde_content_type")


def identifiers(path):
    info = _run("kfx-dump", "-f", "metadata", path)
    result = {}
    for key in (*IDS, "cover_image"):
        values = re.findall(r"^" + key + r":[ \t]*(\S+)[ \t]*$", info, re.M)
        if not values and key == "cover_image":
            continue
        if len(values) != 1 or not re.fullmatch(r"[A-Za-z0-9_!-]{1,100}", values[0]):
            raise ValueError("Missing or ambiguous KFX identity.")
        result[key] = values[0]
    if (result["ASIN"] != result["content_id"] or result["cde_content_type"] not in ("EBOK", "PDOC")
            or "!" in result["content_id"]):
        raise ValueError("Unsupported Kindle identity.")
    return result


def opening(row, docs, first, resolve):
    """Only a single broken, portrait, image-only SVG on an otherwise empty first page."""
    if row["issues"] or row["links"] or len(row["images"]) != 1 or first not in docs:
        return
    name = row["images"][0].split(" → ")[0]
    svg = docs.get(name)
    body = docs[first].find("{*}body")
    if (not re.fullmatch(r"OEBPS/e\d+", name) or svg is None or body is None
            or "".join(body.itertext()).strip() or not svg.tag.endswith("}svg")
            or len(svg) != 1 or not svg[0].tag.endswith("}image")):
        return
    refs = [p for p, tree in docs.items() for img in tree.findall(".//{*}img[@src]")
            if resolve(p, img.get("src"))[0] == name]
    box = svg.get("viewBox", "").split()
    if (refs == [first] and len(body.findall(".//{*}img")) == 1 and len(box) == 4
            and all(s.isdigit() for s in box) and 0 < int(box[2]) < int(box[3])):
        row["opening_resource"] = name


def _sized(tag, body):
    n = len(body)
    size = bytes([128 | (n & 127)])
    while n >= 128:
        n >>= 7
        size = bytes([n & 127]) + size
    return bytes([tag]) + size + body


def _cover_field(body, name):
    # Only expand the four enclosing Ion lengths in the known writer layout.
    marker = b"\x03\xef\x8e\x95kindle_title_metadata\x02\x82\xbe"
    if body.count(marker) != 1 or b"cover_image" in body:
        raise ValueError("Unexpected title metadata.")
    label = body.index(marker)
    group = next(i for i in range(label-2, label-6, -1)
                 if body[i] == 0xde and _var_uint(body, i+1)[1] == label)
    _, start = _var_uint(body, 5)
    entry = _sized(0xde, b"\x03\xec\x8bcover_image\x02\xb3"+bytes([128+len(name)])+name)
    delta = 0
    for pos, tag in ((label+len(marker)-1, 0xbe), (group, 0xde), (start+2, 0xbe), (4, 0xde)):
        n, begin = _var_uint(body, pos+1)
        end = begin+n+delta
        if body[pos] != tag or end > len(body):
            raise ValueError("Unsupported cover metadata layout.")
        updated = _sized(tag, body[begin:end]+entry)
        body = body[:pos]+updated+body[end:]
        delta = len(updated)-(begin+n-pos)
        entry = b""
    return body


def _rewrite(data, edits):
    header, checksum, entities = _container(data)
    output = bytearray(data[:header])
    for index, e in enumerate(entities):
        chunk = PREFIX+edits[index] if index in edits else data[e.start:e.start+e.length]
        ENTRY.pack_into(output, 18+index*ENTRY.size, e.identifier, e.kind, len(output)-header, len(chunk))
        output.extend(chunk)
    output[checksum:checksum+40] = sha1(memoryview(output)[header:]).hexdigest().encode()
    _container(output)
    return output


def change_author(source, new, previous, author):
    """Change only the creator field in the bundled writer's title metadata."""
    def field(value):
        v = value.encode("utf8")
        string = bytes([128+len(v)])+v if len(v)<14 else _sized(142,v)
        return _sized(222,b"\x03\xec\x86author\x02\xb3"+string)

    data = source.read_bytes()
    entries = _container(data)[2]
    index, = [j for j,e in enumerate(entries) if e.kind == 490]
    e = entries[index]
    body = data[e.start+len(PREFIX):e.start+e.length]
    marker = b"\x03\xef\x8e\x95kindle_title_metadata\x02\x82\xbe"
    if body.count(marker)!=1 or body.count(b"\x03\xec\x86author\x02\xb3")>1:
        raise ValueError("Ambiguous title metadata. Original kept.")
    label = body.index(marker)
    group = next((i for i in range(label-2,label-6,-1)
                  if body[i]==222 and _var_uint(body,i+1)[1]==label),None)
    if group is None:
        raise ValueError("Unsupported title group.")
    size, start = _var_uint(body,label+len(marker))
    old = field(previous)
    if body.count(old)==1:
        at = body.index(old)
    elif b"\x03\xec\x86author\x02\xb3" not in body:
        old, at = b"", start+size
    else:
        raise ValueError("Creator changed. Original kept.")
    if not start<=at<=start+size-len(old):
        raise ValueError("Creator outside title metadata.")
    updated = body[:at]+field(author)+body[at+len(old):]
    for pos in (label+len(marker)-1,group,_var_uint(body,5)[1]+2,4):
        length,begin = _var_uint(body,pos+1)
        end = begin+length+len(updated)-len(body)
        if body[pos] not in (190,222) or not begin<=at<=begin+length or end>len(updated):
            raise ValueError("Invalid title metadata layout.")
        updated = updated[:pos]+_sized(body[pos],updated[begin:end])+updated[end:]
    new.write_bytes(_rewrite(data,{index:updated}))
    before, after = inspect_kfx(source), inspect_kfx(new)
    if (after["metadata"].get("authors") != [author] or
            any(before[key]!=after[key] for key in ("spine","toc")) or
            identifiers(source)!=identifiers(new)):
        raise ValueError("Author or book identity verification failed.")


def restore_opening(source, epub, new, row, meta):
    name = Path(row["opening_resource"]).name.encode()
    with ZipFile(epub) as z:
        svg = z.read(row["opening_resource"])
    data = source.read_bytes()
    entries = _container(data)[2]

    def body(e):
        return data[e.start+len(PREFIX):e.start+e.length]

    index, = [j for j, e in enumerate(entries) if e.kind == RAW_MEDIA and body(e) == svg]
    metadata, = [j for j, e in enumerate(entries) if e.kind == 490]
    record = body(entries[index-1])
    tail = b"\x01\xa2\x8dimage/svg+xml"
    if (entries[index-1].kind != 164 or not record.endswith(tail)
            or b"resource/"+name+b"\x01\xa1\x72\x01\x1d" not in record):
        raise ValueError("Unrecognized opening image descriptor.")
    if row["plan"] == REUSE:
        with Image.open(BytesIO(_embedded_cover(epub))) as image:
            jpeg, (width, height) = bounded_jpeg(rgb(image))
    else:
        jpeg, (width, height) = bounded_jpeg(text_cover(row["title"], row["author"]))
    desc = record[:4] + _sized(0xde, record[6:-len(tail)]+b"\x03\xa6"+_integer(width)+b"\x03\xa7"+_integer(height)
                  +b"\x01\xa2\x8aimage/jpeg")
    if not read_record(desc):
        raise ValueError("Invalid replacement image record.")
    edits = {index: jpeg, index-1: desc}
    if "cover_image" not in meta:
        edits[metadata] = _cover_field(body(entries[metadata]), name)
    new.write_bytes(_rewrite(data, edits))
    before, after = inspect_kfx(source), inspect_kfx(new)
    if any(before[k] != after[k] for k in ("spine", "toc", "landmarks")):
        raise ValueError("Opening repair changed navigation.")


def restore_ids(path, original):
    """Patch only fixed-width ID slots in the writer's metadata, header and container index."""
    generated = identifiers(path)
    data = path.read_bytes()
    header, digest, entities = _container(data)
    out = bytearray(data)
    for key, kinds, count in (("asset_id", (490, 419), 4), ("book_id", (490,), 1), ("content_id", (490,), 2)):
        old, new = generated[key].encode(), original[key].encode()
        if old == new:
            continue
        if len(old) != len(new) or data.count(old) != count:
            raise ValueError("Cannot safely carry over this Kindle identifier.")
        for match in re.finditer(re.escape(old), data):
            pos = match.start()
            if not ((key == "asset_id" and pos < header) or any(
                    e.kind in kinds and e.start <= pos < e.start+e.length for e in entities)):
                raise ValueError("Identifier outside expected metadata.")
            out[pos:match.end()] = new
    out[digest:digest+40] = sha1(memoryview(out)[header:]).hexdigest().encode()
    _container(out)
    path.write_bytes(out)


def _media(path):
    data = path.read_bytes()
    return sorted(sha256(data[e.start+len(PREFIX):e.start+e.length]).digest()
                  for e in _container(data)[2] if e.kind == RAW_MEDIA)


def prepare(source, row, work, allowed_hosts=()):
    from . import audit
    original = identifiers(source)
    _container(source.read_bytes())
    epub, fixed, new = work/"original.epub", work/"fixed.epub", work/"fixed.kfx"
    _run("convert", "-q", source, epub)
    preview = dict(row, issues=[], images=[], links=[], plan="")
    audit._epub(epub, preview, imported=True, output=fixed, allowed_hosts=allowed_hosts)
    if preview.get("metadata_only") and preview["plan"] and preview["plan"] == row["plan"]:
        change_author(source, new, preview["author"], preview["correction"]["author"])
        preview.update(preview["correction"])
    elif row["plan"] in (TITLE_PAGE, REUSE):
        preview["plan"] = row["plan"]
        restore_opening(source, epub, new, preview, original)
    else:
        if not preview["plan"] or preview["plan"] != row["plan"]:
            raise ValueError("Repair plan changed. Scan again.")
        warnings = []
        _run("convert", fixed, new, link_warnings=warnings)
        if warnings:
            raise ValueError("Rebuilding would drop links. Original kept.")
        restore_ids(new, original)
        from collections import Counter
        expected = Counter(_media(source))
        expected.update(sha256(data).digest() for data in preview["recovered"])
        if expected != Counter(_media(new)):
            raise ValueError("KFX media verification failed.")
        if _embedded_cover(epub) != _embedded_cover(_export(new, work)):
            raise ValueError("Embedded cover changed.")
        before, rebuilt = inspect_kfx(source), inspect_kfx(new)
        def entries(book):
            return [{k:v for k,v in entry.items() if k != "href" or not preview["recovered"]}
                    for entry in book["toc"]]
        if before["toc"] and entries(before) != entries(rebuilt):
            raise ValueError("Contents changed.")
    result = identifiers(new)
    container = _run("kfx-dump", "-f", "container", new)
    if (any(original[k] != result[k] for k in IDS) or
            not re.search(r'^bcContId:\s*"'+re.escape(original["asset_id"])+r'"\s*$', container, re.M)):
        raise ValueError("Kindle identity changed.")
    after = audit.inspect(new, row["path"])
    if preview.get("metadata_only"):
        if after.get("correction") or any(after[k]!=preview[k] for k in ("issues","links","images")):
            raise ValueError("Metadata repair changed the audit findings.")
    elif after["severity"] != "Passed":
        raise ValueError("KFX repair did not pass verification.")
    if (any(preview[k] != after.get(k) for k in
            ("title", "author", "sections", "text_digest", "artwork", "navigation", "internal_links"))):
        raise ValueError("KFX verification failed. Original kept.")
    thumb = make_kindle_thumbnail(new, work)
    if not thumb or thumb.name != "thumbnail_{content_id}_{cde_content_type}_portrait.jpg".format(**original):
        raise ValueError("Could not verify the original thumbnail key.")
    return new, thumb, after


def _export(path, work):
    epub = work/"roundtrip.epub"
    _run("convert", "-q", path, epub)
    return epub
