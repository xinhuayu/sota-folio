"""Regression checks for Kindle opening locations, contents links, and covers."""

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile
from xml.etree import ElementTree as ET

from PIL import Image

from sota_folio.convert.mobi._mobi.mobi_k8proc import K8Processor
from sota_folio.convert.kfx.writer import _run, inspect_kfx, make_kindle_thumbnail, write_kfx
from sota_folio.kindle.cover import COVER_BYTES, COVER_SIZE
from sota_folio.convert.kfx.navigation import book_parts, chapter_state, read_navigation, read_xhtml
from sota_folio.convert.azw3.writer import resource


def check_kf8_duplicate_names():
    processor = K8Processor.__new__(K8Processor)
    main = b"<html><body></body></html>"
    words = b"<p>The first chapter survives.</p>"
    offset = len(main) + len(words)
    processor.skeltbl = [[0, "Main", 1, 0, len(main)], [1, "Blank", 0, offset, len(main)]]
    processor.fragtbl = [[main.index(b"</body>"), b"aid placeholder", 0, 0, 0, len(words)]]
    processor.fdsttbl = [0, offset + len(main)]
    processor.flowinfo = []
    processor.DEBUG = False
    processor.buildParts(main + words + main)
    assert processor.getPartInfo(0)[2] != processor.getPartInfo(1)[2]
    assert words in processor.getPart(0) and words not in processor.getPart(1)
    assert processor.getFileInfo(0)[0] == processor.getPartInfo(0)[2]


def make_book(path, cover, label, *, chapter_target=None):
    def xhtml(title, body):
        return (
            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
            f"<head><title>{title}</title></head><body>{body}</body></html>"
        )

    documents = {
        "nav": xhtml("Contents", f'<nav epub:type="toc"><ol><li><a href="cover.xhtml">Cover page</a></li>'
                     f'<li><a href="bad.xhtml">{label}</a></li></ol></nav>'
                     '<nav epub:type="landmarks"><ol><li><a epub:type="bodymatter" href="bad.xhtml">'
                     'Opening</a></li></ol></nav>'),
        "cover": xhtml("Cover", '<img src="empty.css" alt="Paperback cover"/>'),
        "bad": xhtml("Blank bookmark", ''),
        "spacer": xhtml("Empty page", '<p class="blank">&#x200b;</p>'),
        "body": xhtml("Introduction", '<h1 id="intro">Introduction</h1>'
                      '<p>This chapter begins with a searchable line of ordinary reading text.</p>'
                      '<p><a href="#hidden-note">Link label stays readable</a></p>'
                      '<p id="hidden-note" style="display:none">Hidden note.</p>'
                      '<p>Before <span><math xmlns="http://www.w3.org/1998/Math/MathML" display="inline">'
                      '<msub><mi>x</mi><mi>i</mi></msub></math></span> after.</p>'
                      '<math xmlns="http://www.w3.org/1998/Math/MathML" display="block">'
                      '<mfrac><mi mathvariant="script">H</mi><mi mathvariant="bold">v</mi></mfrac></math>'),
    }
    if chapter_target:
        documents["body"] = xhtml("One", "<p>One</p><h1>A Journey</h1><h1>(1900)</h1>")
        documents["bad"] = xhtml("Two", "<h1>Two</h1><p>A different chapter.</p>")
        documents["notes"] = xhtml("Notes", f"<h1>Notes</h1><h2>{label}</h2>")
        documents["nav"] = documents["nav"].replace("bad.xhtml", chapter_target)
    nav_property = ' properties="nav"'
    manifest = "".join(
        f'<item id="{name}" href="{name}.xhtml" media-type="application/xhtml+xml"'
        f'{nav_property if name == "nav" else ""}/>'
        for name in documents
    )
    spine = "".join(f'<itemref idref="{name}"/>' for name in documents if name != "nav")
    opf = (
        '<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="uid" version="3.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:title>Kindle navigation proof</dc:title><dc:creator>Test Author</dc:creator>'
        '<dc:identifier id="uid">urn:uuid:e994c4c6-049a-4d7a-a711-50988871f29f</dc:identifier>'
        '<dc:language>en</dc:language><meta property="dcterms:modified">2026-11-30T00:00:00Z</meta>'
        '</metadata><manifest>'
        + manifest
        + '<item id="art" href="cover.jpg" properties="cover-image" media-type="image/jpeg"/>'
        '<item id="css" href="empty.css" media-type="text/css"/>'
        f'</manifest><spine>{spine}</spine></package>'
    )
    with ZipFile(path, "x", compression=ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=0)
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
                   'version="1.0"><rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/>'
                   '</rootfiles></container>')
        z.writestr("book.opf", opf)
        z.writestr("empty.css", "body {}")
        z.writestr("cover.jpg", cover)
        for name, markup in documents.items():
            z.writestr(f"{name}.xhtml", markup)


def check_roundtrip(kfx, work):
    details = inspect_kfx(kfx)
    [opening] = [item for item in details["landmarks"] if item["landmark_type"] == "StartReading"]
    assert opening["label"] == "Introduction", opening
    epub = work / "roundtrip.epub"
    _run("convert", "--quiet", kfx, epub)
    with ZipFile(epub) as z:
        package_path = ET.fromstring(z.read("META-INF/container.xml")).find(".//{*}rootfile").get("full-path")
        package = ET.fromstring(z.read(package_path))
        _, _, _, nav, ncx = book_parts(package_path, package)
        targets = {label: (path, anchor) for (path, anchor), label, _, _ in read_navigation(z, nav, ncx)}
        path, anchor = targets["Introduction"]
        text, _, _, identifiers = chapter_state(read_xhtml(z.read(path)))
        assert "This chapter begins" in text and anchor in identifiers
        chapter = read_xhtml(z.read(path))
        assert "Link label stays readable" in text
        assert not any("Link label stays readable" in "".join(link.itertext())
                       for link in chapter.findall(".//{*}a"))
        fraction = chapter.find(".//{*}math[@display='block']/{*}mfrac")
        assert fraction is not None and "".join(fraction.itertext()) == "\u210b\U0001d42f"
        subscript = chapter.find(".//{*}math[@display='inline']/{*}msub")
        assert subscript is not None and "".join(subscript.itertext()) == "xi"
        path, _ = targets["Cover page"]
        body = read_xhtml(z.read(path)).find("{*}body")
        cover_path, _ = resource(path, body.find(".//{*}img").get("src"))
        payload = z.read(cover_path)
        with Image.open(BytesIO(payload)) as cover:
            assert cover.format == "JPEG" and cover.width <= COVER_SIZE[0] and cover.height <= COVER_SIZE[1]
            assert len(payload) <= COVER_BYTES
    with Image.open(make_kindle_thumbnail(kfx, work)) as thumb:
        thumb.load()
        assert thumb.format == "JPEG" and thumb.width <= 330 and thumb.height <= 500


def check_repeated_chapter_labels():
    from sota_folio.convert.kfx.navigation import chapter_headings, fold

    title = "One: A Journey (1900)"
    labels = {fold(title)}
    def headings(body, toc=None):
        tree = ET.fromstring(f'<html><body>{body}</body></html>')
        return [fold(text) for _, text in chapter_headings(tree, toc)]

    from sota_folio.convert.kfx.navigation import verify_navigation
    with TemporaryDirectory() as directory:
        for target in ("body.xhtml", "bad.xhtml", "body.xhtml#missing"):
            book = Path(directory) / (target + ".epub")
            make_book(book, b"", title, chapter_target=target)
            issues = verify_navigation(book, {}, [])
            mismatch = any("differs from the unique heading" in i for i in issues)
            missing = any("unresolved targets" in i for i in issues)
            assert mismatch == (target == "bad.xhtml"), issues
            assert missing == ("#" in target), issues

    for section in ("Notes", "Endnotes", "References", "Bibliography", "参考文献", "註釋"):
        body = f'<h1>&#x200b;{section}</h1><p>Sources</p><h2>{title}</h2>'
        assert headings(body) == headings(body, labels) == [fold(section)]
    split = '<p>one</p><h1>A Journey</h1><h1>(1900)</h1>'
    assert fold(title) in headings(split, labels)
    assert fold(title) not in headings(split.replace("1900", "1910"), labels)
    assert fold(title) in headings(f'<h1>Notes on travel</h1><h2>{title}</h2>', labels)
    assert fold(title) in headings(f'<h1>{title}</h1><p>Text</p><h2>Notes</h2>')


def main():
    check_repeated_chapter_labels()
    check_kf8_duplicate_names()
    oversized = BytesIO()
    Image.effect_noise((2000, 3000), 65).convert("RGB").save(oversized, "JPEG", quality=96)
    cover = oversized.getvalue()
    assert len(cover) > COVER_BYTES
    with TemporaryDirectory(prefix="kindle-navigation-test-") as directory:
        for title in ("Introduction", "Unmatched bookmark"):
            work = Path(directory) / title
            work.mkdir()
            source, output = work / "original.epub", work / "result.kfx"
            make_book(source, cover, title)
            original = source.read_bytes()
            report = write_kfx(source, output, work)
            assert source.read_bytes() == original, "Source book was edited"
            assert report["navigation"]["blank_spine_items_removed"] >= 1, report
            assert report["cover"]["action"] == "optimized", report
            assert report["cover"]["pages_repaired"] == 1, report
            assert any("hidden-note" in warning for warning in report["link_warnings"]), report
            if title == "Introduction":
                assert report["status"] == "needs review" and report["navigation"]["contents_links_retargeted"], report
                assert all("Internal links" in issue for issue in report["navigation"]["issues"]), report
                check_roundtrip(output, work)
            else:
                assert report["status"] == "needs review" and report["navigation"]["issues"], report
    print("Kindle navigation, KF8 chapter names, bounded cover artwork, and thumbnail checks passed.")


if __name__ == "__main__":
    main()
