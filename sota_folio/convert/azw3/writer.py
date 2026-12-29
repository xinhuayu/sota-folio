"""Convert reflowable EPUB books to KF8 with the bundled Python runtime."""
from sota_folio.cancellation import checked

import html
import posixpath
import re
import xml.etree.ElementTree as ET
from typing import NamedTuple, Optional
from collections import namedtuple
from io import BytesIO
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile

import pymupdf
import tinycss2
from PIL import Image

from sota_folio.convert.azw3._kf8 import records as kf8
from sota_folio.convert.azw3._kf8.palmdoc import EOF, FLIS, palmdoc_compress
from sota_folio.convert.azw3._kf8.huffcdic import compress_records
from sota_folio.images import optimize_image

XHTML = "http://www.w3.org/1999/xhtml"
XLINK = "http://www.w3.org/1999/xlink"
SVG = "http://www.w3.org/2000/svg"
Chunk = namedtuple("Chunk", "pre_start pre_length insert_offset content_start content_length")
BODY = re.compile(rb"<body\b[^>]*>")
ANCHOR = re.compile(rb'<[^<>]+?\s(?:id|name)="([^"]+)"[^<>]*>')
LINK = re.compile(rb"kindle:pos:fid:([0-9A-V]{4}):off:L([0-9]{9})")
PROSE = {"body", "p", "blockquote", "li"}


def resource(base, href):
    url = urlsplit(href)
    if url.scheme or url.netloc:
        return None, ""
    path = unquote(url.path)
    if path.startswith("/"):
        path = path.lstrip("/")
    elif path:
        path = posixpath.join(posixpath.dirname(base), path)
    return posixpath.normpath(path or base), unquote(url.fragment)


def tag_name(node):
    return node.tag.rsplit("}", 1)[-1]


def read_xhtml(data):
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        from sota_folio.convert.epub.repair import normalize_image_tags
        data = normalize_image_tags(data)
        # ElementTree knows the XML entities, but some EPUBs also use HTML entities.
        def entity(match):
            decoded = html.unescape(match[0].decode("ascii"))
            return html.escape(decoded, quote=False).encode("utf-8")

        return ET.fromstring(re.sub(rb"&[A-Za-z][A-Za-z0-9]+;", entity, data))


def convert_epub(src, dest, fallback_title=None, optimize_images=True, text_compression="palmdoc", kindle_identity=None):
    if text_compression not in {"palmdoc", "compact"}:
        raise ValueError("AZW3 text compression must be palmdoc or compact.")
    with ZipFile(src) as archive:
        package_path = ET.fromstring(archive.read("META-INF/container.xml")).find(
            ".//{*}rootfile"
        ).attrib["full-path"]
        package = ET.fromstring(archive.read(package_path))
        metadata = package.find("{*}metadata")
        layout = metadata.findtext('{*}meta[@property="rendition:layout"]', "").strip()
        if layout == "pre-paginated":
            raise ValueError("AZW3 output requires a reflowable EPUB.")
        title = metadata.findtext("{*}title") or fallback_title or src.stem
        author = (metadata.findtext("{*}creator") or "").strip() or "Unknown"
        language = metadata.findtext("{*}language") or "en"
        items = {item.attrib["id"]: item for item in package.findall("{*}manifest/{*}item")}
        paths = {key: resource(package_path, item.attrib["href"])[0] for key, item in items.items()}
        spine = package.find("{*}spine")
        spine_items = spine.findall("{*}itemref")
        if any("rendition:layout-pre-paginated" in item.get("properties", "").split()
               for item in spine_items):
            raise ValueError("AZW3 output requires a reflowable EPUB.")
        chapters = list(dict.fromkeys(paths[item.attrib["idref"]] for item in spine_items))
        if not chapters:
            raise ValueError("The EPUB has an empty reading order.")
        if "META-INF/encryption.xml" in archive.namelist():
            encryption = ET.fromstring(archive.read("META-INF/encryption.xml"))
            font_algorithms = {
                "http://www.idpf.org/2008/embedding",
                "http://ns.adobe.com/pdf/enc#RC",
            }
            if any(
                node.get("Algorithm") not in font_algorithms
                for node in encryption.iterfind(".//{*}EncryptionMethod")
            ):
                raise ValueError("This EPUB contains encrypted content.")

        images = ImageRecords(archive, {
            paths[key]: item.get("media-type", "") for key, item in items.items()
        }, optimize_images)
        cover_id = next(
            (key for key, item in items.items() if "cover-image" in item.get("properties", "").split()),
            None,
        )
        if cover_id is None:
            cover = metadata.find('{*}meta[@name="cover"]')
            cover_id = cover.get("content") if cover is not None else None
        images.set_cover(paths.get(cover_id))

        nav_id = next(
            (key for key, item in items.items() if "nav" in item.get("properties", "").split()),
            None,
        )
        nav = paths.get(nav_id)
        entries = read_navigation(archive, nav, paths.get(spine.get("toc")))
        # EPUB navigation can sit outside the reading order. Kindle still
        # needs an actual contents document for its Go To menu.
        if nav and nav not in chapters:
            chapters.append(nav)
        guide_targets = {
            item.get("type"): resource(package_path, item.get("href", ""))
            for item in package.findall("{*}guide/{*}reference")
            if item.get("type") in {"toc", "text", "cover", "title-page"}
        }
        if nav:
            guide_targets["toc"] = (nav, "")
        document = Chapters(archive, chapters, images)
        text, chunks, toc = document.build(entries, title)
        guides = []
        for kind, (path, anchor) in guide_targets.items():
            if path in document.indices:
                index = document.indices[path]
                position = document.anchors[index].get(anchor, 0)
                guides.append(dict(type=kind, label="Contents" if kind == "toc" else kind.title(),
                                   fragment=index, position=position))
        write_kf8(dest, text, chunks, toc, document.flows, images, title, author, language, guides, text_compression=text_compression, kindle_identity=kindle_identity)


class NavEntry(NamedTuple):
    """One contents entry. parent is the index of the parent entry or None.

    Entries are kept in contents order as a list, so a part and its first
    chapter can share one destination without either being lost.
    """
    target: tuple
    label: str
    depth: int
    parent: Optional[int]


def navigation_label(item, path):
    """Return an item's own label and the link that supplies its destination."""
    link = item.find("{*}a[@href]")
    if link is None:
        link = next(
            (wrapped for child in item if tag_name(child) not in {"ol", "ul"}
             if (wrapped := child.find(".//{*}a[@href]")) is not None),
            None,
        )
    if link is not None:
        return link, link

    label = item.find("{*}span")
    children = item.find("{*}ol")
    if label is not None and children is not None:
        # Kindle's indexes require a destination for a named group.
        link = next((child for child in children.iterfind(".//{*}a[@href]")
                     if resource(path, child.get("href"))[0] is not None), None)
    return label, link


def read_navigation(archive, nav, ncx):
    entries = []

    def add(target, label, depth, parent):
        entries.append(NavEntry(target, label or "", depth, parent))
        return len(entries) - 1

    def navigation_list(ordered_list, depth=0, parent=None):
        for item in ordered_list.findall("{*}li"):
            child_list = item.find("{*}ol")
            label, link = navigation_label(item, nav)
            index = parent
            if link is not None:
                title = "".join(label.itertext()).strip()
                if title:
                    index = add(resource(nav, link.get("href")), title, depth, parent)
            if child_list is not None:
                navigation_list(child_list, depth + int(index != parent), index)

    def ncx_point(point, depth=0, parent=None):
        content = point.find("{*}content")
        index = parent
        if content is not None and content.get("src"):
            index = add(resource(ncx, content.get("src")),
                        point.findtext("{*}navLabel/{*}text"), depth, parent)
        for child in point.findall("{*}navPoint"):
            ncx_point(child, depth + 1, index)

    if nav:
        tree = read_xhtml(archive.read(nav))
        for node in tree.iterfind(".//{*}nav"):
            if "toc" in node.get("{http://www.idpf.org/2007/ops}type", "").split():
                ordered_list = node.find("{*}ol")
                if ordered_list is not None:
                    navigation_list(ordered_list)
                else:
                    for link in node.iterfind(".//{*}a[@href]"):
                        add(resource(nav, link.get("href")),
                            "".join(link.itertext()).strip(), 0, None)
    if not entries and ncx:
        tree = ET.fromstring(archive.read(ncx))
        for point in tree.findall("{*}navMap/{*}navPoint"):
            ncx_point(point)
    return entries


class ImageRecords:
    def __init__(self, archive, media_types, optimize_images):
        self.archive = archive
        self.media_types = media_types
        self.optimize_images = optimize_images
        self.records = []
        self.index = {}
        self.content_index = {}
        self.media = {}
        self.cover = self.thumbnail = -1

    def add(self, path):
        if path in self.index:
            return self.index[path]
        media = self.media_types.get(path, "")
        if not media.startswith("image/"):
            return None
        original = self.archive.read(path)
        if media == "image/svg+xml":
            with pymupdf.open(stream=original, filetype="svg") as svg:
                page = svg[0]
                scale = min(1, 1800 / max(page.rect.width, page.rect.height))
                original = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=True).tobytes("png")
        with Image.open(BytesIO(original)) as image:
            image_format = image.format
            if image_format not in ("JPEG", "PNG", "GIF") or image.mode == "CMYK":
                buffer = BytesIO()
                transparent = "A" in image.getbands() or "transparency" in image.info
                image.convert("RGBA" if transparent else "RGB").save(
                    buffer, "PNG", optimize=True
                )
                original = buffer.getvalue()
                image_format = "PNG"
        data = optimize_image(original) if self.optimize_images else original
        if data not in self.content_index:
            self.content_index[data] = len(self.records)
            self.records.append(data)
        self.index[path] = self.content_index[data]
        self.media[path] = "image/" + image_format.lower()
        return self.index[path]

    def embed(self, path):
        index = self.add(path)
        if index is not None:
            return f"kindle:embed:{kf8._to_base32(index + 1)}?mime={self.media[path]}"
        return ""

    def set_cover(self, path):
        if path is None:
            return
        index = self.add(path)
        if index is None:
            return
        self.cover = index
        with Image.open(BytesIO(self.records[index])) as source:
            source = source.convert("RGBA")
            source.thumbnail((330, 470), Image.Resampling.LANCZOS)
            thumbnail = Image.new("RGB", source.size, "white")
            thumbnail.paste(source, mask=source.getchannel("A"))
            buffer = BytesIO()
            thumbnail.save(buffer, "JPEG", quality=65, optimize=True)
        self.thumbnail = len(self.records)
        self.records.append(buffer.getvalue())


class Chapters:
    def __init__(self, archive, paths, images):
        self.archive = archive
        self.paths = paths
        self.images = images
        self.indices = {path: index for index, path in enumerate(paths)}
        self.links = []
        self.flows = []
        self.flow_ids = {}

    def declarations(self, source, base, prose=False):
        tokens = tinycss2.parse_declaration_list(source, skip_comments=True, skip_whitespace=True)
        for token in tokens:
            if token.type != "declaration" or token.lower_name == "font-family":
                continue
            if prose and token.lower_name == "text-align":
                continue
            if token.lower_name == "font":
                # Keep typography from shorthand while dropping the embedded family.
                values = [v for v in token.value if v.type != "whitespace"]
                size_index = next((i for i, v in enumerate(values)
                    if v.type in {"dimension", "percentage"}
                    or v.type == "ident" and v.lower_value in {
                        "xx-small", "x-small", "small", "medium", "large",
                        "x-large", "xx-large", "xxx-large", "smaller", "larger"}), None)
                if size_index is not None:
                    priority = " !important" if token.important else ""
                    yield "font-size:" + values[size_index].serialize() + priority + ";"
                    for value in values[:size_index]:
                        word = value.serialize().lower()
                        if word in {"italic", "oblique"}:
                            yield "font-style:" + word + priority + ";"
                        elif word in {"bold", "bolder", "lighter"} or value.type == "number":
                            yield "font-weight:" + word + priority + ";"
                        elif word == "small-caps":
                            yield "font-variant:small-caps" + priority + ";"
                    following = values[size_index + 1:]
                    if len(following) >= 2 and following[0].type == "literal" and following[0].value == "/":
                        yield "line-height:" + following[1].serialize() + priority + ";"
                continue
            if self.css_urls(token.value, base):
                yield token.serialize() + ";"

    def css_urls(self, tokens, base):
        for index, token in enumerate(tokens):
            if token.type == "url" or (token.type == "function" and token.lower_name == "url"):
                url = token.value if token.type == "url" else tinycss2.serialize(token.arguments).strip().strip("\"'")
                path, _ = resource(base, url)
                location = self.images.embed(path) if path else ""
                if not location:
                    return False
                tokens[index] = tinycss2.ast.URLToken(
                    token.source_line, token.source_column, location, f"url({location})"
                )
            elif token.type == "function" and not self.css_urls(token.arguments, base):
                return False
        return True

    def css(self, rules, base, loaded):
        for rule in rules:
            if rule.type == "qualified-rule":
                declarations = "".join(self.declarations(rule.content, base))
                if declarations:
                    yield tinycss2.serialize(rule.prelude) + "{" + declarations + "}"
            elif rule.type == "at-rule" and rule.lower_at_keyword == "import":
                tokens = [token for token in rule.prelude if token.type not in ("whitespace", "comment")]
                if tokens:
                    first = tokens[0]
                    if first.type in ("url", "string"):
                        yield from self.stylesheet(resource(base, first.value)[0], loaded)
                    elif first.type == "function" and first.lower_name == "url":
                        url = tinycss2.serialize(first.arguments).strip().strip("\"'")
                        yield from self.stylesheet(resource(base, url)[0], loaded)
            elif rule.type == "at-rule" and rule.lower_at_keyword in ("media", "supports") and rule.content:
                nested = "".join(self.css(tinycss2.parse_rule_list(rule.content), base, loaded))
                if nested:
                    yield "@" + rule.lower_at_keyword + tinycss2.serialize(rule.prelude) + "{" + nested + "}"

    def stylesheet(self, path, loaded):
        if path is None or path in loaded:
            return
        loaded.add(path)
        try:
            data = self.archive.read(path)
        except KeyError:
            return
        rules, _ = tinycss2.parse_stylesheet_bytes(data)
        yield from self.css(rules, path, loaded)

    def clean(self, parent, path, styles, loaded):
        for node in list(parent):
            tag = tag_name(node)
            # Scripts are omitted from Kindle output. Their event-handler
            # attributes add bulk and cannot provide working interactions.
            for attribute in list(node.attrib):
                if attribute.rsplit("}", 1)[-1].lower().startswith("on"):
                    del node.attrib[attribute]
            if tag == "link" and "stylesheet" in node.get("rel", "").lower().split():
                styles.extend(self.stylesheet(resource(path, node.get("href", ""))[0], loaded))
            elif tag == "style":
                styles.extend(self.css(tinycss2.parse_stylesheet(node.text or ""), path, loaded))
            elif tag not in ("script", "link"):
                if "style" in node.attrib:
                    style = "".join(self.declarations(node.attrib.pop("style"), path, tag in PROSE))
                    if style:
                        node.set("style", style)
                if tag in PROSE:
                    node.attrib.pop("align", None)
                    node.set("style", (node.get("style") or "") + "text-align: justify !important;")
                if tag == "font":
                    node.attrib.pop("face", None)
                node.attrib.pop("font-family", None)
                if tag in ("img", "image"):
                    attribute = "{%s}href" % XLINK if tag == "image" else "src"
                    href = node.get(attribute) or node.get("href")
                    if href:
                        embed = self.images.embed(resource(path, href)[0])
                        if embed:
                            if tag == "image":
                                node.attrib.pop("href", None)
                            node.set(attribute, embed)
                elif tag == "a" and node.get("href"):
                    target, anchor = resource(path, node.get("href"))
                    if target in self.indices:
                        marker = len(self.links)
                        self.links.append((self.indices[target], anchor))
                        fid = kf8._to_base32(self.indices[target])
                        node.set("href", f"kindle:pos:fid:{fid}:off:L{marker:09d}")
                self.clean(node, path, styles, loaded)
                continue
            # ElementTree stores text following a removed node in its tail.
            if node.tail:
                index = list(parent).index(node)
                if index:
                    previous = parent[index - 1]
                    previous.tail = (previous.tail or "") + node.tail
                else:
                    parent.text = (parent.text or "") + node.tail
            parent.remove(node)

    def chapter(self, path, index):
        ET.register_namespace("", XHTML)
        ET.register_namespace("svg", SVG)
        ET.register_namespace("xlink", XLINK)
        tree = read_xhtml(self.archive.read(path))
        styles = []
        self.clean(tree, path, styles, set())
        head = tree.find("{*}head")
        body = tree.find("{*}body")
        if body is None:
            raise ValueError(f"EPUB chapter has no body: {path}")
        if head is None:
            head = ET.Element(f"{{{XHTML}}}head")
            tree.insert(0, head)
        stylesheet = "".join(styles).encode("utf-8")
        if stylesheet:
            if stylesheet not in self.flow_ids:
                self.flows.append(stylesheet)
                self.flow_ids[stylesheet] = len(self.flows)
            flow = kf8._to_base32(self.flow_ids[stylesheet])
            ET.SubElement(head, f"{{{XHTML}}}link", {
                "rel": "stylesheet", "type": "text/css",
                "href": f"kindle:flow:{flow}?mime=text/css",
            })
        body.set("aid", kf8._to_base32(index))
        if not len(body) and not body.text:
            body.text = " "
        if not len(head) and not head.text:
            head.text = " "
        # Kindle's HTML parser needs end tags for empty non-void elements.
        data = ET.tostring(tree, encoding="utf-8", short_empty_elements=False)
        start = BODY.search(data, data.index(b"</head>")).end()
        end = data.rindex(b"</body>")
        fragment = data[start:end] or b" "
        anchors = {html.unescape(match[1].decode()): match.start() for match in ANCHOR.finditer(fragment)}
        label = head.findtext("{*}title") or ""
        return data[:start], fragment, data[end:], anchors, label

    def build(self, entries, title):
        chapters = [self.chapter(path, index) for index, path in enumerate(checked(self.paths))]
        self.anchors = [chapter[3] for chapter in chapters]

        def link(match):
            index, anchor = self.links[int(match[2])]
            position = chapters[index][3].get(anchor, 0)
            return b"kindle:pos:fid:" + match[1] + b":off:" + kf8._to_base32(position).zfill(10).encode()

        parts, chunks, toc = [], [], []
        offset = 0
        byte_offsets = []
        for prefix, fragment, suffix, _, _ in chapters:
            prefix = LINK.sub(link, prefix)
            fragment = LINK.sub(link, fragment)
            skeleton = prefix + suffix
            chunks.append(Chunk(offset, len(skeleton), len(prefix), offset + len(skeleton), len(fragment)))
            byte_offsets.append(offset + len(prefix))
            parts.extend((skeleton, fragment))
            offset += len(skeleton) + len(fragment)

        if not entries:
            entries = [NavEntry((path, ""), chapter[4] or (title if index == 0 else f"Section {index + 1}"), 0, None)
                       for index, (path, chapter) in enumerate(zip(self.paths, chapters))]
        kept = {}
        for number, entry in enumerate(entries):
            path, anchor = entry.target
            if path in self.indices and entry.label:
                index = self.indices[path]
                position = chapters[index][3].get(anchor, 0)
                # Attach to the nearest ancestor that is itself in the contents.
                parent = entry.parent
                while parent is not None and parent not in kept:
                    parent = entries[parent].parent
                kept[number] = dict(label=entry.label, offset=byte_offsets[index] + position,
                                    fragment=index, position=position, length=0,
                                    depth=entry.depth, entry=number, parent_entry=parent)
                toc.append(kept[number])
        # A stable sort keeps a part ahead of a chapter at the same position.
        toc.sort(key=lambda entry: entry["offset"])
        toc_indices = {entry["entry"]: index for index, entry in enumerate(toc)}
        for index, entry in enumerate(toc):
            parent_index = toc_indices.get(entry["parent_entry"])
            if parent_index is not None and parent_index < index:
                entry["parent"] = parent_index
                parent = toc[parent_index]
                parent.setdefault("first_child", index)
                parent["last_child"] = index
            else:
                entry["depth"] = 0
            following = next(
                (item["offset"] for item in toc[index + 1:] if item["depth"] <= entry["depth"]),
                offset,
            )
            entry["length"] = following - entry["offset"]
        return b"".join(parts), chunks, toc


def write_kf8(dest, text, chunks, toc, flows, images, title, author, language, guides=(), text_compression="palmdoc", kindle_identity=None):
    if text_compression not in {"palmdoc", "compact"}:
        raise ValueError("AZW3 text compression must be palmdoc or compact.")
    flow_ends = [len(text)]
    for flow in flows:
        flow_ends.append(flow_ends[-1] + len(flow))
    text += b"".join(flows)
    raw_records = kf8._split_text_records(text)
    trailers = kf8._text_record_trailers(text)
    text_records = [palmdoc_compress(record) + trailer for record, trailer in checked(zip(raw_records, trailers))]
    ncx = kf8._build_ncx_indx(toc)
    guide_records = kf8._build_guide_indx(guides)
    layout = kf8._kf8_record_layout(len(text_records), len(images.records), len(ncx), len(guide_records))
    compression = 2
    huff_records = []
    candidate, dictionaries = compress_records(raw_records) if text_compression == "compact" else ([], [])
    huff_layout = kf8._kf8_record_layout(
        len(text_records), len(images.records), len(ncx), len(guide_records), len(dictionaries)
    )
    # Compare the complete encoding cost, including dictionary payloads,
    # per-record trailing bytes, and additional PalmDB table entries.
    candidate_size = sum(map(len, candidate)) + len(candidate)
    candidate_size += sum(map(len, dictionaries)) + 8 * len(dictionaries)
    if dictionaries and huff_layout["total"] <= 65535 and candidate_size < sum(map(len, text_records)):
        text_records = [record + trailer for record, trailer in zip(candidate, trailers)]
        huff_records = dictionaries
        layout = huff_layout
        compression = 0x4448
    if layout["total"] > 65535:
        raise ValueError("This book is too large for one AZW3 file.")
    exth = kf8._build_exth(title, author, language, metadata=kindle_identity, cover_offset=images.cover,
                          thumb_offset=images.thumbnail, num_images=len(images.records))
    header = kf8._build_record0_kf8(
        len(text), len(text_records), exth, title, layout["first_non_text"],
        layout["chunk_idx"], layout["skel_idx"], layout["fdst_idx"],
        layout["flis_idx"], layout["fcis_idx"], first_image=layout["first_image"],
        ncx_idx=layout["ncx_idx"], guide_idx=layout["guide_idx"], flow_count=len(flow_ends),
        uid=(kindle_identity or {}).get("uid"), locale=(kindle_identity or {}).get("locale", 9),
        compression=compression, huff_idx=layout["huff_idx"], huff_count=len(huff_records),
    )
    records = [header, *text_records, *huff_records, *kf8._build_chunk_indx(chunks),
               *kf8._build_skel_indx(chunks), *ncx, *guide_records, *images.records,
               kf8._build_fdst(flow_ends), FLIS, kf8._build_fcis_kf8(len(text)), EOF]
    offset = 80 + 8 * len(records)
    offsets = []
    for record in records:
        offsets.append(offset)
        offset += len(record)
    with dest.open("wb") as output:
        kf8._write_palmdb_header(output, title, len(records), offsets)
        output.writelines(records)
