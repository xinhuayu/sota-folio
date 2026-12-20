"""Check native Boko anchor positions including offsets omitted from EPUB previews."""

import itertools, json, re, posixpath, xml.etree.ElementTree as E
from hashlib import sha256, sha1
from zipfile import ZipFile
from urllib.parse import unquote
from .images import ENTRY, UNENCRYPTED_ENTITY, _container
from .writer import _run, inspect_kfx
from ..epub.cleanup import replace_note_icons, tag


def require(ok, reason):
    if not ok:
        raise ValueError("KFX verification failed: " + reason)


X = "{http://www.w3.org/1999/xhtml}"


def digest(b):
    return sha256(b).hexdigest()


def normtext(s):
    return "".join(s.replace("\u200b", "").split())


def txt(el):
    return normtext("".join(el.itertext()))


def preview_trees(path):
    with ZipFile(path) as archive:
        return {
            n: E.fromstring(archive.read(n))
            for n in archive.namelist()
            if n.endswith(".xhtml")
        }


def read_epub(path):
    with ZipFile(path) as archive:
        files = {n: archive.read(n) for n in archive.namelist()}
    return files, {n: E.fromstring(b) for n, b in files.items() if n.endswith(".xhtml")}


def find(root, path):
    if path.startswith("OEBPS/"):
        return path
    return posixpath.normpath(posixpath.join(posixpath.dirname(root), unquote(path)))


class DumpUnavailable(ValueError):
    """The diagnostic process failed before it could validate any positions."""


def _diagnostic(*args):
    try:
        return _run("kfx-dump", *args)
    except (ValueError, OSError):
        raise DumpUnavailable("Native KFX link positions could not be checked.") from None


def dump(path):
    s = _diagnostic(path, "-r")
    anchors = [
        (a, int(e), int(o or 0))
        for a, e, o in re.findall(
            r"anchor_name: (a\w+),\s+position: \{\s+id: (\d+)(?:,\s+offset: (\d+))?\s+\}",
            s,
        )
    ]
    external = dict(
        (name, uri)
        for uri, name in re.findall(
            r'^  uri: ("(?:[^"\\]|\\.)*"),\s+anchor_name: (a\w+)$', s, re.M
        )
    )
    links = re.findall(r"link_to: (a\w+)", s)
    chunks = {}
    decoder = json.JSONDecoder()
    for m in re.finditer(r"name: (content_\d+),\s+content_list: (\[)", s):
        chunks[m[1]], _ = decoder.raw_decode(s, m.start(2))
    content = {
        int(e): chunks[c][int(j)]
        for e, c, j in re.findall(
            r"\bid: (\d+),\s+[^{}]{0,360}?content: \{\s+name: (content_\d+),\s+index: (\d+)\s+\}",
            s,
        )
    }
    require(
        len(anchors) + len(external)
        == sum(x.kind == 266 for x in _container(path.read_bytes())[2]),
        "unrecognized native anchor",
    )
    require(
        len(set(a for a, e, o in anchors)) == len(anchors)
        and not set(external).intersection(a for a, e, o in anchors)
        and set(links) <= set(external).union(a for a, e, o in anchors),
        "duplicate or missing anchor",
    )
    return anchors, [x for x in links if x not in external], content, external


def locations(trees):
    loc = {}
    for n, t in trees.items():
        off = 0

        def visit(el):
            nonlocal off
            if el.get("id", "").isdigit():
                id = int(el.get("id"))
                require(id not in loc, "duplicate element ID")
                loc[id] = (n, off, txt(el))
            off += len(normtext(el.text or ""))
            for child in el:
                visit(child)
                off += len(normtext(child.tail or ""))

        visit(t.find(X + "body"))
    return loc


def destloc(e, o, c, loc):
    require(e in loc, "missing destination element")
    n, start, s = loc[e]
    if o:
        require(e in c and 0 <= o <= len(c[e]), "offset outside text element")
        require(normtext(c[e]) == s, "destination text differs")
        start += len(normtext(c[e][:o]))
    return n, start


def resolve_sections(path, rows, loc):
    # A section and its first visible element can share a start position.
    if any(e not in loc for _, e, _ in rows):
        for ids in re.findall(
            r"EIDs: \[([\d, ]+)\]", _diagnostic(path, "-f", "positions")
        ):
            seq = list(map(int, ids.split(",")))
            if (
                len(seq) >= 2
                and seq[0] not in loc
                and seq[1] in loc
                and loc[seq[1]][1] == 0
            ):
                loc[seq[0]] = loc[seq[1]]
    return loc


def ionnum(v, t=32):
    b = v.to_bytes((v.bit_length() + 7) // 8, "big")
    return bytes([t + len(b)]) + b


def struction(b):
    return (bytes([208 + len(b)]) if len(b) < 14 else bytes([222, 128 + len(b)])) + b


def anchor(code, id, off):
    pos = b"\x01\x9b" + ionnum(id) + (b"\x01\x8f" + ionnum(off) if off else b"")
    return (
        UNENCRYPTED_ENTITY
        + b"\xe0\x01\x00\xea"
        + struction(b"\x01\xb4" + ionnum(code, 112) + b"\x01\xb7" + struction(pos))
    )


def compare_source(prepared, trees, links, targets):
    """Pair links only if the writer preserved the spine's link sequence and chapter text."""
    from ..azw3.writer import resource

    if not links:
        return 0
    destinations = {}
    sources = []
    names = {}
    for name, tree in trees.items():
        if name.endswith("/nav.xhtml"):
            continue
        key = txt(tree.find(X + "body"))
        if key:
            names[key] = None if key in names else name

    with ZipFile(prepared) as book:
        root = E.fromstring(book.read("META-INF/container.xml")).find(".//{*}rootfile")
        package = root.attrib["full-path"]
        opf = E.fromstring(book.read(package))
        paths = {
            node.get("id"): resource(package, node.get("href"))[0]
            for node in opf.findall("{*}manifest/{*}item")
        }
        for item in opf.findall("{*}spine/{*}itemref"):
            path = paths[item.get("idref")]
            body = E.fromstring(book.read(path)).find("{*}body")
            if body is None:
                return 0
            name = names.get(txt(body))
            offset = 0

            def visit(node):
                nonlocal offset
                if name and node.get("id"):
                    destinations[path, node.get("id")] = (name, offset)
                if tag(node) == "a" and node.get("href"):
                    target = resource(path, node.get("href"))
                    if target[0]:
                        sources.append(target)
                offset += len(normtext(node.text or ""))
                for child in node:
                    visit(child)
                    offset += len(normtext(child.tail or ""))

            visit(body)
    if len(sources) != len(links):
        return 0
    checked = 0
    for label, source in zip(links, sources):
        if source in destinations:
            require(
                targets[label] == destinations[source],
                "link position differs from source EPUB",
            )
            checked += 1
    return checked


def check_positions(dst, trees, src=None, original=None, *, prepared=None):
    na, nl, nc, urls = dump(dst)
    r = resolve_sections(dst, na, locations(trees))
    if src is None:
        targets = {a: destloc(e, o, nc, r) for a, e, o in na}
        matched = compare_source(prepared, trees, nl, targets) if prepared else 0
        return {
            "anchors_checked": len(na),
            "links_checked": len(nl),
            "source_positions_matched": matched,
        }
    oa, ol, oc, old_urls = dump(src)
    require(old_urls == urls, "external links changed")
    l = resolve_sections(src, oa, locations(original))
    old = {a: destloc(e, o, oc, l) for a, e, o in oa}
    require(
        set(old) == {a for a, _, _ in na} and set(old) == set(nl) == set(ol),
        "anchor set changed",
    )
    require(
        [k for k, _ in itertools.groupby(ol)] == [k for k, _ in itertools.groupby(nl)],
        "link order changed",
    )
    data = dst.read_bytes()
    header, offset, es = _container(data)
    entries = [e for e in es if e.kind == 266]

    if urls:
        require(
            all(destloc(e, o, nc, r) == old[a] for a, e, o in na),
            "offset repair with external links is unsupported",
        )
        return {
            "anchors_checked": len(old),
            "links_checked": len(nl),
            "offsets_corrected": 0,
        }
    edits = {}
    for entry, (a, e, o) in zip(entries, na):
        require(
            data[entry.start : entry.start + entry.length]
            == anchor(entry.identifier, e, o),
            "unknown anchor encoding",
        )
        target = old[a]
        if target == destloc(e, o, nc, r):
            continue
        n, start, s = r[e]
        delta = target[1] - start
        require(
            n == target[0] and 0 <= delta < len(s) and normtext(nc.get(e, "")) == s,
            "link moved outside its text element",
        )
        chars = [j for j, ch in enumerate(nc[e]) if normtext(ch)]
        newoff = chars[delta]
        require(
            destloc(e, newoff, nc, r) == target,
            "offset correction could not be verified",
        )
        edits[entry.identifier] = anchor(entry.identifier, e, newoff)
    result = {
        "anchors_checked": len(old),
        "links_checked": len(nl),
        "offsets_corrected": len(edits),
    }
    if not edits:
        return result
    b = bytearray(data[:header])
    for j, entry in enumerate(es):
        block = data[entry.start : entry.start + entry.length]
        if entry.kind == 266:
            block = edits.get(entry.identifier, block)
        ENTRY.pack_into(
            b,
            18 + j * ENTRY.size,
            entry.identifier,
            entry.kind,
            len(b) - header,
            len(block),
        )
        b.extend(block)
    b[offset : offset + 40] = sha1(b[header:]).hexdigest().encode()
    _container(b)
    dst.write_bytes(b)
    aa, ll, cc, saved_urls = dump(dst)
    require(saved_urls == urls, "saved external links changed")
    require(
        ll == nl and cc == nc and {a: destloc(e, o, cc, r) for a, e, o in aa} == old,
        "saved link positions changed",
    )
    return result


def rebuild(files, epub, dst):
    files = files.copy()
    svgs = {
        n for n, b in files.items() if n.startswith("OEBPS/e") and b"<svg" in b[:150]
    }
    if svgs:
        for n in svgs:
            files[n + ".svg"] = files.pop(n)
        for n in list(files):
            if n.endswith((".opf", ".xhtml")):

                def sub(m):
                    if "OEBPS/" + m[2] in svgs:
                        return (
                            m[1]
                            + m[2]
                            + '.svg"'
                            + (' media-type="image/svg+xml"' if m[3] else "")
                        )
                    return m[0]

                files[n] = re.sub(
                    r'((?:src|href)=")(e[A-Za-z0-9]+)"( media-type="application/octet-stream")?',
                    sub,
                    files[n].decode(),
                ).encode()
    with ZipFile(epub, "w") as a:
        for n, b in files.items():
            a.writestr(n, b)
    _run("convert", "--quiet", epub, dst)


def metadata(path):
    s = _run("kfx-dump", path, "-f", "metadata")
    return dict(
        re.findall(
            r"^ *(title|author|language|cover_image|ASIN|content_id|cde_content_type|book_id|asset_id):[ \t]*([^\r\n]+)",
            s,
            re.M,
        )
    )


def restore(data, old, new):
    header, offset, entries = _container(data)
    require(
        all(m.get("ASIN") and m["ASIN"] == m.get("content_id") for m in (old, new)),
        "incompatible identifiers",
    )
    for field in ["ASIN", "asset_id", "book_id"]:
        a, b = new.get(field, "").encode(), old.get(field, "").encode()
        require(len(a) == len(b) >= 10 and a in data, "incompatible " + field)
        if a == b:
            continue
        allowed = data[:header].count(a) + sum(
            data.count(a, e.start, e.start + e.length)
            for e in entries
            if e.kind in (490, 419)
        )
        require(allowed == data.count(a), "identifier outside metadata")
        data = data.replace(a, b)
    data = (
        data[:offset] + sha1(data[header:]).hexdigest().encode() + data[offset + 40 :]
    )
    _container(data)
    return data


def summary(files, trees):
    texts = {}
    ids = {}
    links = []
    images = []
    markers = 0
    for n, t in trees.items():
        root = t.find(X + "body")
        texts[n] = txt(root)
        offset = 0

        def walk(el):
            nonlocal offset, markers
            if el.get("id"):
                ids[n, el.get("id")] = offset
            if tag(el) == "p":
                markers += len(re.findall(r"\((?:注|註|译|譯|note)\)", txt(el)))
            if tag(el) == "a" and (txt(el) or el.find(".//" + X + "img") is not None):
                href = el.get("href", "")

                links.append((n, offset, txt(el), href))
            if tag(el) == "img":
                images.append(
                    (
                        n,
                        offset,
                        (
                            el.get("src")
                            if el.get("src", "").startswith("https://")
                            else digest(files[find(n, el.get("src"))])
                        ),
                    )
                )
            offset += len(normtext(el.text or ""))
            for child in el:
                walk(child)
                offset += len(normtext(child.tail or ""))

        walk(root)

    def target(n, h):
        if ":" in h:
            return h
        p, _, frag = h.partition("#")
        p = find(n, p) if p else n
        if not frag:
            return p, 0
        return p, ids.get((p, unquote(frag)), -1)

    resolved = [(n, o, t, target(n, h)) for n, o, t, h in links]
    return texts, images, resolved, markers


def repair_existing(src, output, work, report):
    _container(src.read_bytes())
    before = work / "before.epub"
    _run("convert", "--quiet", src, before)
    files, trees = read_epub(before)
    stats = {}
    replace_note_icons(trees, files, stats)
    count = stats.get("inline_note_markers", 0) + stats.get("inline_symbols", 0)
    require(count > 0, "no recognized inline markers to repair")
    a = summary(files, trees)
    for n, t in trees.items():
        files[n] = E.tostring(t, encoding="utf-8", xml_declaration=True)
    dst = work / "notes.kfx"
    rebuild(files, work / "notes.epub", dst)
    met = metadata(src)
    dst.write_bytes(restore(dst.read_bytes(), met, metadata(dst)))
    after = work / "after.epub"
    _run("convert", "--quiet", dst, after)
    nf, nt = read_epub(after)
    b = summary(nf, nt)
    require(a[0] == b[0], "chapter text changed")
    require(a[1] == b[1], "illustration or position changed")
    require(b[3] >= a[3], "lost inline notes")
    require(len(a[2]) == len(b[2]), "link count changed")
    positions = check_positions(dst, nt, src, trees)
    for x, y in zip(a[2], b[2]):
        require(x[:3] == y[:3], "link label or origin changed")
        if isinstance(y[3], tuple):
            require(
                isinstance(x[3], tuple)
                and y[3][0] == x[3][0]
                and y[3][0] in b[0]
                and min(x[3][1], y[3][1]) >= 0,
                "invalid destination",
            )
        if (
            x[0].endswith("/nav.xhtml")
            or not isinstance(y[3], tuple)
            or not positions["anchors_checked"]
        ):
            require(x == y, "navigation changed")
    revised = metadata(dst)
    require(
        all(revised.get(k) == v for k, v in met.items() if k != "cover_image"),
        "metadata changed",
    )
    if "cover_image" in met:
        require(
            "cover_image" in revised
            and files["OEBPS/" + met["cover_image"]]
            == nf["OEBPS/" + revised["cover_image"]],
            "cover changed",
        )
    inspect_kfx(dst)
    output.write_bytes(dst.read_bytes())
    report.update(
        cleanup=stats,
        content_check={"issues": []},
        validation={
            "format": "KFX",
            "status": "passed",
            "navigation": dict(positions, issues=[]),
        },
    )
    report["repairs"].append(dict(kind="kfx_note_markers", count=count, **positions))
