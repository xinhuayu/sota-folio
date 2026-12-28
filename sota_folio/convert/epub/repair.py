"""Recover book markup when a repair can preserve the reading order."""

import posixpath
import re
import unicodedata
from urllib.parse import quote, unquote, urlsplit
import xml.etree.ElementTree as ET


def decode_library_field(raw, stem):
    """Recover literal hex strings emitted by older PDF printer drivers."""
    title = (raw or "").strip()
    if re.fullmatch(r"<[0-9A-Fa-f\s]+>", title):
        try:
            data = bytes.fromhex(title[1:-1])
        except ValueError:
            return stem
        title = ""
        for encoding in ("utf-16",) if data.startswith((b"\xfe\xff", b"\xff\xfe")) else ("utf-8-sig", "gb18030"):
            try:
                decoded = data.decode(encoding).strip()
            except UnicodeError:
                continue
            if decoded.isprintable():
                title = decoded
                break
    return title or stem


def pdf_title(raw, stem):
    title = decode_library_field(raw, "")
    title = re.sub(r"(?i)^Microsoft Word\s*[-–—]\s*", "", title)
    title = re.sub(r"(?i)\.(docx?|rtf|pdf)$", "", title).strip()
    quoted = re.fullmatch(r"《([^》]+)》", title or stem.strip())
    return quoted[1] if quoted else title or stem


XHTML = "http://www.w3.org/1999/xhtml"
OPF = "http://www.idpf.org/2007/opf"
EPUB = "http://www.idpf.org/2007/ops"
CONTAINER = "urn:oasis:names:tc:opendocument:xmlns:container"
INVALID_CHAR = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
NUMERIC_REFERENCE = re.compile(r"&#(x[0-9a-fA-F]+|[0-9]+);")


def clean_xml_text(value, stats=None):
    # A visible placeholder preserves the location of an unrecognized glyph.
    if stats is None:
        return INVALID_CHAR.sub("\ufffd", value)
    clean, count = INVALID_CHAR.subn("\ufffd", value)
    if count:
        stats["invalid_xml_characters_replaced"] = stats.get("invalid_xml_characters_replaced", 0) + count
    return clean


def _invalid_reference(value):
    base = 16 if value.startswith("x") else 10
    digits = value.removeprefix("x").lstrip("0")
    if len(digits) > 7:
        return True
    number = int(digits or "0", base)
    return number > 0x10ffff or INVALID_CHAR.search(chr(number)) is not None


def normalize_image_tags(data):
    """Boko may insert alt after the slash of a self-closing image."""
    return re.sub(rb'(<img\b[^<>]*?)\s*/\s*(alt="[^"<>]*")\s*>', rb'\1 \2 />', data, flags=re.I)


def parse_book_xml(data, name, stats=None, *, html=False):
    try:
        return ET.fromstring(data)
    except ET.ParseError as error:
        original_error = error
    if html:
        normalized = normalize_image_tags(data)
        if normalized != data:
            try:
                return ET.fromstring(normalized)
            except ET.ParseError:
                data = normalized
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        decoded = data.decode(encoding)
    except UnicodeDecodeError:
        decoded = None
    if decoded is not None:
        repaired = clean_xml_text(decoded, stats)
        def replace_reference(match):
            if _invalid_reference(match[1]):
                if stats is not None:
                    stats["invalid_xml_characters_replaced"] = stats.get("invalid_xml_characters_replaced", 0) + 1
                return "\ufffd"
            return match[0]
        repaired = NUMERIC_REFERENCE.sub(replace_reference, repaired)
        if repaired != decoded:
            try:
                return ET.fromstring(repaired)
            except ET.ParseError as error:
                original_error = error
    if html:
        import html5lib
        legacy = name.lower().endswith((".html", ".htm")) and decoded is not None and not re.search(
            r"<\?xml|xmlns\s*=", decoded[:1024], re.I)
        parser = html5lib.HTMLParser(tree=html5lib.getTreeBuilder("etree"), namespaceHTMLElements=True)
        tree = parser.parse(repaired if decoded is not None else data)
        errors = [code for _, code, _ in parser.errors if not code.startswith("expected-doctype")]
        if stats is not None and (not legacy or errors):
            stats["html_documents_repaired"] = stats.get("html_documents_repaired", 0) + 1
        return tree
    raise ValueError(f"Invalid XML in {name}: {original_error}") from original_error


def repair_content_tree(tree, stats):
    reserved = {node.get("id") for node in tree.iter() if node.get("id")}
    used = set()
    for node in tree.iter():
        for slot in ("text", "tail"):
            value = getattr(node, slot)
            if value:
                setattr(node, slot, clean_xml_text(value, stats))
        for key, value in node.attrib.items():
            node.set(key, clean_xml_text(value, stats))
        if isinstance(node.tag, str) and node.tag.rsplit("}", 1)[-1] == "a" and not node.get("id") and node.get("name"):
            name = node.get("name")
            if name not in reserved and name not in used:
                node.set("id", name)
                stats["named_anchors_restored"] = stats.get("named_anchors_restored", 0) + 1
        ident = node.get("id")
        if ident in used:
            # Existing links keep the first target, as in typical readers.
            number = 2
            while f"{ident}-{number}" in reserved or f"{ident}-{number}" in used:
                number += 1
            node.set("id", f"{ident}-{number}")
            if node.get("name") == ident:
                node.set("name", node.get("id"))
            stats["duplicate_anchors_renamed"] = stats.get("duplicate_anchors_renamed", 0) + 1
        if node.get("id"):
            used.add(node.get("id"))


def open_package(files, stats, warnings):
    name = "META-INF/container.xml"
    before = stats.get("invalid_xml_characters_replaced", 0)
    container = None
    if name in files:
        try:
            container = parse_book_xml(files[name], name, stats)
        except ValueError:
            # A unique OPF can reconstruct the locator, even if it is malformed.
            pass
    if container is not None and stats.get("invalid_xml_characters_replaced", 0) > before:
        files[name] = ET.tostring(container, encoding="utf-8", xml_declaration=True)
    entries = container.findall(".//{*}rootfile") if container is not None else []
    for entry in entries:
        path = entry.get("full-path", "")
        if path in files:
            return path, parse_book_xml(files[path], path, stats)

    candidates = []
    for path, data in files.items():
        if not path.lower().endswith(".opf"):
            continue
        try:
            pkg = parse_book_xml(data, path)
        except ValueError:
            continue
        if pkg.tag == f"{{{OPF}}}package" and pkg.find("{*}manifest") is not None and pkg.find("{*}spine") is not None:
            candidates.append(path)
    if len(candidates) != 1:
        raise ValueError("The EPUB container does not identify an available package, and a unique replacement could not be found.")
    [path] = candidates
    container = ET.Element(f"{{{CONTAINER}}}container", {"version": "1.0"})
    rootfiles = ET.SubElement(container, f"{{{CONTAINER}}}rootfiles")
    ET.SubElement(rootfiles, f"{{{CONTAINER}}}rootfile", {"full-path": path, "media-type": "application/oebps-package+xml"})
    files[name] = ET.tostring(container, encoding="utf-8", xml_declaration=True)
    warnings.append(f"Repaired the EPUB container to use {path}.")
    return path, parse_book_xml(files[path], path, stats)


def restore_navigation(files, package_path, package, resolve, stats, warnings):
    if not package.get("version", "").startswith("3"):
        return
    manifest = package.find("{*}manifest")
    nav = next((item for item in manifest if "nav" in item.get("properties", "").split()), None)
    if nav is not None and resolve(package_path, nav.get("href")) in files:
        return
    toc_id = package.find("{*}spine").get("toc")
    sources = [item for item in manifest if item.get("media-type") == "application/x-dtbncx+xml"
               and resolve(package_path, item.get("href")) in files]
    ncx_item = next((item for item in sources if item.get("id") == toc_id), None)
    if ncx_item is None and len(sources) == 1:
        ncx_item = sources[0]
    if ncx_item is None:
        raise ValueError("The EPUB navigation document is missing and no unique NCX contents index is available.")
    ncx_path = resolve(package_path, ncx_item.get("href"))
    ncx = parse_book_xml(files[ncx_path], ncx_path, stats)
    nav_map = ncx.find("{*}navMap")
    if nav_map is None or nav_map.find("{*}navPoint") is None:
        raise ValueError(f"The NCX contents index has no entries: {ncx_path}")

    if nav is None:
        ident, href = "recovered-nav", "recovered-nav.xhtml"
        while (any(item.get("id") == ident for item in manifest)
               or resolve(package_path, href) in files
               or any(item.get("href") == href for item in manifest)):
            ident += "-new"
            href = ident + ".xhtml"
        nav = ET.SubElement(manifest, f"{{{OPF}}}item", {
            "id": ident, "href": href, "media-type": "application/xhtml+xml", "properties": "nav"
        })
    nav_path = resolve(package_path, nav.get("href"))
    if not nav_path or nav_path.startswith(("/", "../")):
        raise ValueError("The missing navigation file has an invalid path in the EPUB package.")

    def element(parent, tag, attributes=None):
        return ET.SubElement(parent, f"{{{XHTML}}}{tag}", attributes or {})

    def points(parent, entries):
        ordered = element(parent, "ol")
        for point in entries:
            src = point.find("{*}content")
            href = src.get("src", "") if src is not None else ""
            target = resolve(ncx_path, href)
            if not href or target not in files:
                raise ValueError(f"Cannot restore a contents entry with a missing target in {ncx_path}: {href}")
            uri = urlsplit(href)
            relative = quote(posixpath.relpath(target, posixpath.dirname(nav_path)), safe="/")
            if uri.fragment:
                relative += "#" + uri.fragment
            li = element(ordered, "li")
            element(li, "a", {"href": relative}).text = point.findtext("{*}navLabel/{*}text") or "Section"
            children = point.findall("{*}navPoint")
            if children:
                points(li, children)

    tree = ET.Element(f"{{{XHTML}}}html")
    element(element(tree, "head"), "title").text = "Contents"
    toc = element(element(tree, "body"), "nav", {f"{{{EPUB}}}type": "toc"})
    element(toc, "h1").text = "Contents"
    points(toc, nav_map.findall("{*}navPoint"))
    files[nav_path] = ET.tostring(tree, encoding="utf-8", xml_declaration=True)
    warnings.append(f"Rebuilt the missing EPUB navigation from {ncx_path}, preserving the nested contents.")


COVER_LABELS = {"cover", "cover page", "book cover", "front cover", "封面", "封皮"}
COVER_FILENAME = re.compile(r"(?:^|[-_. ])(?:front[-_. ]?)?cover(?:[-_. ]?page)?(?:[-_. ]?\d+)?$", re.I)
DC = "http://purl.org/dc/elements/1.1/"


def add_cover_contents(trees, indexes, package_path, package, cover_href, resolve):
    """Provide a regular contents entry when an added cover had only landmark links."""
    manifest = package.find("{*}manifest")
    results = []
    toc_id = package.find("{*}spine").get("toc")
    for item in manifest:
        path = resolve(package_path, item.get("href", ""))
        if "nav" in item.get("properties", "").split() and path in trees:
            for nav in trees[path].findall(".//{*}nav"):
                if "toc" not in nav.get(f"{{{EPUB}}}type", "").split():
                    continue
                ordered = nav.find("{*}ol")
                if ordered is None or any(
                    " ".join("".join(link.itertext()).split()).casefold() in COVER_LABELS
                    for link in ordered.findall(".//{*}a")
                ):
                    continue
                li = ET.Element(f"{{{XHTML}}}li")
                ET.SubElement(li, f"{{{XHTML}}}a", {"href": cover_href(path)}).text = "Cover"
                ordered.insert(0, li)
                results.append(path)
        if path in indexes and item.get("id") == toc_id:
            navmap = indexes[path].find("{*}navMap")
            if navmap is None or any(
                (label.text or "").strip().casefold() in COVER_LABELS
                for label in navmap.findall(".//{*}navLabel/{*}text")
            ):
                continue
            namespace = navmap.tag.partition("}")[0] + "}" if navmap.tag.startswith("{") else ""
            ident = "recovered-cover-toc"
            existing = {node.get("id") for node in navmap.iter()}
            while ident in existing:
                ident += "-new"
            point = ET.Element(namespace + "navPoint", {"id": ident})
            label = ET.SubElement(point, namespace + "navLabel")
            ET.SubElement(label, namespace + "text").text = "Cover"
            ET.SubElement(point, namespace + "content", {"src": cover_href(path)})
            navmap.insert(0, point)
            points = navmap.findall(".//{*}navPoint")
            if any("playOrder" in node.attrib for node in points):
                for number, node in enumerate(points, 1):
                    node.set("playOrder", str(number))
            results.append(path)
    return results



def restore_cover_links(files, trees, package_path, package, indexes, resolve):
    """Repair identifiable cover destinations before handling other broken links."""
    manifest = package.find("{*}manifest")
    spine = package.find("{*}spine")
    metadata = package.find("{*}metadata")
    guide = package.find("{*}guide")
    guide_refs = [] if guide is None else [
        node for node in guide if node.get("type", "").casefold() == "cover"
    ]
    marked_meta = metadata.findall('{*}meta[@name="cover"]')
    marked_ids = {node.get("content") for node in marked_meta}
    marked_images = [
        (node, resolve(package_path, node.get("href", ""))) for node in manifest
        if node.get("media-type", "").startswith("image/")
        and (node.get("id") in marked_ids or "cover-image" in node.get("properties", "").split())
    ]
    declared_images = {path for _, path in marked_images if path}
    available_images = {path for path in declared_images if files.get(path)}
    cover_image = next(iter(available_images)) if len(available_images) == 1 else None

    def title(node):
        return " ".join("".join(node.itertext()).split()).casefold()

    def target(document, value):
        try:
            uri = urlsplit(value)
        except ValueError:
            return None, ""
        if uri.scheme or uri.netloc:
            return None, ""
        return resolve(document, value), unquote(uri.fragment)

    def named_cover(path):
        return path and COVER_FILENAME.search(posixpath.splitext(posixpath.basename(path))[0])

    candidates = [(package_path, node, "href") for node in guide_refs]
    for document, tree in trees.items():
        for node in tree.findall(".//{*}a[@href]"):
            href = node.get("href")
            path, _ = target(document, href)
            roles = node.get(f"{{{EPUB}}}type", "").split() + node.get("type", "").split()
            if (path and ("cover" in roles or title(node) in COVER_LABELS and named_cover(path))
                    or href.lower().startswith("kindle:embed:") and title(node) in COVER_LABELS):
                candidates.append((document, node, "href"))
    for document, index in indexes.items():
        for point in index.findall(".//{*}navPoint"):
            node = point.find("{*}content[@src]")
            label = point.find("{*}navLabel/{*}text")
            if node is not None and label is not None and title(label) in COVER_LABELS:
                candidates.append((document, node, "src"))

    cover_pages = {
        path for document, node, attribute in candidates
        if (path := target(document, node.get(attribute, ""))[0]) in trees
    }
    cover_pages.update(path for path in trees if named_cover(path))
    if cover_image:
        cover_pages.update(path for path, tree in trees.items()
                           if (tree.findtext("{*}head/{*}title") or "").strip().casefold() in COVER_LABELS)
    missing_art_pages = {}
    usable_pages = set()
    for path in cover_pages:
        body = trees[path].find("{*}body")
        if body is None:
            continue
        art = [
            target(path, node.get("src") or node.get("href") or node.get(
                "{http://www.w3.org/1999/xlink}href", ""))[0]
            for node in body.iter() if node.tag in {f"{{{XHTML}}}img", "{http://www.w3.org/2000/svg}image"}
        ]
        if art and all(item and not files.get(item) for item in art) and not title(body) and not any(
            node.tag.rsplit("}", 1)[-1] in {"table", "math", "audio", "video", "object"}
            for node in body.iter() if isinstance(node.tag, str)
        ):
            missing_art_pages[path] = body
        elif title(body) or any(files.get(item) for item in art):
            usable_pages.add(path)

    repairs = []
    title_text = (metadata.findtext(f"{{{DC}}}title") or "").strip() or "Untitled"
    authors = [node.text.strip() for node in metadata.findall(f"{{{DC}}}creator") if node.text and node.text.strip()]
    author = ", ".join(authors) or "Unknown"

    def add_cover_content(body, document):
        if cover_image is not None:
            href = quote(posixpath.relpath(cover_image, posixpath.dirname(document)), safe="/")
            ET.SubElement(body, f"{{{XHTML}}}img", {"src": href, "alt": title_text,
                                                  "style": "max-width:100%;height:auto"})
        else:
            ET.SubElement(body, f"{{{XHTML}}}h1").text = title_text
            ET.SubElement(body, f"{{{XHTML}}}p").text = author

    for path, body in missing_art_pages.items():
        anchors = [node.get("id") for node in body.iter() if node is not body and node.get("id")]
        body[:] = []
        body.text = None
        for anchor in dict.fromkeys(anchors):
            ET.SubElement(body, f"{{{XHTML}}}span", {"id": anchor}).text = "\u200b"
        add_cover_content(body, path)
        usable_pages.add(path)
        repairs.append({"kind": "missing_cover_art", "document": path,
                        "action": "restored cover image" if cover_image else "created text cover"})

    broken = []
    for document, node, attribute in candidates:
        href = node.get(attribute, "")
        path, fragment = target(document, href)
        if not path:
            if href.lower().startswith("kindle:embed:"):
                broken.append((document, node, attribute, href, None))
            continue
        if not files.get(path) or (
            fragment and path in trees and not any(
                item.get("id") == fragment for item in trees[path].iter()
            )
        ):
            broken.append((document, node, attribute, href, path))
    missing_ids = {node.get("id") for node, path in marked_images if path not in available_images}
    missing_cover_paths = {path for _, _, _, _, path in broken if path and path not in files}
    missing_ids.update(
        item.get("id") for item in manifest
        if item.get("media-type") in {"application/xhtml+xml", "text/html"}
        and resolve(package_path, item.get("href", "")) in missing_cover_paths
    )
    if not (broken or repairs or missing_ids):
        return repairs

    preferred = {target(package_path, ref.get("href", ""))[0] for ref in guide_refs} & usable_pages
    cover_pages = preferred or usable_pages
    cover_page = next(iter(cover_pages)) if len(cover_pages) == 1 else None
    generated = cover_page is None
    if generated:
        ident = "recovered-cover"
        while any(item.get("id") == ident for item in manifest) or (
            resolve(package_path, ident + ".xhtml") in files
            or any(resolve(package_path, item.get("href", "")) == resolve(package_path, ident + ".xhtml")
                   for item in manifest)
        ):
            ident += "-new"
        href = ident + ".xhtml"
        cover_page = resolve(package_path, href)
        lang = (metadata.findtext(f"{{{DC}}}language") or "en").strip() or "en"
        tree = ET.Element(f"{{{XHTML}}}html", {"{http://www.w3.org/XML/1998/namespace}lang": lang})
        head = ET.SubElement(tree, f"{{{XHTML}}}head")
        ET.SubElement(head, f"{{{XHTML}}}title").text = "Cover"
        body = ET.SubElement(tree, f"{{{XHTML}}}body")
        add_cover_content(body, cover_page)
        body[0].set("id", "recovered-cover-start")
        trees[cover_page] = tree
        files[cover_page] = ET.tostring(tree, encoding="utf-8", xml_declaration=True)
        ET.SubElement(manifest, f"{{{OPF}}}item", {
            "id": ident, "href": href, "media-type": "application/xhtml+xml"
        })
        repairs.append({"kind": "missing_cover_page", "document": cover_page,
                        "action": "restored cover image" if cover_image else "created text cover"})
    else:
        ident = next(item.get("id") for item in manifest if resolve(package_path, item.get("href", "")) == cover_page)

    if not any(item.get("idref") == ident for item in spine):
        spine.insert(0, ET.Element(f"{{{OPF}}}itemref", {"idref": ident}))
    for item in list(manifest):
        if item.get("id") in missing_ids:
            manifest.remove(item)
    for item in list(spine):
        if item.get("idref") in missing_ids:
            spine.remove(item)
    for node in marked_meta:
        if node.get("content") in missing_ids:
            metadata.remove(node)
    def cover_href(document):
        href = quote(posixpath.relpath(cover_page, posixpath.dirname(document)), safe="/")
        return href + "#recovered-cover-start" if generated else href

    for document, node, attribute, href, path in broken:
        replacement = (quote(posixpath.relpath(path, posixpath.dirname(document)), safe="/")
                       if path in usable_pages else cover_href(document))
        node.set(attribute, replacement)
        repairs.append({"kind": "broken_cover_link", "document": document,
                        "original": href, "replacement": replacement, "action": "retargeted"})
    if generated:
        for path in add_cover_contents(trees, indexes, package_path, package, cover_href, resolve):
            repairs.append({"kind": "cover_contents_entry", "document": path,
                            "replacement": cover_href(path), "action": "added cover to contents"})
    if not guide_refs and package.get("version", "").startswith("2"):
        if guide is None:
            guide = ET.SubElement(package, f"{{{OPF}}}guide")
        ET.SubElement(guide, f"{{{OPF}}}reference", {
            "type": "cover", "title": "Cover",
            "href": quote(posixpath.relpath(cover_page, posixpath.dirname(package_path)), safe="/")
        })
    return repairs



XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
SVG = "http://www.w3.org/2000/svg"
HTML_DOCUMENT = {"application/xhtml+xml", "text/html"}
MISSING_SECTION_ID = "ebook-converter-missing-section"


def local_resource(document, value, resolve):
    """Return a safe local archive path and its parsed URL."""
    try:
        uri = urlsplit(value)
    except ValueError:
        return None, None
    if uri.scheme or uri.netloc:
        return None, uri
    path = resolve(document, value)
    if not path or path in {".", ".."} or path.startswith(("/", "../")) or "\\" in path:
        return None, uri
    return path, uri


def repair_resource_paths(files, documents, resolve):
    """Correct case or Unicode normalization only when the archive match is unique."""
    aliases = {}
    for path in files:
        key = unicodedata.normalize("NFC", path).casefold()
        aliases[key] = path if key not in aliases else None
    repairs = []
    for document, tree in documents.items():
        for node in tree.iter():
            for attribute in ("href", "src", XLINK_HREF):
                value = node.get(attribute)
                if not value:
                    continue
                path, uri = local_resource(document, value, resolve)
                if path is None or path in files:
                    continue
                match = aliases.get(unicodedata.normalize("NFC", path).casefold())
                if not match:
                    continue
                href = quote(posixpath.relpath(match, posixpath.dirname(document)), safe="/")
                if uri.query:
                    href += "?" + uri.query
                if uri.fragment:
                    href += "#" + uri.fragment
                node.set(attribute, href)
                repairs.append({"kind": "resource_path", "document": document,
                                "original": value, "replacement": href, "action": "retargeted"})
    return repairs


def recover_missing_resources(files, trees, package_path, package, navigation, indexes, resolve):
    """Keep intact content readable and label known missing sections and images."""
    manifest = package.find("{*}manifest")
    spine = package.find("{*}spine")
    items = {item.get("id"): item for item in manifest}
    spine_ids = {item.get("idref") for item in spine}
    paths = {resolve(package_path, item.get("href", "")): item for item in manifest}
    missing_pages = {}

    for ident in spine_ids:
        if ident not in items:
            raise ValueError(f"The EPUB reading order refers to an unidentified item: {ident}")
        item = items[ident]
        path, _ = local_resource(package_path, item.get("href", ""), resolve)
        if path and path not in files and item.get("media-type") in HTML_DOCUMENT:
            missing_pages[path] = ""

    def visit_destination(document, href, label):
        path, _ = local_resource(document, href, resolve)
        if not path or path in files:
            return
        item = paths.get(path)
        is_chapter = (item.get("media-type") in HTML_DOCUMENT if item is not None
                      else posixpath.splitext(path)[1].casefold() in {".html", ".htm", ".xhtml"})
        if is_chapter and (item is None or "nav" not in item.get("properties", "").split()):
            missing_pages[path] = missing_pages.get(path) or label

    for path in sorted(navigation & trees.keys()):
        for link in trees[path].findall(".//{*}a[@href]"):
            visit_destination(path, link.get("href"), " ".join("".join(link.itertext()).split()))
    for path, index in indexes.items():
        for point in index.findall(".//{*}navPoint"):
            target = point.find("{*}content[@src]")
            if target is not None:
                visit_destination(path, target.get("src"), point.findtext("{*}navLabel/{*}text") or "")

    replacements = []
    repairs = []
    for path, tree in trees.items():
        parents = {child: parent for parent in tree.iter() for child in parent}
        for node, parent in parents.items():
            kind = node.tag
            if kind == f"{{{XHTML}}}img":
                attr = "src"
            elif kind == f"{{{SVG}}}image":
                attr = "href" if "href" in node.attrib else XLINK_HREF
            elif kind == f"{{{XHTML}}}link":
                attr = "href"
            else:
                continue
            value = node.get(attr)
            if not value:
                continue
            target, _ = local_resource(path, value, resolve)
            if not target or files.get(target):
                continue
            if kind == f"{{{XHTML}}}link":
                relations = set(node.get("rel", "").casefold().split())
                if relations & {"stylesheet", "file-list", "edit-time-data", "themedata", "colorschememapping"} or target.casefold().endswith(".xpgt"):
                    parent.remove(node)
                    repairs.append({"kind": "missing_optional_resource", "document": path, "original": value,
                                    "replacement": None, "action": "omitted missing stylesheet or auxiliary file"})
                continue
            label = " ".join((node.get("alt") or node.get("aria-label") or "").split())
            message = f"[Illustration unavailable: {label}]" if label else "[Illustration unavailable]"
            replacements.append((path, parent, node, value, message))

    if missing_pages or replacements:
        def readable(path):
            body = trees[path].find("{*}body") if path in trees else None
            if body is None or any(node.get("id") == MISSING_SECTION_ID for node in body.iter()):
                return False
            if "".join(body.itertext()).strip().strip("\u200b").strip():
                return True
            for node in body.iter():
                if node.tag in {f"{{{XHTML}}}img", f"{{{SVG}}}image"}:
                    value = node.get("src") or node.get("href") or node.get(XLINK_HREF, "")
                    target, _ = local_resource(path, value, resolve)
                    if target and files.get(target):
                        return True
                elif node.tag in {f"{{{SVG}}}{tag}" for tag in ("path", "rect", "polygon", "circle", "line")}:
                    return True
            return False

        guide = package.find("{*}guide")
        cover_paths = {resolve(package_path, node.get("href", "")) for node in guide
                       if node.get("type") == "cover"} if guide is not None else set()
        intact = [resolve(package_path, item.get("href", "")) for ident, item in items.items()
                  if ident in spine_ids and "nav" not in item.get("properties", "").split()]
        if not any(path not in cover_paths
                   and not COVER_FILENAME.search(posixpath.splitext(posixpath.basename(path or ""))[0])
                   and readable(path) for path in intact):
            raise ValueError("The EPUB has no readable source content to preserve alongside the missing sections or illustrations.")

    svg_notices = {}
    for path, parent, node, value, message in replacements:
        if node.tag == f"{{{SVG}}}image":
            # Preserve other drawing elements in the same SVG. Put the notice
            # outside the SVG so text-only readers can display it.
            svg = parent
            parents = {child: owner for owner in trees[path].iter() for child in owner}
            while svg in parents and svg.tag != f"{{{SVG}}}svg":
                svg = parents[svg]
            container = parents.get(svg)
            if container is None:
                continue
            index = list(parent).index(node)
            if node.tail:
                if index:
                    sibling = parent[index - 1]
                    sibling.tail = (sibling.tail or "") + node.tail
                else:
                    parent.text = (parent.text or "") + node.tail
            parent.remove(node)
            preceding = svg_notices.get(svg, svg)
            note = ET.Element(f"{{{XHTML}}}span", {"class": "missing-resource"})
            note.tail, preceding.tail = preceding.tail, None
            container.insert(list(container).index(preceding) + 1, note)
            svg_notices[svg] = note
            if node.get("id"):
                note.set("id", node.get("id"))
        else:
            attrs = {"class": "missing-resource"}
            if node.get("id"):
                attrs["id"] = node.get("id")
            note = ET.Element(f"{{{XHTML}}}span", attrs)
            note.tail = node.tail
            parent[list(parent).index(node)] = note
        note.text = message
        repairs.append({"kind": "missing_illustration", "document": path, "original": value,
                        "replacement": message, "action": "inserted illustration placeholder"})

    for path, label in sorted(missing_pages.items()):
        title = " ".join(label.split()) or "Section unavailable"
        tree = ET.Element(f"{{{XHTML}}}html")
        head = ET.SubElement(tree, f"{{{XHTML}}}head")
        ET.SubElement(head, f"{{{XHTML}}}title").text = title
        body = ET.SubElement(tree, f"{{{XHTML}}}body")
        ET.SubElement(body, f"{{{XHTML}}}h1", {"id": MISSING_SECTION_ID}).text = title
        ET.SubElement(body, f"{{{XHTML}}}p").text = "[This section is missing from the source file.]"
        trees[path] = tree
        files[path] = ET.tostring(tree, encoding="utf-8", xml_declaration=True)
        item = paths.get(path)
        if item is None:
            ident = "missing-section"
            while ident in items:
                ident += "-new"
            item = ET.SubElement(manifest, f"{{{OPF}}}item", {
                "id": ident, "href": quote(posixpath.relpath(path, posixpath.dirname(package_path)), safe="/"),
                "media-type": "application/xhtml+xml"
            })
            items[ident] = item
        item.set("media-type", "application/xhtml+xml")
        ident = item.get("id")
        if ident not in spine_ids:
            ET.SubElement(spine, f"{{{OPF}}}itemref", {"idref": ident, "linear": "no"})
        repairs.append({"kind": "missing_section", "document": path, "original": path,
                        "replacement": "[This section is missing from the source file.]",
                        "action": "inserted section placeholder"})

    for item in list(manifest):
        path, _ = local_resource(package_path, item.get("href", ""), resolve)
        media_type = item.get("media-type", "")
        if (path and not files.get(path) and item.get("id") not in spine_ids
                and (media_type.startswith("image/") or media_type == "text/css" or path.casefold().endswith(".xpgt"))):
            manifest.remove(item)
            files.pop(path, None)
            repairs.append({"kind": "missing_manifest_resource", "document": package_path,
                            "original": item.get("href"), "replacement": None,
                            "action": "removed unavailable image or stylesheet declaration"})
    guide = package.find("{*}guide")
    if guide is not None:
        for node in list(guide):
            href = node.get("href", "")
            target, uri = local_resource(package_path, href, resolve)
            if not target:
                continue
            if target not in files:
                guide.remove(node)
                replacement = None
            elif target in trees and target not in missing_pages and uri.fragment and not any(
                    n.get("id") == unquote(uri.fragment) for n in trees[target].iter()):
                # Legacy MOBI reading-start offsets may point just inside a chapter.
                replacement = href.split("#")[0]
                if node.get("type") == "text" and re.fullmatch(r"filepos\d+", uri.fragment):
                    nearby = {n.get("id") for n in trees[target].iter()
                              if re.fullmatch(r"filepos\d+", n.get("id", ""))
                              and 0 <= int(uri.fragment[7:]) - int(n.get("id")[7:]) <= 4}
                    if len(nearby) == 1:
                        replacement += "#" + nearby.pop()
                node.set("href", replacement)
            elif target in missing_pages and uri.fragment:
                replacement = href.rsplit("#", 1)[0] + "#" + MISSING_SECTION_ID
                node.set("href", replacement)
            else:
                continue
            repairs.append({"kind": "missing_guide_target", "document": package_path,
                            "original": href, "replacement": replacement,
                            "action": "retargeted" if replacement else "omitted unavailable guide setting"})
    return repairs, set(missing_pages)



def repair_images(files, trees, manifest, package_path, resolve):
    """Recover moved images and omit only unusable generic inline placeholders."""
    by_name = {}
    for item in manifest:
        if item.get("media-type", "").startswith("image/"):
            path = resolve(package_path, item.get("href", ""))
            if path and files.get(path):
                key = unicodedata.normalize("NFC", posixpath.basename(path)).casefold()
                by_name[key] = path if key not in by_name else None
    fixes = []
    for path, tree in trees.items():
        for parent in tree.iter():
            for node in list(parent):
                if node.tag != f"{{{XHTML}}}img":
                    continue
                value = node.get("src", "")
                target, uri = local_resource(path, value, resolve)
                if not target or files.get(target) or uri.query or uri.fragment:
                    continue
                key = unicodedata.normalize("NFC", posixpath.basename(target)).casefold()
                match = by_name.get(key)
                if match:
                    href = quote(posixpath.relpath(match, posixpath.dirname(path)), safe="/")
                    node.set("src", href)
                    fixes.append(dict(kind="resource_path", document=path, original=value,
                                      replacement=href, action="restored unique image filename"))
                elif (parent.tag == f"{{{XHTML}}}p" and "".join(parent.itertext()).strip()
                      and not any(node.get(k) for k in ("id", "title", "aria-label", "srcset", "role"))
                      and node.get("alt", "").strip().casefold() in {"图像","圖像","图片","圖片","image","picture"}
                      and key not in by_name):
                    index = list(parent).index(node)
                    if index:
                        prev = parent[index - 1]
                        prev.tail = (prev.tail or "") + (node.tail or "")
                    else:
                        parent.text = (parent.text or "") + (node.tail or "")
                    parent.remove(node)
                    fixes.append(dict(kind="missing_inline_image", document=path, original=value,
                                      replacement=None, action="removed unavailable inline image with generic label"))
    return fixes


def repair_citations(files, trees, navigation, resolve):
    """Link bracketed references only when the bibliography identifies one target."""
    from collections import defaultdict
    from itertools import islice
    entries = defaultdict(list)
    ids = {}
    folded = {}
    references = set()
    heading = re.compile(r"参考文献|參考文獻|参考资料|參考資料|references|bibliography|works cited", re.I)
    titles = {f"{{{XHTML}}}{t}" for t in ("p", "h1", "h2", "h3", "h4", "strong", "title")}
    for path, tree in trees.items():
        ids[path] = {n.get("id") for n in tree.iter() if n.get("id")}
        folded[path] = {ident.casefold() for ident in ids[path]}
        body = tree.find("{*}body")
        if body is None or path in navigation:
            continue
        if not any(heading.fullmatch(" ".join("".join(n.itertext()).split()).strip("：:"))
                   for n in islice(tree.iter(), 60) if n.tag in titles):
            continue
        references.add(path)
        for node in body.iter():
            if node.tag in (f"{{{XHTML}}}p", f"{{{XHTML}}}li"):
                match = re.match(r"\s*[\[［](\d{1,5})[\]］]\s*\S", "".join(node.itertext()))
                if match:
                    entries[match[1]].append((path, node))

    fixes = []
    if not entries:
        return fixes
    for path, tree in trees.items():
        if path in references or path in navigation:
            continue
        linked = {child for a in tree.iter(f"{{{XHTML}}}a") for child in a.iter() if child is not a}
        for node in tree.iter():
            if node in linked or node.tag not in (f"{{{XHTML}}}a", f"{{{XHTML}}}sup"):
                continue
            number = re.fullmatch(r"\s*[\[［](\d{1,5})[\]］]\s*", "".join(node.itertext()))
            if not number or len(entries[number[1]]) != 1:
                continue
            href = node.get("href", "")
            if node.tag.endswith("}sup"):
                if any(n.tag == f"{{{XHTML}}}a" for n in node.iter()):
                    continue
            else:
                if not href and (node.get("id") or node.get("name")):
                    continue
                target, uri = local_resource(path, href, resolve)
                if not target:
                    continue
                if href not in ("", "#") and target in files:
                    if target not in ids or not uri.fragment or unquote(uri.fragment).casefold() in folded[target]:
                        continue
            dest, entry = entries[number[1]][0]
            ident = entry.get("id")
            if not ident:
                ident = "folio-ref-" + number[1]
                while ident in ids[dest]:
                    ident += "-"
                entry.set("id", ident)
                ids[dest].add(ident)
                folded[dest].add(ident.casefold())
            url = quote(posixpath.relpath(dest, posixpath.dirname(path)), safe="/") + "#" + quote(ident, safe="")
            if node.tag.endswith("}sup"):
                link = ET.Element(f"{{{XHTML}}}a")
                link.text, link[:] = node.text, list(node)
                node.text, node[:] = None, [link]
            else:
                link = node
            link.set("href", url)
            fixes.append(dict(kind="citation_link", document=path, original=href,
                              replacement=url, target_document=dest, action="linked numbered bibliography entry"))
    return fixes


def repair_links(files, trees, navigation_paths, index_trees, resolve, missing_pages=()):
    """Retain link labels and prefer an unambiguous destination."""
    anchors = {
        path: {node.get("id") for node in tree.iter() if node.get("id")}
        for path, tree in trees.items()
    }
    issues = []

    def normalize(value):
        return unicodedata.normalize("NFC", value).casefold()

    def repair(document, node, attribute, navigation):
        href = node.get(attribute)
        if not href:
            return
        try:
            uri = urlsplit(href)
        except ValueError:
            if navigation:
                raise ValueError(f"Malformed contents link in {document}: {href!r}") from None
            uri = None
        if uri is not None and (uri.scheme or uri.netloc):
            return
        replacement = None
        if uri is not None:
            target = resolve(document, href)
            fragment = unquote(uri.fragment)
            if target in files:
                ids = anchors.get(target)
                if not fragment or ids is None or fragment in ids:
                    return
                candidates = [ident for ident in ids if normalize(ident) == normalize(fragment)]
                if target in missing_pages:
                    replacement = href.rsplit("#", 1)[0] + "#" + MISSING_SECTION_ID
                elif len(candidates) == 1:
                    replacement = href.rsplit("#", 1)[0] + "#" + quote(candidates[0], safe="")
                elif navigation:
                    replacement = href.rsplit("#", 1)[0] or quote(posixpath.basename(target))
            elif navigation:
                raise ValueError(f"Missing chapter targeted by the contents in {document}: {href}")
        if replacement is None:
            node.attrib.pop(attribute)
        else:
            node.set(attribute, replacement)
        issues.append({
            "kind": "broken_link", "document": document, "original": href,
            "replacement": replacement,
            "action": "retargeted" if replacement is not None else "retained label without link",
        })

    for document, tree in trees.items():
        for node in tree.iter(f"{{{XHTML}}}a"):
            repair(document, node, "href", document in navigation_paths)
    for document, index in index_trees.items():
        for node in index.findall(".//{*}navPoint/{*}content"):
            repair(document, node, "src", True)
    return issues







