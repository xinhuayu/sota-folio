"""Offline export of reflowable EPUB to unencrypted Kindle KFX."""
from sota_folio.cancellation import checked, run_worker

import json
import posixpath
import re
import shutil
import subprocess
from collections import Counter
from copy import copy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.parse import quote
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr
from zipfile import BadZipFile, ZipFile

from sota_folio.convert.epub.repair import CONTAINER, OPF, parse_book_xml
from sota_folio.convert.kfx.navigation import fold, prepare_navigation, verify_navigation
from sota_folio.kindle.cover import THUMBNAIL_SIZE, bounded_cover, rgb
from sota_folio.paths import RUNTIME_DIR


BOKO = RUNTIME_DIR / "boko" / "boko.exe"
FONT_OBFUSCATION = {"http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC"}


def _check_encryption(archive):
    name = "META-INF/encryption.xml"
    if name not in archive.namelist():
        return
    tree = parse_book_xml(archive.read(name), name)
    for element in tree.findall(".//{*}EncryptedData"):
        method = element.find("{*}EncryptionMethod")
        reference = element.find(".//{*}CipherReference")
        if (method is None or method.get("Algorithm") not in FONT_OBFUSCATION
                or reference is None
                or Path(reference.get("URI", "")).suffix.lower() not in {".ttf", ".otf", ".woff", ".woff2"}):
            raise ValueError("KFX export requires an EPUB with unencrypted book content.")


def check_source_epub(source):
    with ZipFile(source) as archive:
        _check_encryption(archive)


def _index_href(package_path, target, fragment):
    path = quote(posixpath.relpath(target, posixpath.dirname(package_path) or "."), safe="/")
    return path + "#" + quote(fragment, safe="") if fragment else path


def _prepare_index(archive, package_path, package, nav, ncx, read_navigation, resource):
    """Give the bundled writer its contents index beside the package."""
    package_dir = posixpath.dirname(package_path)
    tree = ET.fromstring(archive.read(ncx)) if ncx in archive.NameToInfo else None
    if tree is not None and tree.find(".//{*}navMap/{*}navPoint") is not None:
        if posixpath.dirname(ncx) == package_dir:
            return {}
        for node in tree.findall(".//{*}content[@src]"):
            path, fragment = resource(ncx, node.get("src"))
            if path is not None:
                node.set("src", _index_href(package_path, path, fragment))
    else:
        entries = read_navigation(archive, nav, None) if nav in archive.NameToInfo else []
        if not entries:
            return {}
        tree = ET.Element("ncx", {"xmlns": "http://www.daisy.org/z3986/2005/ncx/", "version": "2005-1"})
        doc_title = ET.SubElement(tree, "docTitle")
        ET.SubElement(doc_title, "text").text = package.findtext("{*}metadata/{*}title") or "Contents"
        toc = ET.SubElement(tree, "navMap")
        points = {}
        for number, entry in enumerate(entries, 1):
            target, fragment = entry.target
            if target is None or not entry.label:
                continue
            parent = entry.parent
            while parent is not None and parent + 1 not in points:
                parent = entries[parent].parent
            point = ET.SubElement(points[parent + 1] if parent is not None else toc, "navPoint", {
                "id": f"section-{number}", "playOrder": str(number)
            })
            ET.SubElement(ET.SubElement(point, "navLabel"), "text").text = entry.label
            ET.SubElement(point, "content", {"src": _index_href(package_path, target, fragment)})
            points[number] = point
    manifest = package.find("{*}manifest")
    ident = "kfx-compatible-ncx"
    reserved = {member.get("id") for member in manifest}
    while ident in reserved or posixpath.join(package_dir, ident + ".ncx") in archive.NameToInfo:
        ident += "-new"
    href = ident + ".ncx"
    ET.SubElement(manifest, f"{{{OPF}}}item", {
        "id": ident, "href": href, "media-type": "application/x-dtbncx+xml"
    })
    package.find("{*}spine").set("toc", ident)
    return {posixpath.join(package_dir, href): ET.tostring(tree, encoding="utf-8", xml_declaration=True)}

def _index_markers(data):
    """Keep empty publisher index destinations attached to visible content."""
    if b"index-creation" not in data:
        return data
    tree = ET.fromstring(data)
    for parent in tree.iter():
        leading = not (parent.text or "").strip()
        for child in parent:
            if ("index-creation" in child.get("class", "").split() and child.get("id")
                    and child.tag.endswith("}span") and not len(child) and not child.text):
                if leading and not parent.get("id") and parent.tag.endswith(("}p", "}span", "}div", "}li")):
                    parent.set("id", child.attrib.pop("id"))
                else:
                    child.text = "\u200b"
            if (child.tail or "").strip() or child.tag.endswith(("}img", "}br")) or "".join(child.itertext()).strip():
                leading = False
    return ET.tostring(tree, encoding="utf-8", xml_declaration=True)


def _kfx_authors(package):
    # The KFX backend uses only the first creator. Modify its private input only.
    metadata = package.find("{*}metadata")
    if metadata is None:
        return
    roles = {m.get("refines"): (m.text or "").strip() for m in metadata.findall("{*}meta")
             if m.get("property") == "role"}
    creators = metadata.findall("{*}creator")
    names = list(dict.fromkeys((c.text or "").strip() for c in creators
                 if roles.get("#" + c.get("id", ""), c.get(f"{{{OPF}}}role", "aut")) in ("aut", "author")
                 and (c.text or "").strip()))
    if names:
        creators[0].text = " & ".join(names)


def _prepare_epub(source, prepared):
    from sota_folio.convert.azw3.writer import read_navigation, resource

    container_name = "META-INF/container.xml"
    with ZipFile(source) as archive, ZipFile(prepared, "w") as output:
        _check_encryption(archive)
        container = ET.fromstring(archive.read(container_name))
        package_path = container.find(".//{*}rootfile").get("full-path")
        package = ET.fromstring(archive.read(package_path))
        layout = package.findtext('{*}metadata/{*}meta[@property="rendition:layout"]', "").strip()
        spine = package.findall("{*}spine/{*}itemref")
        if layout == "pre-paginated" or any(
            "rendition:layout-pre-paginated" in item.get("properties", "").split() for item in spine
        ):
            raise ValueError("KFX export currently supports reflowable books. Keep the EPUB for this fixed-layout book.")
        # The writer expects a default namespace on the EPUB container.
        canonical = (
            f'<container xmlns="{CONTAINER}" version="1.0"><rootfiles>'
            f'<rootfile full-path={quoteattr(package_path)} media-type="application/oebps-package+xml"/>'
            '</rootfiles></container>'
        ).encode("utf-8")
        manifest = package.findall("{*}manifest/{*}item")
        nav_item = next((item for item in manifest if "nav" in item.get("properties", "").split()), None)
        spine_toc = package.find("{*}spine").get("toc")
        ncx_item = next((item for item in manifest if item.get("id") == spine_toc), None)
        nav = resource(package_path, nav_item.get("href"))[0] if nav_item is not None else None
        ncx = resource(package_path, ncx_item.get("href"))[0] if ncx_item is not None else None
        added = _prepare_index(archive, package_path, package, nav, ncx, read_navigation, resource)
        replacements = {container_name: canonical, **added}
        cover, cover_paths = bounded_cover(archive, package_path, package, replacements, _index_href)
        navigation, source_samples = prepare_navigation(
            archive, package_path, package, replacements, _index_href, cover_paths
        )
        _kfx_authors(package)
        replacements[package_path] = ET.tostring(package, encoding="utf-8", xml_declaration=True)
        for entry in checked(archive.infolist()):
            data = replacements.pop(entry.filename) if entry.filename in replacements else archive.read(entry)
            if data is not None:
                if entry.filename.lower().endswith((".xhtml", ".html", ".htm")):
                    data = _index_markers(data)
                output.writestr(copy(entry), data)
        for filename, data in replacements.items():
            output.writestr(filename, data)
        entries = read_navigation(archive, nav, ncx)
        labels = [" ".join(entry.label.split()) for entry in entries if entry.label]
        navigation["_outline"] = [(fold(entry.label), entry[2]) for entry in entries]
        # Publishers may truncate the visible TOC while retaining deeper NCX levels.
        if entries and nav and ncx and ncx in archive.NameToInfo:
            try:
                full = read_navigation(archive, None, ncx)
            except ET.ParseError:
                full = []
            if _deeper_outline(entries, full):
                navigation["_expanded_outline"] = [(fold(e.label), e.depth) for e in full]
        title = package.findtext("{*}metadata/{*}title", "")
        author = package.findtext("{*}metadata/{*}creator", "")
        return labels, navigation, source_samples, cover, (title, author)


def _deeper_outline(entries, full):
    if not entries or len(full) <= len(entries):
        return False
    depth = max(e.depth for e in entries)
    def key(entry):
        return entry.target, fold(entry.label), entry.depth
    return [key(e) for e in entries] == [key(e) for e in full if e.depth <= depth]


def _run(*args, link_warnings=None):
    if not BOKO.is_file():
        raise FileNotFoundError("KFX needs the bundled boko writer. Extract the complete portable package.")
    try:
        result = run_worker(
            [str(BOKO), *map(str, args)], cwd=BOKO.parent,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace", timeout=300,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise ValueError("KFX conversion exceeded five minutes.") from None
    if result.returncode:
        detail = (result.stderr.strip() or result.stdout.strip())[-1200:]
        raise ValueError("The KFX writer could not process this book. " + detail)
    if link_warnings is not None:
        prefix = "warning: unresolved KFX link removed: "
        link_warnings.extend(
            "KFX removed an unresolved link from " + line.removeprefix(prefix)
            for line in result.stderr.splitlines() if line.startswith(prefix)
        )
    return result.stdout


def inspect_kfx(path):
    """Read the KFX container's DRM setting and check its reading order."""
    with Path(path).open("rb") as stream:
        if stream.read(4) != b"CONT":
            raise ValueError("The KFX writer did not produce a standalone KFX container.")
    info = _run("kfx-dump", "--field", "container", path)
    if not re.search(r"^bcDRMScheme:\s*0\s*$", info, re.MULTILINE):
        raise ValueError("The KFX container could not be verified as unencrypted.")
    details = json.loads(_run("info", "--json", path))
    if not details.get("spine"):
        raise ValueError("The generated KFX has no reading order.")
    return details


def _embedded_cover(epub):
    from sota_folio.convert.azw3.writer import resource

    with ZipFile(epub) as archive:
        container = ET.fromstring(archive.read("META-INF/container.xml"))
        package_path = container.find(".//{*}rootfile").attrib["full-path"]
        package = ET.fromstring(archive.read(package_path))
        legacy_ids = {node.get("content") for node in package.findall('{*}metadata/{*}meta[@name="cover"]')}
        covers = [node for node in package.findall("{*}manifest/{*}item")
                  if "cover-image" in node.get("properties", "").split() or node.get("id") in legacy_ids]
        if len(covers) != 1:
            raise ValueError("The KFX cover image could not be identified.")
        cover_path, _ = resource(package_path, covers[0].get("href"))
        return archive.read(cover_path)


def make_kindle_thumbnail(source, work):
    """Build a Kindle Library JPEG from the KFX's designated embedded cover."""
    from PIL import Image

    info = _run("kfx-dump", "--field", "metadata", source)
    fields = dict(re.findall(r"^ *(content_id|cde_content_type|cover_image):[ \t]*([^\r\n]+)", info, re.MULTILINE))
    content_id = fields.get("content_id", "").strip()
    content_type = fields.get("cde_content_type", "").strip()
    if not fields.get("cover_image", "").strip():
        return None
    if content_type not in {"EBOK", "PDOC"} or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", content_id):
        raise ValueError("The KFX cover has no usable Kindle thumbnail identifier.")

    extracted = work / "cover-source.epub"
    _run("convert", "--quiet", source, extracted)
    payload = _embedded_cover(extracted)
    target = work / f"thumbnail_{content_id}_{content_type}_portrait.jpg"
    with Image.open(BytesIO(payload)) as embedded:
        thumbnail = rgb(embedded)
        thumbnail.thumbnail(THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
        thumbnail.save(target, format="JPEG", quality=90, optimize=True, progressive=False)
    with Image.open(target) as check:
        check.load()
    return target


def _contents_labels(entries):
    for entry in entries:
        yield " ".join(entry["title"].split())
        yield from _contents_labels(entry.get("children", []))


def _retain_contents_anchors(source, destination, missing):
    """Keep referenced empty anchors in the reading stream for one retry."""
    from sota_folio.convert.azw3.writer import read_navigation, resource

    with ZipFile(source) as archive:
        path = ET.fromstring(archive.read("META-INF/container.xml")).find(".//{*}rootfile").get("full-path")
        package = ET.fromstring(archive.read(path))
        manifest = {item.get("id"): item for item in package.findall("{*}manifest/{*}item")}
        resolved = {ident: resource(path, item.get("href"))[0] for ident, item in manifest.items()}
        spine = package.find("{*}spine")
        nav = next((resolved[ident] for ident, item in manifest.items()
                    if "nav" in item.get("properties", "").split()), None)
        ncx = resolved.get(spine.get("toc"))
        in_spine = {resolved.get(item.get("idref")) for item in spine}
        targets = {}
        for (chapter, anchor), label, _, _ in read_navigation(archive, nav, ncx):
            if chapter in in_spine and label and " ".join(label.split()) in missing:
                targets.setdefault(chapter, set()).add(anchor)

        replacements = {}
        for chapter, anchors in targets.items():
            tree = ET.fromstring(archive.read(chapter))
            body = tree.find("{*}body")
            if body is None:
                continue
            parents = {child: parent for parent in body.iter() for child in parent}
            changed = False
            for node in list(body.iter()):
                anchor = node.get("id")
                if anchor not in anchors:
                    continue
                marker = ET.Element("{http://www.w3.org/1999/xhtml}span", {"id": anchor})
                marker.text = "\u200b"
                if node is body:
                    del body.attrib["id"]
                    marker.tail, body.text = body.text, None
                    body.insert(0, marker)
                    changed = True
                elif (not len(node) and not (node.text or "").strip() and not node.get("href")
                      and node.tag.rsplit("}", 1)[-1] in {"a", "span", "div", "p", "h1", "h2", "h3", "h4", "h5", "h6"}):
                    marker.tail = node.tail
                    parent = parents[node]
                    parent[list(parent).index(node)] = marker
                    changed = True
            if not "".join(body.itertext()).strip().strip("\u200b\ufeff").strip():
                # The KFX writer may skip navigation in a section with no text,
                # including chapters that contain scanned illustrations only.
                marker = ET.Element("{http://www.w3.org/1999/xhtml}p", {
                    "style": "font-size:1px;line-height:0;margin:0;padding:0"
                })
                marker.text = "\u200b"
                body.insert(0, marker)
                changed = True
            if changed:
                replacements[chapter] = ET.tostring(tree, encoding="utf-8", xml_declaration=True)
        if not replacements:
            return False
        with ZipFile(destination, "w") as retry:
            for entry in checked(archive.infolist()):
                data = replacements[entry.filename] if entry.filename in replacements else archive.read(entry)
                retry.writestr(copy(entry), data)
    return True


def _retry_contents_match(original, retry, work):
    """Require identical reading text and artwork before taking a retry."""
    from sota_folio.convert.azw3.writer import resource

    def signature(book, path):
        _run("convert", "--quiet", book, path)
        with ZipFile(path) as archive:
            package_path = ET.fromstring(archive.read("META-INF/container.xml")).find(
                ".//{*}rootfile"
            ).get("full-path")
            package = ET.fromstring(archive.read(package_path))
            assets = {}
            images = Counter()
            for item in package.findall("{*}manifest/{*}item"):
                member = resource(package_path, item.get("href"))[0]
                assets[item.get("id")] = member
                if item.get("media-type", "").startswith("image/"):
                    images[sha256(archive.read(member)).digest()] += 1
            chapters = []
            for item in package.findall("{*}spine/{*}itemref"):
                body = ET.fromstring(archive.read(assets[item.get("idref")])).find("{*}body")
                chapters.append("".join(body.itertext()).replace("\u200b", "") if body is not None else "")
            return tuple("".join(chapter.split()) for chapter in chapters), images

    try:
        return signature(original, work / "before-anchor-retry.epub") == signature(
            retry, work / "after-anchor-retry.epub"
        )
    except (ValueError, OSError, KeyError, AttributeError, ET.ParseError):
        return False

def _library_warnings(expected, metadata):
    """Check the fields the Library reads, independently of the filename."""
    import unicodedata

    def normalized(value):
        return " ".join(unicodedata.normalize("NFC", value or "").split())

    warnings = []
    authors = metadata.get("authors") or []
    author = authors if isinstance(authors, str) else " & ".join(authors)
    for field, original, saved in zip(("title", "author"), expected, (metadata.get("title"), author)):
        value = normalized(saved)
        if not value or re.fullmatch(r"<[0-9a-fA-F\s]+>", value) or any(
                unicodedata.category(c) == "Co" or c == "\ufffd" for c in value):
            warnings.append(f"The saved KFX Library {field} is missing or contains unreadable characters.")
        elif normalized(original) != value:
            warnings.append(f"The saved KFX Library {field} differs from the prepared book. Check before transfer.")
    return warnings


def clear_generated_families(path):
    """Remove font-family defaults synthesized by the writer, e.g. for preformatted text."""
    from sota_folio.kindle.kfx_repair import _container, _rewrite, _sized, PREFIX, _var_uint
    data = path.read_bytes()
    edits = {}
    for index, entry in enumerate(_container(data)[2]):
        if entry.kind not in (157, 538):
            continue
        start = entry.start + len(PREFIX)
        record = data[start:start + entry.length - len(PREFIX)]
        size = record[4] & 15
        size, pos = _var_uint(record, 5) if size == 14 else (size, 5)
        if record[4] >> 4 != 13 or pos + size != len(record):
            raise ValueError("Unexpected KFX style structure.")
        original_size = size
        body = bytearray()
        while pos < len(record):
            begin = pos
            key, pos = _var_uint(record, pos)
            kind, size = divmod(record[pos], 16)
            pos += 1
            if size == 14:
                size, pos = _var_uint(record, pos)
            elif size == 15 or kind == 1:
                size = 0
            pos += size
            if pos > len(record):
                raise ValueError("Truncated KFX style field.")
            if key != 11:
                body.extend(record[begin:pos])
        if len(body) != original_size:
            edits[index] = record[:4] + _sized(222, bytes(body))
    if edits:
        path.write_bytes(_rewrite(data, edits))
    return len(edits)




def write_kfx(source, destination, work, *, keep_embedded_fonts=False, high_quality_images=False, grayscale=False, adaptive_ink=False, keep_color_cover=False, fit_screen=False, standard_jpegs=False, extra_lossless=False):
    from PIL import Image

    prepared = work / "kfx-source.epub"
    generated = work / "generated.kfx"
    with ZipFile(source) as original:
        has_svg = any(
            re.search(rb"<(?:[\w.-]+:)?svg[\s/>]|image/svg\+xml", original.read(name), re.I)
            for name in original.namelist() if name.lower().endswith((".opf", ".xhtml", ".html", ".htm"))
        )
    svg_warning = None
    if has_svg:
        from sota_folio.convert.epub.jpeg import convert_epub_images
        rasterized = work / "kfx-raster.epub"
        try:
            convert_epub_images(source, rasterized, svg_only=True)
        except (ValueError, RuntimeError, ET.ParseError, KeyError):
            svg_warning = "SVG conversion was incomplete. Check original vector artwork on the reader."
        else:
            source = rasterized
    labels, navigation, source_samples, cover, expected_metadata = _prepare_epub(source, prepared)
    source_entries = Counter(labels)
    # Verify the original reading order before optimizing artwork.
    link_warnings = []
    _run("convert", "--quiet", prepared, generated, link_warnings=link_warnings)
    details = inspect_kfx(generated)
    actual_entries = list(_contents_labels(details.get("toc", [])))
    missing = source_entries - Counter(actual_entries)
    recovered = 0
    if missing:
        retry_source, retry_book = work / "kfx-retained-anchors.epub", work / "kfx-retry.kfx"
        if _retain_contents_anchors(prepared, retry_source, missing):
            retry_warnings = []
            try:
                _run("convert", "--quiet", retry_source, retry_book, link_warnings=retry_warnings)
                retry_details = inspect_kfx(retry_book)
            except ValueError:
                retry_details = None
            if retry_details is not None:
                retry_entries = list(_contents_labels(retry_details.get("toc", [])))
                retry_missing = source_entries - Counter(retry_entries)
                if (retry_missing < missing and len(details["spine"]) == len(retry_details["spine"])
                        and _retry_contents_match(generated, retry_book, work)):
                    recovered = missing.total() - retry_missing.total()
                    prepared = retry_source
                    generated, details, actual_entries, missing = retry_book, retry_details, retry_entries, retry_missing
                    link_warnings = retry_warnings
    if not keep_embedded_fonts:
        clear_generated_families(generated)
    result = {
        "status": "passed", "format": "KFX", "drm_scheme": 0, "sections": len(details["spine"]),
        "contents_entries": len(actual_entries), "missing_contents_entries": list(missing.elements()),
        "contents_entries_recovered": recovered,
        "link_warnings": link_warnings,
    }
    if high_quality_images or grayscale or adaptive_ink or fit_screen or standard_jpegs or extra_lossless:
        from sota_folio.convert.kfx.images import compress_kfx_images

        compact = work / "kfx-optimized.kfx"
        report = compress_kfx_images(generated, compact, high_quality=high_quality_images, grayscale=grayscale, adaptive_ink=adaptive_ink, keep_color_cover=keep_color_cover, fit_screen=fit_screen, standard_jpegs=standard_jpegs, extra_lossless=extra_lossless)
        result["image_optimization"] = {
            "bytes_saved": report["original_bytes"] - report["output_bytes"],
            "jpeg_images": report["jpeg_images"], "lossless_images": report["optimized_images"],
        }
        if extra_lossless and not report.get("skipped"):
            for key in ("extra_lossless_bytes", "extra_lossless_images"):
                result["image_optimization"][key] = report[key]
        elif standard_jpegs and not extra_lossless:
            result["image_optimization"]["standard_jpegs"] = report.get("standard_jpegs", 0)
        if fit_screen:
            result["image_optimization"]["resized_images"] = report.get("resized_images", 0)
        if adaptive_ink:
            result["image_optimization"]["ink_images"] = report.get("ink_images", 0)
        if grayscale:
            result["image_optimization"]["grayscale_images"] = report.get("grayscale_images", 0)
            result["image_warnings"] = report["warnings"]
            if report.get("skipped") and not (keep_color_cover and report["skipped"].startswith("No smaller copy")):
                result["image_warnings"].append("Original images kept. " + report["skipped"])
        if not report.get("skipped"):
            generated = compact
            details = inspect_kfx(generated)
    result["metadata_warnings"] = _library_warnings(expected_metadata, details.get("metadata") or {})
    roundtrip = work / "verified-kfx.epub"
    try:
        _run("convert", "--quiet", generated, roundtrip)
        navigation["issues"] = verify_navigation(
            roundtrip, details, source_samples, expected_outline=navigation.pop("_outline", None),
            expanded_outline=navigation.pop("_expanded_outline", None),
            source_mathml_equations=navigation["source_mathml_equations"],
            source_mathml_inline=navigation["source_mathml_inline"],
            source_mathml_display=navigation["source_mathml_display"],
        )
    except (ValueError, OSError, KeyError, AttributeError, ET.ParseError) as error:
        navigation["issues"] = ["Could not check the saved KFX reading order and links: " + str(error)]
    from .positions import DumpUnavailable, check_positions, preview_trees
    try:
        navigation.update(check_positions(generated, preview_trees(roundtrip), prepared=prepared))
    except DumpUnavailable as error:
        # A missing optional diagnostic is different from a confirmed bad target.
        navigation["position_notice"] = str(error)
    except (ValueError, OSError, KeyError, IndexError, TypeError, ET.ParseError, BadZipFile) as error:
        navigation["issues"].append("Could not verify native KFX link positions: " + str(error))
    if svg_warning:
        navigation["issues"].append(svg_warning)
    result["navigation"] = navigation
    result["cover"] = cover
    try:
        payload = _embedded_cover(roundtrip)
        with Image.open(BytesIO(payload)) as artwork:
            artwork.load()
            if artwork.format != "JPEG":
                raise ValueError("The embedded cover is not a JPEG.")
    except (OSError, ValueError, KeyError, AttributeError, ET.ParseError, BadZipFile, Image.DecompressionBombError) as error:
        result["cover_warning"] = "Could not verify the saved KFX cover image: " + str(error)
    if result["metadata_warnings"] or navigation["issues"] or missing or link_warnings or result.get("cover_warning"):
        result["status"] = "needs review"
    shutil.copyfile(generated, destination)
    return result



