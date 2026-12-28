"""EPUB XHTML generation and archive validation."""

import html
import xml.etree.ElementTree as ET
import zipfile


XHTML = "http://www.w3.org/1999/xhtml"


def xhtml(title, body, language="zh-CN"):
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><html xmlns="{XHTML}" lang="{language}" xml:lang="{language}">'
        f'<head><title>{html.escape(title)}</title><link rel="stylesheet" href="style.css"/></head><body>{body}</body></html>'
    )


def validate_epub(path, *, source_html=False):
    import posixpath
    from urllib.parse import urlsplit, unquote
    def resource(base, value):
        return posixpath.normpath(posixpath.join(posixpath.dirname(base), unquote(urlsplit(value).path)))
    with zipfile.ZipFile(path) as z:
        def parse_member(name):
            try:
                return ET.fromstring(z.read(name))
            except ET.ParseError as error:
                if source_html and name.lower().endswith((".html", ".htm", ".xhtml")):
                    from .repair import normalize_image_tags
                    data = normalize_image_tags(z.read(name))
                    try:
                        return ET.fromstring(data)
                    except ET.ParseError:
                        if name.lower().endswith((".html", ".htm")):
                            from .repair import parse_book_xml
                            stats = {}
                            tree = parse_book_xml(data, name, stats, html=True)
                            if not stats:
                                return tree
                raise ValueError(f"Invalid XML in {name}: {error}") from error
        if z.testzip() is not None:
            raise ValueError("EPUB ZIP integrity check failed")
        first = z.infolist()[0]
        if (
            first.filename != "mimetype"
            or first.compress_type != zipfile.ZIP_STORED
            or z.read("mimetype") != b"application/epub+zip"
        ):
            raise ValueError("Invalid EPUB mimetype entry")
        names = set(z.namelist())
        container = parse_member("META-INF/container.xml")
        entry = container.find(".//{*}rootfile")
        rootfile = entry.get("full-path") if entry is not None else None
        if not rootfile:
            raise ValueError("The EPUB container has no package path.")
        if rootfile not in names:
            raise ValueError(f"The EPUB container points to a missing package: {rootfile}")
        opf = parse_member(rootfile)
        manifest = opf.findall(".//{*}manifest/{*}item")
        if len({item.get("id") for item in manifest}) != len(manifest):
            raise ValueError("Duplicate manifest ID")
        markup = {resource(rootfile, item.attrib["href"]) for item in manifest
                  if item.get("media-type") in {"application/xhtml+xml", "text/html", "image/svg+xml"}
                  and not urlsplit(item.attrib["href"]).scheme}
        items = {
            e.attrib["id"]: e.attrib for e in opf.findall(".//{*}manifest/{*}item")
        }
        for item in items.values():
            if not urlsplit(item["href"]).scheme and resource(rootfile, item["href"]) not in names:
                raise ValueError(f"Missing manifest asset: {item['href']}")
        for e in opf.findall(".//{*}spine/{*}itemref"):
            if e.attrib["idref"] not in items:
                raise ValueError("Spine refers to missing manifest item")
        documents = {
            n: parse_member(n)
            for n in names
            if n in markup or n.lower().endswith((".xhtml", ".xml", ".opf", ".ncx"))
        }
        ids = {
            name: {el.get("id") for el in root.iter()}
            for name, root in documents.items()
        }
        for name, root in documents.items():
            anchors = [el.get("id") for el in root.iter() if el.get("id")]
            if name in markup and len(set(anchors)) != len(anchors):
                raise ValueError(f"Duplicate anchor in {name}")
            for e in root.iter():
                for attr in ("href", "src", "{http://www.w3.org/1999/xlink}href"):
                    ref = e.get(attr)
                    if not ref or urlsplit(ref).scheme or urlsplit(ref).netloc:
                        continue
                    url = urlsplit(ref)
                    fragment = unquote(url.fragment)
                    target = resource(name, ref) if url.path else name
                    if target not in names:
                        raise ValueError(f"Broken link in {name}: {ref}")
                    if fragment and target in ids and fragment not in ids[target]:
                        raise ValueError(f"Broken anchor in {name}: {ref}")
        return {"status": "passed", "documents": len(documents), "assets": len(names)}
