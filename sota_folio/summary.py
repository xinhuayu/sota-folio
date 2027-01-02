"""Plain-text details of a finished conversion, compression or cleanup."""

from pathlib import Path


def display_size(size):
    if size >= 1_000_000:
        return f"{size / 1_000_000:.2f} MB"
    return f"{size / 1_000:.1f} KB"


def removed_text(pages, limit=12):
    """List removed wording once, with the pages it came from."""
    found = {}
    for page, lines in (pages or {}).items():
        for line in lines:
            found.setdefault(line, []).append(str(page))
    result = ""
    for line, numbers in list(found.items())[:limit]:
        shown = line if len(line) <= 90 else line[:89] + "…"
        where = ", ".join(numbers[:8]) + (f" and {len(numbers) - 8} more" if len(numbers) > 8 else "")
        result += f"\n  Page{'s' if len(numbers) > 1 else ''} {where} · {shown}"
    if len(found) > limit:
        result += f"\n  {len(found) - limit} more in the conversion report"
    return result


def conversion_summary(report, *, full_corrections=False):
    if "pdf_watermarks" in report:
        return (
            f"{report['pdf_watermarks']} text overlays removed from "
            f"{len(report['watermark_pages'])} pages"
            f"\nOutput size · {display_size(report['output_bytes'])}"
            + ("\n" + "\n".join(report["warnings"]) if report["warnings"] else "")
        )

    if "watermark_blocks" in report:
        summary = (
            f"{report['watermark_blocks']} watermark divs removed from "
            f"{report['watermark_documents']} documents"
            f"\nOutput size · {display_size(report['output_bytes'])}"
        )
        return summary + ("\n" + "\n".join(report["warnings"]) if report["warnings"] else "")
    # Book conversions also record original_bytes. Only Shrink counts images here.
    if "optimized_images" in report or "jpeg_images" in report:
        before, after = report["original_bytes"], report["output_bytes"]
        saved = before - after
        if "jpeg_images" in report:
            if saved > 0:
                verb = "Would save" if report.get("skipped") else "Saved"
                change = f"{verb} {display_size(saved)} ({saved / before:.1%})"
            elif saved < 0:
                verb = "Would grow by" if report.get("skipped") else "Increased by"
                change = f"{verb} {display_size(-saved)} ({-saved / before:.1%})"
            else:
                change = "No size change"
            detail = (f"{report['jpeg_images']} existing JPEG images recompressed at high quality" if report.get("high_quality") else f"{report['jpeg_images']} PNG or SVG images converted to JPEG")
            if "ink_images" in report:
                detail = f"{report['ink_images']} drawings compressed with Adaptive Ink"
            if "grayscale_images" in report:
                detail = f"{report['grayscale_images']} images processed in grayscale mode"
            if "extra_lossless_images" in report:
                extra = (f"Lossless pass saved {display_size(report['extra_lossless_bytes'])}"
                         f" across {report['extra_lossless_images']} pictures")
                detail = (detail + " · " if report.get("high_quality") or "ink_images" in report
                          or "grayscale_images" in report else "") + extra
            if report.get("resized_images"):
                detail += f" · {report['resized_images']} oversized pictures fitted to the screen"
            if report.get("standard_jpegs"):
                detail += f" · {report['standard_jpegs']} JPEGs made faster to open"
        else:
            change = (f"Saved {display_size(saved)} ({saved / before:.1%})" if saved >= 0
                      else f"Increased by {display_size(-saved)} ({-saved / before:.1%})")
            detail = f"{report['optimized_images']} images optimized without losing detail"
            if report.get("standard_jpegs"):
                detail += f" · {report['standard_jpegs']} JPEGs made faster to open"
        summary = f"{display_size(before)} → {display_size(after)}\n{change} · {detail}"
        warnings = report.get("warnings", [])
        return summary + ("\n\n" + "\n".join(warnings) if warnings else "")
    summary = "Converted through a validated EPUB." if report.get("document_pipeline") else "MOBI converted; text, images and available contents retained." if report.get("mobi_input") else "Book formatting processed."
    if "book_language" in report:
        summary = (
            f"Book language · {report['book_language']}\n"
            f"{report['sections']} sections · {len(report['ocr_pages'])} pages read by OCR\n"
            f"{report['images']} images retained · {report['removed_folios']} page-number lines removed\n"
            f"{len(report['folio_cleaned_image_pages'])} PDF pages with image cleanup"
        )
        skipped = len(report["skipped_scan_pages"])
        image_only = len(report["retained_image_only_pages"])
        if report.get("blank_scan_pages_skipped"):
            summary += f"\n{len(report['blank_scan_pages_skipped'])} confidently blank scans skipped"
        if report.get("ocr_start_page", 1) > 1:
            summary += f"\nOCR starts at PDF page {report['ocr_start_page']}"
        summary += (
            f"\n{skipped} redundant page scans skipped · "
            f"{image_only} image-only pages retained"
        )
    if count := (report.get("cleanup") or {}).get("inline_note_markers"):
        summary += f"\nReplaced {count} ebook note icons with inline text"
    for key, action in (("inline_symbols", "Replaced symbol images with text"), ("inline_graphics", "Kept small graphics inline")):
        if count := (report.get("cleanup") or {}).get(key):
            summary += f"\n{action} · {count}"
    if notes := report.get("inline_note_markers"):
        summary += f"\nReplaced {sum(notes.values())} inline markers on {len(notes)} PDF pages"
    if pages := report.get("margin_cleanup_pages"):
        summary += "\nRunning headers or page numbers removed on PDF pages " + ", ".join(map(str, pages))
    if marks := report.get("download_lines_removed"):
        summary += f"\nRemoved {sum(marks.values())} watermark or download lines on {len(marks)} pages"
        summary += removed_text(report.get("removed_notice_text"))
    if count := report.get("removed_footnote_lines"):
        summary += f"\nRemoved {count} lines of small-print page footnotes"
        summary += removed_text(report.get("removed_footnotes"))
    if cleanup := report.get("pdf_cleanup"):
        if cleanup["removed_pages"]:
            summary += f"\nVerified watermark removal on {len(cleanup['removed_pages'])} PDF pages"
    if details := report.get("ocr_details"):
        edits = details.get("corrections", ())
        if edits:
            count = f"{len(edits)} OCR corrections" if len(edits) != 1 else "1 OCR correction"
            summary += "\n" + count
            if len(edits) > 5:
                summary += (" · Remaining changes below" if full_corrections else " · Showing the first 5. See Details for the full list.")
        for edit in edits[:5]:
            summary += f"\nPDF page {edit['page']} · {edit['rule']} · {edit['before']} → {edit['after']}"
        if details.get("paper_whitened_pages"):
            summary += f"\nPaper whitened for OCR on {len(details['paper_whitened_pages'])} pages"
        summary += (f"\nPaddleOCR · {len(details.get('paddle_pages', []))} pages"
                    f" · Medium retried {details.get('retried', 0)} regions"
                    f" · Windows · {len(details.get('windows_pages', []))} pages")
    summary += f"\nOutput size · {display_size(report['output_bytes'])}"
    if check := report.get("content_check"):
        summary += f"\nEPUB comparison · {check['sections']} sections"
        if check["pdf_pages_checked"]:
            summary += f" · {check['pdf_pages_checked']} PDF pages checked for text coverage"
        if check["issues"]:
            summary += "\n" + check["issues"][0]
    if repairs := report.get("repairs"):
        summary += f"\nRepairs recorded · {len(repairs)}"
        removed_links = sum(r.get("kind") == "broken_link" and r.get("replacement") is None for r in repairs)
        if removed_links:
            summary += f"\nLinks kept as plain text · {removed_links}. Check the destinations in the source."
    if report.get("report_error"):
        summary += "\nThe final report could not be saved."
    if report.get("kindle_review_override"):
        summary += "\nOne-time Kindle copy approved. Conversion still needs review."
    elif report.get("status") == "needs review":
        summary += "\nNeeds review before copying to Kindle"
    if report.get("cleanup"):
        cleanup = report["cleanup"]
        summary += f"\nCleanup · {cleanup.get('paragraphs_joined', 0)} paragraph fragments joined; {cleanup.get('promotional_blocks_removed', 0)} promotional elements removed"
        summary += f"\n{cleanup.get('promotional_links_removed', 0)} promotional links removed; {cleanup.get('fonts_removed', 0)} embedded fonts removed"
    if "jpeg_compatibility_images" in report:
        summary += f"\nJPEG compatibility · {report['jpeg_compatibility_images']} images converted"
    optimized = report.get("validation", {}).get("image_optimization")
    if optimized and optimized["bytes_saved"]:
        summary += f"\nKFX images · Saved {display_size(optimized['bytes_saved'])}"
        if "extra_lossless_bytes" in optimized:
            summary += f" · Includes {display_size(optimized['extra_lossless_bytes'])} from extra lossless compression"
        if "ink_images" in optimized:
            summary += f" · Adaptive Ink processed {optimized['ink_images']} drawings"
    citations = report.get("cleanup", {}).get("citations_repaired", 0)
    if citations:
        summary += f"\nCitation links restored · {citations}"
    recovered = report.get("validation", {}).get("contents_entries_recovered", 0)
    if recovered:
        summary += f"\nContents entries recovered · {recovered}"
    navigation = report.get("validation", {}).get("navigation", {})
    if navigation.get("anchors_checked"):
        summary += f"\nKFX link targets checked · {navigation['anchors_checked']}"
    if navigation.get("offsets_corrected"):
        summary += f"\nKFX link positions corrected · {navigation['offsets_corrected']}"
    if navigation.get("opening_label") and not navigation.get("issues"):
        summary += f"\nKindle opening · {navigation['opening_label']}"
    if navigation.get("contents_links_retargeted"):
        summary += f"\nContents links repaired · {navigation['contents_links_retargeted']}"
    cover = report.get("validation", {}).get("cover", {})
    epub_cover = next((repair for repair in report.get("repairs", []) if repair.get("kind") == "epub_cover"), {})
    if epub_cover and cover.get("action") in {"kept", "optimized"} and epub_cover.get("action") == "generated":
        summary += "\nEPUB cover · Generated from the title and author"
    cover_label = "EPUB cover" if Path(report.get("output", "")).suffix.lower() == ".epub" else "Kindle cover"
    if cover.get("action") in {"generated", "optimized"}:
        summary += f"\n{cover_label} · {cover['action'].capitalize()} · {cover['width']} × {cover['height']} · {display_size(cover['bytes'])}"
    elif cover.get("action") == "metadata repaired":
        summary += f"\n{cover_label} · Artwork reference repaired"
    elif cover.get("pages_repaired"):
        summary += f"\n{cover_label} pages repaired · {cover['pages_repaired']}"
    if report.get("validation", {}).get("thumbnail", {}).get("status") == "embedded":
        summary += "\nAZW3 cover thumbnail · Embedded and verified"
    if report.get("assets_folder"):
        summary += "\nIllustrations folder · " + report["assets_folder"]
    if report.get("kindle_skipped"):
        summary += "\n\nKindle · Not copied: " + report["kindle_skipped"]
    elif report.get("kindle_verified"):
        action = "Replaced and verified" if report.get("kindle_replaced") else "Already present and verified" if report.get("kindle_already_present") else "Copied and verified"
        summary += "\n\nKindle · " + action + "\n" + report["kindle_copy"]
        if report.get("kindle_backup"):
            summary += "\nOriginal backup · " + report["kindle_backup"]
        if report.get("kindle_thumbnail"):
            summary += "\nLibrary cover · " + report["kindle_thumbnail"].capitalize()
        if report.get("kindle_thumbnail_warning"):
            summary += "\nLibrary cover · " + report["kindle_thumbnail_warning"]
    elif report.get("kindle_error"):
        summary += "\n\nKindle · Copy failed; local book saved: " + report["kindle_error"]
    warnings = report.get("warnings", [])
    if warnings:
        preview = "\n".join(warnings[:3])
        if len(warnings) > 3:
            preview += f"\n{len(warnings) - 3} additional notices."
        summary += "\n\nReview the converted book against the source.\n" + preview[:650]
    if report.get("report_path"):
        summary += "\n\nConversion report · " + report["report_path"]
    if full_corrections and (remaining := (report.get("ocr_details") or {}).get("corrections", ())[5:]):
        summary += "\n\nRemaining OCR corrections\n" + "\n".join(
            f"PDF page {edit['page']} · {edit['rule']} · {edit['before']} → {edit['after']}"
            for edit in remaining
        )
    return summary
