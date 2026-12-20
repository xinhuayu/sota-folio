"""Remove standalone text watermark divs without rewriting chapter markup."""

import codecs
from html.parser import HTMLParser
from pathlib import Path
import re
import tempfile
import xml.etree.ElementTree as ET
from zipfile import ZipFile, ZIP_STORED

from sota_folio.marks import KNOWN_SITES


def normalized_marker(value):
    value = re.sub(r"\s+", "", value).casefold()
    value = re.sub(r"^https?://", "", value)
    return value.removeprefix("www.").rstrip("/")


def wanted_marks(marker):
    """The entered text, or the built-in download-site lines when none was entered."""
    return {normalized_marker(marker)} if marker.strip() else set(KNOWN_SITES)


class WatermarkDivs(HTMLParser):
    def __init__(self, text, marker):
        super().__init__(convert_charrefs=True)
        self.text = text
        self.markers = wanted_marks(marker)
        self.offsets = [0]
        self.offsets.extend(match.end() for match in re.finditer("\n", text))
        self.stack = []
        self.ranges = []

    def position(self):
        line, column = self.getpos()
        return self.offsets[line - 1] + column

    def handle_starttag(self, tag, attrs):
        name = tag.rsplit(":", 1)[-1]
        if name not in {"div", "p", "a", "i", "b", "span", "em", "strong", "br"}:
            for entry in self.stack:
                entry["protected"] = True
        if name == "div":
            self.stack.append(dict(start=self.position(), text=[], protected=False))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, value):
        for entry in self.stack:
            entry["text"].append(value)

    def handle_endtag(self, tag):
        if tag.rsplit(":", 1)[-1] != "div" or not self.stack:
            return
        entry = self.stack.pop()
        if not entry["protected"] and normalized_marker("".join(entry["text"])) in self.markers:
            end = self.text.find(">", self.position()) + 1
            if end:
                self.ranges.append((entry["start"], end))


def clean_document(data, marker):
    encoding = "utf-8-sig" if data.startswith(codecs.BOM_UTF8) else "utf-8"
    declaration = re.match(br"""\s*<\?xml[^>]*encoding=["']([^"']+)""", data)
    if declaration:
        encoding = declaration[1].decode("ascii")
    text = data.decode(encoding)
    parser = WatermarkDivs(text, marker)
    parser.feed(text)
    parser.close()
    # Nested watermark-only containers count once, and are removed together.
    ranges = []
    for start, end in sorted(parser.ranges, key=lambda span: (span[0], -span[1])):
        if not ranges or start >= ranges[-1][1]:
            ranges.append((start, end))
    if not ranges:
        return data, 0
    for start, end in reversed(ranges):
        text = text[:start] + text[end:]
    return text.encode(encoding), len(ranges)


def verify_document_cleanup(before, after, marker, removed):
    """Check the XML tree against removing only standalone watermark divs."""
    from sota_folio.convert.azw3.writer import read_xhtml

    markers = wanted_marks(marker)
    expected = read_xhtml(before)
    actual = read_xhtml(after)
    allowed = {"div", "p", "a", "i", "b", "span", "em", "strong", "br"}
    count = 0

    def visit(parent):
        nonlocal count
        for child in list(parent):
            tag = child.tag.rsplit("}", 1)[-1]
            is_marker = (
                tag == "div"
                and normalized_marker("".join(child.itertext())) in markers
                and all(node.tag.rsplit("}", 1)[-1] in allowed for node in child.iter())
            )
            if is_marker:
                index = list(parent).index(child)
                if child.tail:
                    if index:
                        previous = parent[index - 1]
                        previous.tail = (previous.tail or "") + child.tail
                    else:
                        parent.text = (parent.text or "") + child.tail
                parent.remove(child)
                count += 1
            else:
                visit(child)

    visit(expected)
    if count != removed or ET.tostring(expected) != ET.tostring(actual):
        raise ValueError("Watermark cleanup changed chapter structure. No output was saved.")


def write_clean_epub(src, dest, marker):
    blocks = 0
    documents = 0
    with ZipFile(src) as original, ZipFile(dest, "w") as cleaned:
        names = original.namelist()
        if len(names) != len(set(names)):
            raise ValueError("This EPUB has duplicate archive entries.")
        if "META-INF/encryption.xml" in names:
            from sota_folio.convert.azw3.writer import read_xhtml
            encrypted = read_xhtml(original.read("META-INF/encryption.xml"))
            allowed = {
                "http://www.idpf.org/2008/embedding",
                "http://ns.adobe.com/pdf/enc#RC",
            }
            if any(node.get("Algorithm") not in allowed
                   for node in encrypted.iterfind(".//{*}EncryptionMethod")):
                raise ValueError("This EPUB contains encrypted content.")
        mime = original.getinfo("mimetype")
        cleaned.writestr(mime, original.read(mime), compress_type=ZIP_STORED)
        for info in original.infolist():
            if info.filename == "mimetype":
                continue
            data = original.read(info)
            if Path(info.filename).suffix.lower() in {".xhtml", ".html", ".htm"}:
                before = data
                data, count = clean_document(before, marker)
                if count:
                    verify_document_cleanup(before, data, marker, count)
                blocks += count
                documents += bool(count)
            cleaned.writestr(info, data)
        cleaned.comment = original.comment
    return blocks, documents


def clean_epub_watermarks(source, destination, marker="", text_compression="palmdoc", force=False):
    from sota_folio.files import staged_book
    from sota_folio.convert.azw3.writer import convert_epub

    src, dest = Path(source).resolve(), Path(destination).resolve()
    if src.suffix.lower() != ".epub" or dest.suffix.lower() not in {".epub", ".azw3"}:
        raise ValueError("Choose an EPUB source and an EPUB or AZW3 destination.")
    if src == dest or (dest.exists() and src.samefile(dest)):
        raise ValueError("Choose a separate output file.")
    if marker.strip() and not normalized_marker(marker):
        raise ValueError("Enter the watermark text to remove.")
    warnings = []
    with staged_book(dest, force, warnings) as output:
        if dest.suffix.lower() == ".azw3":
            with tempfile.TemporaryFile() as intermediate:
                blocks, documents = write_clean_epub(src, intermediate, marker)
                intermediate.seek(0)
                convert_epub(intermediate, output, fallback_title=src.stem, text_compression=text_compression)
        else:
            blocks, documents = write_clean_epub(src, output, marker)
    if blocks == 0:
        warnings.append("No separate line matched the text." if marker.strip() else "No common download-site line was found.")
    return dict(source=str(src), output=str(dest), output_bytes=dest.stat().st_size,
                watermark_blocks=blocks, watermark_documents=documents, warnings=warnings)
