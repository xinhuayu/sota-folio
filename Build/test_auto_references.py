"""Regression tests for source reference recovery and markup diagnostics."""
from xml.etree import ElementTree as ET

from sota_folio.convert.epub.cleanup import reference
from sota_folio.convert.epub.repair import XHTML, parse_book_xml, repair_citations, repair_images


def chapter(body):
    return ET.fromstring(f'<html xmlns="{XHTML}"><body>{body}</body></html>')


def main():
    refs = chapter('<h1>参考文献</h1><p>[10] Example</p><p>[11] One</p><p>[11] Two</p>')
    text = chapter('<p><sup>[10]</sup><a href="XXXX">[10]</a><a href="#real">[10]</a>'
                   '<a href="https://example.org">[10]</a><sup>[11]</sup>'
                   '<a id="real" href="#real"><sup>[10]</sup></a></p>')
    trees = {"chapter.xhtml": text, "notes/refs.xhtml": refs}
    old = "".join(text.itertext())
    fixes = repair_citations(trees, trees, set(), reference)
    assert len(fixes) == 2 and "".join(text.itertext()) == old
    assert all(f["replacement"] == "notes/refs.xhtml#folio-ref-10" for f in fixes)
    assert refs.find(".//{*}p").get("id") == "folio-ref-10"
    assert not repair_citations(trees, trees, set(), reference)
    manifest = ET.fromstring('<manifest><item href="Images/a.jpg" media-type="image/jpeg"/>'
                             '<item href="A/b.jpg" media-type="image/jpeg"/>'
                             '<item href="B/b.jpg" media-type="image/jpeg"/></manifest>')
    files = {n.get("href"): b"test" for n in manifest}
    body = chapter('<p>one<img src="absent.jpg" alt="图像"/>two<img src="a.jpg"/>'
                   '<img src="b.jpg" alt="image"/><img src="chart.jpg" alt="Revenue"/>'
                   '<img src="https://example.org/image.jpg" alt="image"/></p>')
    fixes = repair_images(files, {"Text/a.xhtml": body}, manifest, "book.opf", reference)
    assert len(fixes) == 2 and "".join(body.itertext()) == "onetwo"
    assert [n.get("src") for n in body.findall(".//{*}img")] == [
        "../Images/a.jpg", "b.jpg", "chart.jpg", "https://example.org/image.jpg"]
    stats = {}
    parse_book_xml(b'<html><body><img src="a" / alt=""></body></html>', "a.xhtml", stats, html=True)
    parse_book_xml(b'<html><body><br><p><b>Title</B><p>Next</body></html>', "a.html", stats, html=True)
    assert not stats
    parse_book_xml(b'<html><body><b>bad</p></body></html>', "bad.html", stats, html=True)
    assert stats["html_documents_repaired"] == 1
    print("Automatic reference and markup tests passed")


if __name__ == "__main__":
    main()
