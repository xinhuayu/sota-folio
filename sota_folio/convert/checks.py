"""Local source preflight and conversion reports."""
from sota_folio.cancellation import checkpoint

import json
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
            validate_epub(source)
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
                invalid = INVALID_CHAR.findall(page.get_text())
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


def save_conversion_report(destination, report):
    path = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix="Conversion report ",
                                         suffix=".json", mode="w", encoding="utf-8", delete=False) as stream:
            path = Path(stream.name)
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except (OSError, UnicodeError, TypeError):
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        return None
    return str(path)
