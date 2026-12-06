"""Keep Kindle covers readable and small enough for the e-reader."""

from base64 import b64encode
from copy import copy
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path, PurePosixPath
from urllib.parse import unquote
import re
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image, ImageDraw, ImageFont, ImageOps

from sota_folio.convert.epub.repair import COVER_FILENAME, COVER_LABELS, OPF, XHTML, XLINK_HREF
from sota_folio.convert.azw3.writer import read_xhtml, resource


COVER_SIZE = (1600, 2560)
COVER_BYTES = 1024 * 1024
THUMBNAIL_SIZE = (330, 500)


def rgb(image):
    rgba = ImageOps.exif_transpose(image).convert("RGBA")
    background = Image.new("RGB", rgba.size, "white")
    background.paste(rgba, mask=rgba.getchannel("A"))
    return background


def cover_image(data, media):
    if media == "image/svg+xml":
        tree = ET.fromstring(data)
        if any(node.tag.rsplit("}", 1)[-1] in {"script", "foreignObject"} or
               any(not value.startswith(("#", "data:")) for attr, value in node.attrib.items()
                   if attr.rsplit("}", 1)[-1] == "href")
               for node in tree.iter()):
            raise ValueError("The cover SVG references external or unsupported content.")
        if re.search(rb"(?i)url\s*\(\s*['\"]?(?!#|data:)|@import", data):
            raise ValueError("The cover SVG references an external style.")
        import pymupdf
        with pymupdf.open(stream=data, filetype="svg") as document:
            page = document[0]
            scale = min(1600 / page.rect.width, 2560 / page.rect.height)
            pixmap = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=True)
            return rgb(Image.frombytes("RGBA", (pixmap.width, pixmap.height), pixmap.samples))
    with Image.open(BytesIO(data)) as image:
        return rgb(image)


def text_cover(title, author):
    image = Image.new("RGB", (1200, 1800), (245, 241, 230))
    draw = ImageDraw.Draw(image)
    fonts = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"
    preferred = ("msyh.ttc", "simsun.ttc", "YuGothR.ttc", "segoeui.ttf") if any(
        "\u2e80" <= c <= "\uffef" for c in title + author
    ) else ("segoeui.ttf", "arial.ttf")
    font_path = next((path for name in preferred if (path := fonts / name).is_file()), None)

    def wrap(value, font):
        lines, line = [], ""
        for character in value:
            if line and draw.textlength(line + character, font=font) > 960:
                lines.append(line.strip())
                line = ""
            line += character
        return "\n".join([*lines, line.strip()])

    draw.rectangle((92, 96, 1108, 1704), outline=(46, 61, 73), width=5)
    for size in (78, 64, 52, 40, 32):
        font = ImageFont.truetype(str(font_path), size) if font_path else ImageFont.load_default(size)
        heading = wrap(title, font)
        extent = draw.multiline_textbbox((0, 0), heading, font=font, spacing=18)
        if extent[3] < 1000:
            break
    draw.multiline_text((600, 390), heading, font=font, fill=(30, 41, 49), anchor="ma", align="center", spacing=18)
    author_font = ImageFont.truetype(str(font_path), 34) if font_path else ImageFont.load_default(34)
    draw.multiline_text((600, max(1200, 455 + extent[3])), wrap(author, author_font),
                        font=author_font, fill=(50, 60, 68), anchor="ma", align="center", spacing=10)
    return image


def bounded_jpeg(image):
    image.thumbnail(COVER_SIZE, Image.Resampling.LANCZOS)
    while True:
        for quality in (94, 90, 86, 82):
            stream = BytesIO()
            image.save(stream, "JPEG", quality=quality, subsampling=0, optimize=True, progressive=False)
            if stream.tell() <= COVER_BYTES:
                return stream.getvalue(), image.size
        image.thumbnail(tuple(max(1, int(value * .85)) for value in image.size), Image.Resampling.LANCZOS)


def verify_azw3_thumbnail(sections, header):
    metadata = header.getMetaData()
    try:
        cover = header.firstresource + int(metadata["CoverOffset"][0])
        thumbnail = header.firstresource + int(metadata["ThumbOffset"][0])
        if not header.firstresource <= cover < thumbnail < sections.num_sections:
            raise ValueError("Invalid cover or thumbnail record.")
        payload = sections.loadSection(thumbnail)
        with Image.open(BytesIO(payload)) as art:
            art.load()
            if (art.format != "JPEG" or art.mode != "RGB"
                    or art.width > THUMBNAIL_SIZE[0] or art.height > THUMBNAIL_SIZE[1]):
                raise ValueError("Invalid thumbnail JPEG.")
            return {"status": "embedded", "width": art.width, "height": art.height, "bytes": len(payload)}
    except (KeyError, IndexError, OSError, ValueError) as error:
        raise ValueError("The generated AZW3 is missing a usable embedded cover thumbnail.") from error


def set_cover_metadata(package, item, *, kindle=False):
    """Use the cover declaration understood by the EPUB's version."""
    manifest = package.find("{*}manifest")
    metadata = package.find("{*}metadata")
    for declared in manifest:
        properties = [value for value in declared.get("properties", "").split() if value != "cover-image"]
        if declared is item and (kindle or package.get("version", "").startswith("3")):
            properties.append("cover-image")
        if properties:
            declared.set("properties", " ".join(properties))
        else:
            declared.attrib.pop("properties", None)
    for node in metadata.findall('{*}meta[@name="cover"]'):
        metadata.remove(node)
    ET.SubElement(metadata, f"{{{OPF}}}meta", {"name": "cover", "content": item.get("id")})


def bounded_cover(archive, package_path, package, replacements, relative, *, preserve_artwork=False):
    manifest = package.find("{*}manifest")
    metadata = package.find("{*}metadata")
    meta = metadata.findall('{*}meta[@name="cover"]')
    ids = {node.get("content") for node in meta}
    marked = [item for item in manifest if item.get("id") in ids or
              "cover-image" in item.get("properties", "").split()]
    named = []
    guide = package.find("{*}guide")
    cover_paths = {resource(package_path, node.get("href", ""))[0] for node in list(guide or ())
                   if node.get("type", "").casefold() == "cover"}
    for item in manifest:
        path = resource(package_path, item.get("href", ""))[0]
        if path in archive.NameToInfo and "nav" in item.get("properties", "").split():
            nav = read_xhtml(archive.read(path))
            for link in nav.findall(".//{*}a[@href]"):
                roles = link.get("{http://www.idpf.org/2007/ops}type", "").split()
                title = " ".join("".join(link.itertext()).split()).casefold()
                if "cover" in roles or title in COVER_LABELS:
                    cover_paths.add(resource(path, link.get("href"))[0])
        media = item.get("media-type", "")
        if not path:
            continue
        if media.startswith("image/") and COVER_FILENAME.search(PurePosixPath(path).stem):
            named.append(item)
        if media in {"application/xhtml+xml", "text/html"} and COVER_FILENAME.search(PurePosixPath(path).stem):
            cover_paths.add(path)
    idrefs = {item.get("id"): item for item in manifest}
    toc_item = idrefs.get(package.find("{*}spine").get("toc"))
    if toc_item is not None:
        toc_path, _ = resource(package_path, toc_item.get("href", ""))
        if toc_path in archive.NameToInfo:
            toc = ET.fromstring(archive.read(toc_path))
            for point in toc.findall(".//{*}navPoint"):
                title = (point.findtext("{*}navLabel/{*}text") or "").strip().casefold()
                content = point.find("{*}content[@src]")
                if title in COVER_LABELS and content is not None:
                    cover_paths.add(resource(toc_path, content.get("src"))[0])
    cover_docs = {}
    for path in sorted(path for path in cover_paths if path in archive.NameToInfo):
        tree = read_xhtml(archive.read(path))
        body = tree.find("{*}body")
        if body is not None:
            candidates = [(node, attr) for node in body.iter()
                          for attr in ("src", "href", XLINK_HREF)
                          if node.tag.rsplit("}", 1)[-1] in {"img", "image"} and node.get(attr)]
            if len(candidates) == 1:
                cover_docs[path] = (tree, *candidates[0])
    images = {resource(package_path, item.get("href", ""))[0]: item for item in manifest
              if item.get("media-type", "").startswith("image/")}
    for path, (_, node, attr) in cover_docs.items():
        target, _ = resource(path, node.get(attr))
        if target in images:
            named.append(images[target])

    image = None
    original = None
    old_path = None
    kept = None
    for candidate in dict.fromkeys([*marked, *named]):
        old_path, _ = resource(package_path, candidate.get("href", ""))
        media = candidate.get("media-type", "")
        if not media.startswith("image/") or old_path not in archive.NameToInfo:
            continue
        original = archive.read(old_path)
        try:
            if preserve_artwork:
                image = cover_image(original, media)
            elif media == "image/jpeg" and len(original) <= COVER_BYTES:
                with Image.open(BytesIO(original)) as decoded:
                    if decoded.format == "JPEG" and decoded.mode == "RGB" and decoded.width <= COVER_SIZE[0] \
                            and decoded.height <= COVER_SIZE[1] and decoded.getexif().get(274, 1) == 1:
                        decoded.load()
                        if marked == [candidate]:
                            kept = {"action": "kept", "width": decoded.width, "height": decoded.height,
                                    "bytes": len(original)}
            if kept is None and image is None:
                image = cover_image(original, media)
        except (OSError, ValueError, RuntimeError, ET.ParseError, Image.DecompressionBombError, ZeroDivisionError):
            continue
        break

    metadata_changed = False
    if preserve_artwork and image is not None:
        path = old_path
        item = images[path]
        legacy_ids = [node.get("content") for node in meta]
        properties = [entry for entry in manifest if "cover-image" in entry.get("properties", "").split()]
        epub3 = package.get("version", "").startswith("3")
        metadata_changed = (legacy_ids not in ([], [item.get("id")])
                            or properties != ([item] if epub3 else [])
                            or (not epub3 and not legacy_ids))
        if metadata_changed:
            set_cover_metadata(package, item)
        report = {"action": "metadata repaired" if metadata_changed else "kept",
                  "width": image.width, "height": image.height, "bytes": len(original)}
    elif kept:
        path = old_path
        report = kept
    else:
        title = " ".join((metadata.findtext("{*}title") or "Untitled").split())
        author = ", ".join(text for item in metadata.findall("{*}creator") if (text := (item.text or "").strip()))
        generated = image is None
        if generated:
            image = text_cover(title[:280], (author or "Unknown")[:160])
            old_path = None
        jpeg, (width, height) = bounded_jpeg(image)
        # A dedicated JPEG can be replaced in place. Preserve higher-resolution art
        # if the cover is also referenced by any other page, stylesheet or SVG.
        shared = old_path and any(
            PurePosixPath(old_path).name.casefold() in unquote(archive.read(name).decode("utf-8", "replace")).casefold()
            for name in archive.namelist()
            if name != package_path and name not in cover_docs
            and PurePosixPath(name).suffix.lower() in {".html", ".htm", ".xhtml", ".svg", ".css"}
        )
        if old_path and not shared and PurePosixPath(old_path).suffix.lower() in {".jpg", ".jpeg"}:
            path = old_path
            item = images[old_path]
            ident = item.get("id")
            item.set("media-type", "image/jpeg")
        else:
            directory = PurePosixPath(package_path).parent
            ident = "kindle-cover-jpeg"
            reserved = {item.get("id") for item in manifest}
            while ident in reserved or (directory / f"{ident}.jpg").as_posix() in archive.NameToInfo:
                ident += "-new"
            path = (directory / f"{ident}.jpg").as_posix()
            item = ET.SubElement(manifest, f"{{{OPF}}}item", {
                "id": ident, "href": f"{ident}.jpg", "media-type": "image/jpeg",
            })
            if old_path and not shared:
                manifest.remove(images[old_path])
                replacements[old_path] = None
        set_cover_metadata(package, item, kindle=not preserve_artwork)
        replacements[path] = jpeg
        report = {"action": "generated" if generated else "optimized", "width": width,
                  "height": height, "bytes": len(jpeg)}
    def page_jpeg(payload):
        directory = PurePosixPath(package_path).parent
        ident = "kindle-cover-page-" + sha256(payload).hexdigest()[:12]
        filename = (directory / f"{ident}.jpg").as_posix()
        if replacements.get(filename) == payload:
            return filename
        reserved = {item.get("id") for item in manifest}
        while ident in reserved or filename in archive.NameToInfo:
            ident += "-new"
            filename = (directory / f"{ident}.jpg").as_posix()
        ET.SubElement(manifest, f"{{{OPF}}}item", {
            "id": ident, "href": f"{ident}.jpg", "media-type": "image/jpeg",
        })
        replacements[filename] = payload
        return filename

    adjusted = 0
    for document, (tree, node, attr) in cover_docs.items():
        target, _ = resource(document, node.get(attr))
        if preserve_artwork:
            if target is None or target == path:
                continue
            if target in images and target in archive.NameToInfo:
                try:
                    cover_image(archive.read(target), images[target].get("media-type"))
                except (OSError, ValueError, RuntimeError, ET.ParseError, Image.DecompressionBombError, ZeroDivisionError):
                    pass
                else:
                    continue
            node.set(attr, relative(document, path, ""))
            replacements[document] = ET.tostring(tree, encoding="utf-8", xml_declaration=True)
            adjusted += 1
            continue
        target_path = path if target == old_path or target not in images else target
        if target_path != path and target_path in archive.NameToInfo:
            art = images[target_path]
            payload = archive.read(target_path)
            try:
                with Image.open(BytesIO(payload)) as existing:
                    compatible = (existing.format == "JPEG" and existing.mode == "RGB"
                                  and existing.width <= COVER_SIZE[0] and existing.height <= COVER_SIZE[1]
                                  and len(payload) <= COVER_BYTES and existing.getexif().get(274, 1) == 1)
                if not compatible:
                    raise ValueError("Resize the cover page artwork.")
            except (OSError, ValueError):
                try:
                    payload, _ = bounded_jpeg(cover_image(payload, art.get("media-type")))
                except (OSError, ValueError, RuntimeError, ET.ParseError, Image.DecompressionBombError, ZeroDivisionError):
                    target_path = path
                else:
                    target_path = page_jpeg(payload)
        changed = target_path != target
        if changed:
            node.set(attr, relative(document, target_path, ""))
        parents = {child: parent for parent in tree.iter() for child in parent}
        svg = node
        while svg in parents and svg.tag != "{http://www.w3.org/2000/svg}svg":
            svg = parents[svg]
        if svg in parents and svg.tag == "{http://www.w3.org/2000/svg}svg":
            simple = all(part.tag.rsplit("}", 1)[-1] in {"svg", "image", "title", "desc"} for part in svg.iter()) and not node.get("transform")
            if not simple:
                previous_href = node.get(attr)
                artwork = replacements.get(target_path)
                if artwork is None:
                    artwork = archive.read(target_path)
                media = images[target_path].get("media-type") if target_path in images else "image/jpeg"
                node.set(attr, f"data:{media};base64," + b64encode(artwork).decode("ascii"))
                try:
                    rendered, _ = bounded_jpeg(cover_image(ET.tostring(svg), "image/svg+xml"))
                    target_path = page_jpeg(rendered)
                except (OSError, ValueError, RuntimeError, ET.ParseError, ZeroDivisionError):
                    node.set(attr, previous_href)
                    if changed:
                        replacements[document] = ET.tostring(tree, encoding="utf-8", xml_declaration=True)
                        adjusted += 1
                    continue
            parent = parents[svg]
            wrapper = ET.Element(f"{{{XHTML}}}div", {"style": "text-align:center"})
            wrapper.tail = svg.tail
            anchors = dict.fromkeys(part.get("id") for part in svg.iter() if part.get("id"))
            for anchor in anchors:
                ET.SubElement(wrapper, f"{{{XHTML}}}span", {"id": anchor}).text = "\u200b"
            title = metadata.findtext("{*}title") or "Cover"
            ET.SubElement(wrapper, f"{{{XHTML}}}img", {"src": relative(document, target_path, ""), "alt": title,
                                                      "style": "max-width:100%;height:auto"})
            parent[list(parent).index(svg)] = wrapper
            changed = True
        if changed:
            replacements[document] = ET.tostring(tree, encoding="utf-8", xml_declaration=True)
            adjusted += 1
    if adjusted:
        report["pages_repaired"] = adjusted
    return report, cover_paths


def prepare_epub_cover(source, destination, relative, *, preserve_artwork=False):
    """Verify and declare cover art before creating reader-specific output."""
    from shutil import copyfile

    with ZipFile(source) as archive:
        container = ET.fromstring(archive.read("META-INF/container.xml"))
        package_path = container.find(".//{*}rootfile").get("full-path")
        package = ET.fromstring(archive.read(package_path))
        replacements = {}
        report, _ = bounded_cover(archive, package_path, package, replacements, relative,
                                  preserve_artwork=preserve_artwork)
        if replacements or report["action"] != "kept":
            replacements[package_path] = ET.tostring(package, encoding="utf-8", xml_declaration=True)
            with ZipFile(destination, "w", compression=ZIP_DEFLATED) as output:
                for entry in archive.infolist():
                    data = replacements.pop(entry.filename) if entry.filename in replacements else archive.read(entry)
                    if data is not None:
                        output.writestr(copy(entry), data)
                for path, data in replacements.items():
                    output.writestr(path, data)
            return report
    copyfile(source, destination)
    return report
