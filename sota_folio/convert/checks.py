"""Local source preflight and conversion reports."""
from sota_folio.cancellation import checkpoint

import json
import re
import tempfile
from pathlib import Path
from zipfile import BadZipFile

from sota_folio.convert.epub.repair import INVALID_CHAR


def preflight(source, config, report):
    from sota_folio.convert.epub.structure import validate_epub
    from sota_folio.pdf.converter import validate_pdf_page_range

    suffix = source.suffix.lower()
    if suffix == ".epub":
        report["preflight"]["check"] = "EPUB archive, package, XML and internal links"
        try:
            validate_epub(source, source_html=True)
        except (ValueError, KeyError, AttributeError, IndexError) as error:
            report["preflight"]["issues"].append({"message": str(error)})
        except BadZipFile as error:
            raise ValueError("The EPUB is not a readable ZIP archive.") from error
    elif suffix == ".pdf":
        import pymupdf

        report["preflight"]["check"] = "PDF readability, text characters and internal destinations"
        with pymupdf.open(source) as document:
            if document.needs_pass:
                raise ValueError("Unlock the PDF before converting it.")
            start, end = validate_pdf_page_range(len(document), config.get("start_page"), config.get("end_page"))
            if document.is_repaired:
                report["preflight"]["issues"].append({"message": "The PDF reader rebuilt a damaged cross-reference table."})
            for number in range(start, end + 1):
                checkpoint()
                page = document[number - 1]
                try:
                    invalid = INVALID_CHAR.findall(page.get_text())
                except (RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase):
                    invalid = []
                    report["preflight"]["issues"].append({
                        "page": number, "message": "Could not inspect the PDF text layer. Check this page after conversion."
                    })
                if invalid:
                    report["preflight"]["issues"].append({
                        "page": number, "characters": sorted({f"U+{ord(value):04X}" for value in invalid}),
                        "count": len(invalid), "message": "Characters invalid in EPUB XML",
                    })
                try:
                    links = page.get_links()
                except (RuntimeError, ValueError):
                    report["preflight"]["issues"].append({"page": number, "message": "PDF link annotations could not be read"})
                    continue
                for link in links:
                    if link.get("kind") == pymupdf.LINK_GOTO and not 0 <= link.get("page", -1) < len(document):
                        report["preflight"]["issues"].append({
                            "page": number, "message": "PDF link has an invalid page destination",
                            "target_page_index": link.get("page"),
                        })
    else:
        report["preflight"]["check"] = "Source format read by its importer, then EPUB markup and links"
        if not source.is_file() or source.stat().st_size == 0:
            raise ValueError("The source document is missing or empty.")


def source_section(tree, promotions=False, kept=(), marker=''):
    """Count content before cleanup, excluding intentional ad and script removals."""
    from sota_folio.convert.epub.cleanup import promotional, notice_blocks
    from sota_folio.convert.kfx.navigation import fold, hidden, kind, illustration_count, table_shape

    notices = notice_blocks(tree, kept, marker) if promotions else set()
    nodes = []
    def walk(node):
        if node is None or node in notices or hidden(node) or kind(node) == "iframe" or (promotions and promotional(node, kept)):
            return
        nodes.append(node)
        yield node.text or ""
        for child in node:
            yield from walk(child)
            yield child.tail or ""

    text = fold("".join(walk(tree.find("{*}body"))))
    return text, illustration_count(nodes), table_shape(nodes), sum(kind(n) == "math" for n in nodes)


def missing_prose_line(lines, actual):
    """Detect a skipped line between intact neighbors, even on a mostly complete page."""
    for before, line, after in zip(lines, lines[1:], lines[2:]):
        if len(line) < 18 or line in actual or len(before) < 12 or len(after) < 12:
            continue
        # Touching ends are evidence that the intervening words vanished.
        # Reflow, hyphenation and typography have already been normalized.
        if before[-12:] + after[:12] in actual:
            return True
    return False


def compare_epub(expected, cleaned, report):
    """Compare the exported spine against the imported text, before Kindle encoding."""
    from zipfile import ZipFile
    from xml.etree import ElementTree as ET
    from sota_folio.convert.kfx.navigation import book_parts, fold, visible_text
    from sota_folio.convert.epub.cleanup import read_xml

    issues, by_page = [], {}
    with ZipFile(cleaned) as book:
        opf = ET.fromstring(book.read("META-INF/container.xml")).find(".//{*}rootfile").get("full-path")
        _, paths, spine, nav, _ = book_parts(opf, ET.fromstring(book.read(opf)))
        order = [paths.get(ref.get("idref")) for ref in spine]
        wanted = [name for name, (text, images, rows, math) in expected.items()
                  if name != nav and (text or images or rows or math)]
        wanted_set = set(wanted)
        if [name for name in dict.fromkeys(order) if name in wanted_set] != wanted:
            issues.append("The cleaned EPUB changed the source reading order or dropped a section.")
        for path in dict.fromkeys(order):
            checkpoint()
            if path == nav or path not in expected:
                continue
            tree = read_xml(book.read(path), path)
            before, images, rows, math = expected[path]
            after, kept, cells, equations = source_section(tree)
            if before and before != after:
                issues.append(f"EPUB text changed in {path} ({len(before)} to {len(after)} letters and digits).")
            if kept < images or cells != rows or math != equations:
                issues.append(f"Check illustrations, tables or equations in {path}.")
            if "pdf_cleanup" in report:
                for node in tree.iter():
                    for page in node.get("data-source-pages", "").split():
                        by_page.setdefault(page, []).append(fold("".join(visible_text(node))))
        checked, uncertain, gaps = 0, [], []
        if "pdf_cleanup" in report:
            mapping = json.loads(book.read("OEBPS/source-map.json"))
            # An image-only page has no independent text to compare. Source lines
            # may also be inside a figure, heading or table instead of a paragraph.
            pictures = set(mapping["image_only_pages"]) | set(report.get("layout_image_pages", []))
            pictures.update(report.get("rendered_artwork_pages", []))
            pictures.update(report.get("text_table_pages", []))
            # The source map remains verbatim for PDF review. Compare the
            # same script that cleanup emitted, preserving genuine gap checks.
            normalize = fold
            if report.get("cleanup", {}).get("simplified_characters"):
                from .epub.chinese import simplify

                def normalize(value):
                    return fold(simplify(value))

            for page, record in mapping["pages"].items():
                checkpoint()
                lines = [normalize(item["text"]) for item in record["lines"]]
                lines = [line for line in lines if len(line) >= 12]
                size = sum(map(len, lines))
                if size < 60 or int(page) in pictures:
                    continue
                checked += 1
                actual = "".join(by_page.get(page, ()))
                if sum(len(line) for line in lines if line in actual) < size * 0.5:
                    uncertain.append(int(page))
                elif missing_prose_line(lines, actual):
                    gaps.append(int(page))
            if gaps:
                issues.append(f"Possible missing text between consecutive lines on PDF pages {gaps}. "
                              "Compare the saved paragraphs with the source before copying.")
            if uncertain:
                issues.append(f"Low coverage of extracted PDF text on pages {uncertain[:12]}. Compare with the source.")
    return dict(sections=len(wanted), pdf_pages_checked=checked, low_coverage_pages=uncertain, possible_gap_pages=gaps, issues=issues)


def without_personal_paths(value, home=None):
    """Copy a report for saving, without the person's Windows account or folder names."""
    # Preserve web links. For paths embedded in diagnostic prose even the
    # last segment might be a private directory, so hide the complete path.
    # A lone slash is ordinary punctuation, as in "War / Peace".
    paths = re.compile(
        r"""https?://[^\s<>"']+|(?<![\w:./])(?:[a-z]:[\\/]|\\\\|%USERPROFILE%[\\/]
        |file:/+|//(?=[\w.-]+/)|/(?=
            [\w.~@+-]+/[^\s/]
            # Do not mistake slash compounds in running text for the
            # second path component. A further slash or extension still wins.
            |[^\W\d][\w.~@+-]*(?:[ ]+
                (?!(?:(?:and|either)/or|output/results)(?=[\s,;:!?)]|[.](?:\s|$)|$))
                [\w.~@+-]+)+/[^\s/]
            |[\w.-]+\.[a-z][a-z0-9]{0,9}\b(?!/)
        ))[^<>"'\r\n|;]*""",
        re.I | re.X)

    def redact(text):
        return paths.sub(lambda m: m[0] if "://" in m[0][:8] and m[0].lower().startswith("http") else "[local path]", text)

    def clean(item, key=None):
        if isinstance(item, dict):
            result = {}
            for k, v in item.items():
                name = redact(k) if isinstance(k, str) else k
                if name in result:
                    name = f"{name} ({len(result)+1})"
                result[name] = clean(v, k)
            return result
        if isinstance(item, (list, tuple)):
            return [clean(v) for v in item]
        if isinstance(item, Path):
            item = str(item)
        if not isinstance(item, str):
            return item
        if key in ("source", "destination", "output", "cleaned_pdf", "kindle_backup", "report_path") and re.search(r"[\\/]", item):
            return re.split(r"[\\/]", item)[-1]
        return redact(item)

    return clean(value)


def save_conversion_report(destination, report):
    path = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix="Conversion report ",
                                         suffix=".json", mode="w", encoding="utf-8", delete=False) as stream:
            path = Path(stream.name)
            json.dump(without_personal_paths(report), stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except (OSError, UnicodeError, TypeError):
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        return None
    return str(path)
