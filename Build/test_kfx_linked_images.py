"""The bundled KFX writer preserves image bytes and native image hyperlinks."""
from collections import Counter
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

from PIL import Image, ImageDraw

from sota_folio.convert.kfx.writer import _run, make_kindle_thumbnail, write_kfx
from sota_folio.convert.azw3.writer import resource
from sota_folio.convert.epub.structure import validate_epub

HTML = "http://www.w3.org/1999/xhtml"
EPUB = "http://www.idpf.org/2007/ops"

def make_epub(path, linked_only=False):
    with TemporaryDirectory() as folder:
        files = Path(folder)
        for name, label in (("diagram", "Axis 4"), ("table", "Mean: 5.21"), ("note", "Note")):
            img = Image.new("RGB", (190, 70), "white")
            draw = ImageDraw.Draw(img)
            draw.rectangle((2, 2, 187, 67), outline="black")
            draw.text((22, 23), label, fill="black")
            img.save(files / f"{name}.png")
        coveronly = '<p><a href="notes.xhtml#item"><img src="note.png" alt="Linked graphic"/></a></p>'
        illustration = '''<h1 id="chapter">Images inside inline elements</h1>
        <p>Before <span style="color: #204060"><img src="diagram.png" alt="Axis labels"/></span> after.</p>
        <p>Linked note: <a href="notes.xhtml#item"><sup><span><img id="note-pic" src="note.png" alt="Tap for note"/></span></sup></a> after the note icon.</p>
        <p><a href="https://example.org/table?a=1&amp;b=2">part before <strong><img src="table.png" alt="Statistic"/></strong> part after</a>.</p>
        <p>Repeated icon: <a href="notes.xhtml#another"><img src="note.png" alt="Another note"/></a>.</p>'''
        notes = '''<h1 id="notes">Notes</h1><p id="item">The first desired destination.</p>
                    <p id="another">A different note to catch an incorrect destination.</p>'''
        def doc(title, body):
            return f'<html xmlns="{HTML}" xmlns:epub="{EPUB}"><head><title>{title}</title></head><body>{body}</body></html>'
        nav = f'<nav epub:type="toc"><ol><li><a href="body.xhtml">Chapter</a></li><li><a href="notes.xhtml">Notes</a></li></ol></nav>'
        package = '''<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="uid" version="3.0">
        <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Linked images in KFX</dc:title><dc:creator>Test</dc:creator><dc:identifier id="uid">urn:uuid:96cae68c-0ba5-442c-8d37-7f9484405b0b</dc:identifier><dc:language>en</dc:language><meta property="dcterms:modified">2026-11-29T00:00:00Z</meta></metadata>
        <manifest><item id="a" href="body.xhtml" media-type="application/xhtml+xml"/><item id="b" href="notes.xhtml" media-type="application/xhtml+xml"/>
        <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
        <item id="chart" href="diagram.png" media-type="image/png"/><item id="table" href="table.png" media-type="image/png"/><item id="note" href="note.png" media-type="image/png"/></manifest>
        <spine><itemref idref="a"/><itemref idref="b"/></spine></package>'''
        container = '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
        with ZipFile(path, "x", compression=ZIP_DEFLATED) as zipped:
            zipped.writestr("mimetype", "application/epub+zip", compress_type=0)
            zipped.writestr("META-INF/container.xml", container)
            zipped.writestr("OEBPS/content.opf", package)
            zipped.writestr("OEBPS/nav.xhtml", doc("Contents", nav))
            zipped.writestr("OEBPS/body.xhtml", doc("Chapter", coveronly if linked_only else illustration))
            zipped.writestr("OEBPS/notes.xhtml", doc("Notes", notes))
            for file in files.iterdir():
                zipped.write(file, "OEBPS/" + file.name)

def reading_order(archive):
    package = ET.fromstring(archive.read("META-INF/container.xml")).find(".//{*}rootfile").get("full-path")
    opf = ET.fromstring(archive.read(package))
    items = {item.get("id"): resource(package, item.get("href"))[0]
             for item in opf.findall("{*}manifest/{*}item")}
    for ref in opf.findall("{*}spine/{*}itemref"):
        path = items[ref.get("idref")]
        yield path, ET.fromstring(archive.read(path)).find("{*}body")


def text_and_images(archive):
    text = []
    artwork = Counter()
    package = ET.fromstring(archive.read("META-INF/container.xml")).find(".//{*}rootfile").get("full-path")
    opf = ET.fromstring(archive.read(package))
    cover_id = {node.get("content") for node in opf.findall('{*}metadata/{*}meta[@name="cover"]')}
    covers = {resource(package, node.get("href"))[0] for node in opf.findall("{*}manifest/{*}item")
              if node.get("id") in cover_id or "cover-image" in node.get("properties", "").split()}
    for doc, body in reading_order(archive):
        text.append("".join(body.itertext()))
        for image in body.findall(".//{*}img"):
            path, _ = resource(doc, image.get("src"))
            if path not in covers:
                artwork[sha256(archive.read(path)).digest(), image.get("alt")] += 1
    return "".join("".join(text).split()), artwork


def check_links(archive, expected):
    found = {}
    for doc, body in reading_order(archive):
        for link in body.findall(".//{*}a[@href]"):
            for image in link.findall(".//{*}img"):
                label = image.get("alt")
                path, fragment = resource(doc, link.get("href"))
                if path is None:
                    found[label] = link.get("href")
                    continue
                target = ET.fromstring(archive.read(path))
                anchor = next(node for node in target.iter() if node.get("id") == fragment)
                found[label] = " ".join("".join(anchor.itertext()).split())
    assert found == expected, found


def check_repeated_glyphs(root):
    from io import BytesIO
    from unittest.mock import patch
    from sota_folio.convert.pipeline import convert_book

    original, source = root / "layout.epub", root / "glyphs.epub"
    make_epub(original)
    glyph = Image.new("RGB", (24,24), "white")
    draw = ImageDraw.Draw(glyph)
    for x in (3,6,13,17,20):
        draw.line((x,3,x,21), fill="black")
    for y in (5,11,19):
        draw.line((2,y,22,y), fill="black")
    buf = BytesIO()
    glyph.save(buf, "PNG")
    with ZipFile(original) as inp, ZipFile(source, "w") as out:
        for name in inp.namelist():
            data = inp.read(name)
            if name == "OEBPS/body.xhtml":
                data = data.replace(b"</body>", ('<p>前面的文字<img src="diagram.png"/>后面的文字</p>' * 4 + '</body>').encode())
                data = data.replace(b'src="diagram.png" alt="Axis labels"', b'src="table.png" alt="Axis labels"')
            if name == "OEBPS/diagram.png":
                data = buf.getvalue()
            out.writestr(name, data)
    with patch("sota_folio.convert.epub.cleanup._read_note_icons", return_value={}):
        for ext in ("epub", "kfx"):
            dest = root / ("kept." + ext)
            report = convert_book(source, dest, {"optimize_images": False})
            assert report["status"] == "passed", report.get("warnings")
            if ext == "kfx":
                saved = root / "roundtrip.epub"
                _run("convert", "--quiet", dest, saved)
                dest = saved
            with ZipFile(dest) as book:
                prose, artwork = text_and_images(book)
                assert "※" not in prose and prose.count("前面的文字后面的文字") == 4
                assert sum(n for (digest, _), n in artwork.items() if digest == sha256(buf.getvalue()).digest()) == 4


def check_position_diagnostics(root):
    from unittest.mock import patch
    from sota_folio.convert.kfx import positions
    from sota_folio.convert.pipeline import convert_book
    source = root / "links.epub"
    make_epub(source)
    with patch.object(positions, "_run", side_effect=ValueError("panic\\n" + "entity listing" * 200)):
        report = convert_book(source, root / "unavailable.kfx")
    assert report["status"] == "passed", report.get("warnings")
    assert report["warnings"] == ["Native KFX link positions could not be checked."], report["warnings"]
    assert "anchors_checked" not in report["validation"]["navigation"]
    with patch.object(positions, "check_positions", side_effect=ValueError("bad offset")):
        report = convert_book(source, root / "mismatch.kfx")
    assert report["status"] == "needs review"
    assert any("bad offset" in msg for msg in report["warnings"])


def check_hidden_descriptions(root):
    from sota_folio.convert.kfx.navigation import prepare_image_descriptions

    tree = ET.fromstring("""<html><body>
        <img alt="Cover" aria-describedby="desc caption"/>
        <img aria-describedby="desc"/>
        <aside hidden="hidden" id="desc"><p>Two <em>birds</em></p><p>On water</p></aside>Tail
        <p id="caption">Visible caption</p>
        <img aria-describedby="note nav missing"/>
        <aside id="note" hidden="hidden"><a href="#caption">Return</a></aside>
        <nav hidden="hidden" id="nav">Contents</nav>
    </body></html>""")
    assert prepare_image_descriptions(tree)
    first, second, third = tree.findall(".//img")
    assert first.get("alt") == "Cover Two birds On water"
    assert first.get("aria-describedby") == "caption"
    assert second.get("alt") == "Two birds On water" and "aria-describedby" not in second.attrib
    assert third.get("aria-describedby") == "note nav missing"
    assert tree.find(".//aside").tail.strip() == "Tail"
    assert tree.find(".//p").text == "Visible caption"
    assert tree.find(".//a").text == "Return" and tree.find(".//nav").text == "Contents"
    assert not prepare_image_descriptions(tree)

    work = root / "described"
    work.mkdir()
    original, source, kfx, returned = (work / name for name in
                                      ("base.epub", "book.epub", "book.kfx", "returned.epub"))
    make_epub(original, linked_only=True)
    with ZipFile(original) as base, ZipFile(source, "x") as out:
        for entry in base.infolist():
            data = base.read(entry)
            if entry.filename == "OEBPS/body.xhtml":
                data = data.replace(b'<img ', b'<img aria-describedby="detail" ')
                data = data.replace(b'</body>', b'<aside hidden="hidden" id="detail"><p>Hidden artwork description</p></aside></body>')
            out.writestr(entry, data)
    before = sha256(source.read_bytes()).digest()
    report = write_kfx(source, kfx, work)
    assert report["status"] == "passed" and not report["navigation"]["issues"], report
    assert sha256(source.read_bytes()).digest() == before
    _run("convert", "--quiet", kfx, returned)
    with ZipFile(returned) as archive:
        bodies = [body for _, body in reading_order(archive)]
        assert all("Hidden artwork description" not in "".join(body.itertext()) for body in bodies)
        assert any("Hidden artwork description" in img.get("alt", "")
                   for body in bodies for img in body.iter() if img.tag.endswith("img"))


def check_boko_cover_description(root):
    # Exercise the native importer and scale-fit cover writer without Python cleanup.
    base, source, kfx, returned = (root / name for name in
                                  ("base.epub", "cover.epub", "cover.kfx", "cover-return.epub"))
    make_epub(base)
    with ZipFile(base) as original, ZipFile(source, "x") as out:
        for entry in original.infolist():
            data = original.read(entry)
            if entry.filename == "OEBPS/content.opf":
                data = data.replace(b'id="chart"', b'id="chart" properties="cover-image"')
                data = data.replace(b"<manifest>", b'<manifest><item id="front" href="front.xhtml" media-type="application/xhtml+xml"/>')
                data = data.replace(b"<spine>", b'<spine><itemref idref="front"/>')
            out.writestr(entry, data)
        out.writestr("OEBPS/front.xhtml", f"""<html xmlns="{HTML}"><head><title>Cover</title></head>
            <body><div><img src="diagram.png" alt="Cover" aria-describedby="details" role="doc-cover"/></div>
            <aside hidden="hidden" id="details"><p>A <em>blue</em> boat.</p><p>Sea &amp; sky.</p></aside>
            </body></html>""")
    _run("convert", "--quiet", source, kfx)
    _run("convert", "--quiet", kfx, returned)
    with ZipFile(returned) as archive:
        bodies = [body for _, body in reading_order(archive)]
        assert not "".join(bodies[0].itertext()).strip()
        assert bodies[0].find(".//{*}img").get("alt") == "Cover A blue boat. Sea & sky."
        assert all("blue boat" not in "".join(body.itertext()) for body in bodies)


def main():
    with TemporaryDirectory(prefix="kfx-linked-images-test-") as folder:
        root = Path(folder)
        check_boko_cover_description(root)
        check_hidden_descriptions(root)
        check_repeated_glyphs(root)
        check_position_diagnostics(root)
        for linked_only in (False, True):
            work = root / str(linked_only)
            work.mkdir()
            source, kfx, returned = (work / name for name in ("source.epub", "result.kfx", "returned.epub"))
            make_epub(source, linked_only)
            report = write_kfx(source, kfx, work)
            assert report["status"] == "passed" and report["drm_scheme"] == 0, report
            assert report["navigation"]["anchors_checked"] == (1 if linked_only else 2), report
            if not linked_only:
                assert report["navigation"]["source_positions_matched"] == 2, report
            assert report["cover"]["action"] == "generated", report
            thumbnail = make_kindle_thumbnail(kfx, work)
            with Image.open(thumbnail) as cover:
                cover.load()
                assert cover.format == "JPEG" and cover.width <= 330 and cover.height <= 500
            _run("convert", "--quiet", kfx, returned)
            validate_epub(returned)
            with ZipFile(source) as original, ZipFile(returned) as round_trip:
                assert text_and_images(original) == text_and_images(round_trip)
                if linked_only:
                    expected = {"Linked graphic": "The first desired destination."}
                else:
                    expected = {
                        "Tap for note": "The first desired destination.",
                        "Another note": "A different note to catch an incorrect destination.",
                        "Statistic": "https://example.org/table?a=1&b=2",
                    }
                check_links(round_trip, expected)
    print("KFX linked images preserve artwork, alternate text, contents, and link destinations.")


if __name__ == "__main__":
    main()
