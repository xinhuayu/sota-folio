<p align="center">
  <img src="sota_folio/assets/sota-folio-logo.png" alt="Sōta Folio" width="110">
</p>

# Sōta Folio 1.1.0

**Scanned PDF OCR, EPUB cleanup, and Kindle conversion**

Sōta Folio is a Windows desktop app that turns scanned and digital PDFs into reflowable EPUB and Kindle ebooks. It combines local OCR, layout reconstruction, customizable EPUB formatting, and a modified Rust Boko writer. It checks the source before conversion and reads back the output to verify its structure.

**New in 1.1** — [PDF cleanup](#pdf-watermark-and-background-cleanup) runs before OCR. You can also switch between the original and cleaned previews, choose which marks to remove, and save a separate cleaned PDF.

## Quick start

1. Download [the portable Windows ZIP](https://github.com/xinhuayu/sota-folio/releases/latest/download/sota-folio-windows-x64.zip). Use 64-bit Windows 10 or 11.
2. Right-click the ZIP and choose **Extract All**. Open the extracted **Sota Folio** folder and double-click **Open Sota Folio.cmd**.
3. Drop files from Windows Explorer onto the main window or click **Choose files**, choose your output format, and click **Convert and save**. KFX is selected by default for Kindle. Choose EPUB for an editable ebook or optional AI review.

The large drop area at the bottom doubles as a file picker. Once you select books, it shows the queue and conversion progress. Drop more files onto the queue to add them to a waiting batch. Duplicate paths are ignored. **Clear** empties the selection. A drop after a completed job starts a new selection. Drop existing KFX books separately to choose a compression mode and output folder.

**Cancel conversion** stops the current conversion and skips the remaining queue. Completed books stay saved. If a Kindle transfer has already started, it finishes safely. To finish only the current book in a batch, choose **Stop after current book**.

The ZIP includes Python, the conversion tools and the OCR models. Conversion runs locally without an API key. Extract the entire folder so the app can find the models.

## PDF watermark and background cleanup

Sōta Folio checks for repeated overlays before language detection and OCR. It automatically removes clearly identified marks, including tagged watermarks and repeated pale diagonal draft stamps. Untagged images, ordinary headers and uncertain matches stay available for manual review. Conversion works on a temporary copy. The original PDF stays unchanged.

Open **Tools → Watermark tools → PDF watermark and background cleaner** to review a batch. The cleaner loads PDFs from the conversion queue. You can also add files or drag a folder into the cleaner.

1. Select a candidate to see its location in red. Check or clear the items to remove. Turn off matching across files to change only one document.
2. Switch between **original** and **result**. For grey or yellow scans, start with **light** whitening. Inspect faint lines, photos, stamps and handwriting before increasing the strength.
3. Save a separate PDF beside the source or in another folder. To use those manual choices, load the saved PDF for conversion and disable automatic watermark removal if you want to keep any suggested marks.

Under **PDF pages and OCR → Advanced OCR and blank-page settings**, you can turn off automatic removal or paper whitening independently. In ordinary conversions whitening affects only the image sent to OCR. Illustrations retain the original paper shading. Saving a whitened PDF changes the scan itself.

The cleaner compares text, page geometry, bookmarks, link destinations and rendered pages. When an automatic edit fails these checks, conversion retries with the affected pages unchanged. If verification still fails, it uses the original PDF and adds a warning. Manual cleanup discards a failed output. The checks cannot tell whether a selected logo was meaningful. A watermark printed into the scanned pixels cannot be reliably separated from the page.

## Automatic OCR

**Automatic OCR** keeps usable PDF text. It samples each PDF separately, including in batches. In mostly text-based PDFs, Windows OCR handles pages that need recognition. For scanned PDFs, Sōta Folio starts with PaddleOCR v6 Small. Medium rereads uncertain regions. Sōta Folio keeps the original reading when the second pass offers too little improvement. If PaddleOCR is unavailable or finds too little text on a page, the app tries Windows OCR for that page.

- **For a long scan**, try a short page range first. Include a page with small numbers or a complex table. Review the output before converting the entire book.
- **To choose an engine**, open **Optional settings → PDF pages and OCR → Advanced OCR and blank-page settings → OCR engine**. Choose **Auto**, **Windows OCR only**, or **PaddleOCR v6 Small with Medium retries**. Windows OCR requires the corresponding Windows language pack. Selecting an engine leaves usable text intact.
- **For a poor existing text layer**, select **Re-recognize scanned pages with an existing OCR layer**. Set the OCR start page to skip scanned front matter while keeping those pages as images.
- **To check results**, review the summary and conversion report. A retry counts a region that Medium examined. A change counts a different reading the converter accepted. Neither guarantees accuracy. Compare decimals, names and table labels with the scan.

OCR runs offline. Optional AI review is a separate step that requires a key and permission to send content.

## Sōta Folio in use

[Open the full-size screenshots](https://raw.githubusercontent.com/xinhuayu/sota-folio/5f27ea18100098530457676e3d4234988677901c/docs/images/sota-folio-in-use.png). The queue shows a scanned PDF and an EPUB converted together. The PDF settings show how to include pages 1–12 and start OCR on page 3.

[![Sōta Folio converting a scanned PDF and an EPUB to KFX, with Auto, Windows OCR and PaddleOCR choices, page ranges, Adaptive Ink and optional AI review](https://raw.githubusercontent.com/xinhuayu/sota-folio/5f27ea18100098530457676e3d4234988677901c/docs/images/sota-folio-in-use.png)](https://raw.githubusercontent.com/xinhuayu/sota-folio/5f27ea18100098530457676e3d4234988677901c/docs/images/sota-folio-in-use.png)

## What it does

- **Recover text from scans.** Use offline PaddleOCR v6 to recognize scanned pages. Sōta Folio reconstructs reading order, joins broken paragraphs and words, and removes repeated page headings and page numbers.
- **Preserve book layouts.** For PDFs without bookmarks, Sōta Folio can recognize numbered English chapter headings even when the letters are spaced apart. It groups hanging index entries by column and renders rotated tables and diagrams with their labels as a single image. Text inside these images stays fixed when you resize the surrounding paragraphs.
- **Customize EPUB.** Adjust paragraph cleanup, reader typography, whitespace, and image handling. The app can remove embedded fonts, repair cover information, and retain real diagrams and equations. An EPUB validated at this stage is the shared input for the other export formats.
- **Export with modified Boko.** Write reflowable, unencrypted KFX locally. The bundled Rust source handles nested contents, EPUB body anchors, illustration destinations, and a readable opening. It preserves publisher index markers and multiple authors, repairs legacy cover links, and reports unresolved links. Invalid print page references are listed in the conversion report.
- **Reduce KFX image size.** KFX conversion defaults to grayscale artwork and keeps the color cover. It uses a smaller image only if it passes quality checks at the original dimensions. Large opaque PNGs may become high-quality JPEGs. Choose **Lossless** for color-coded diagrams or maps. For existing books, use **Tools → Compress KFX images → Grayscale artwork, keep color cover**. Scripts can set `kfx_grayscale` to `False` to keep color.
- **Check symbols and book details.** The converter recognizes common list markers and legacy punctuation and checks for hex-encoded PDF titles. For Kindle output, an unidentified private character becomes □ and the report flags it for comparison with the source. Sōta Folio decodes legacy hexadecimal titles and author names, then compares the saved KFX title and author with the prepared book. If either field is missing, unreadable or different, the conversion report flags it for review. Check the title page before copying a flagged book to Kindle.
- **Compress line drawings with Adaptive Ink.** For illustrated books, choose Adaptive Ink (KFX) under Images or Tools → Compress KFX images → Adaptive Ink for line drawings. The app looks for grayscale JPEG drawings on light paper and tries 8 or 16 shades without resizing. It keeps the original image if compression fails the shading checks or saves no space. Color artwork and the identified cover stay unchanged. This mode is lossy. Check fine lines, especially in books that mix drawings and photographs. For scripts, set `kfx_adaptive_ink` to `True` in the `convert_book` configuration.
- **Review equation images.** Select one EPUB and choose Tools → Review equation images. Browse images or jump by number. Enter inline text or simple presentation MathML, such as `<math display="block"><mfrac><mn>1</mn><mn>2</mn></mfrac></math>`. Leave other entries blank to keep the images. Confirm the replacements and save the new KFX locally. Review is manual and applies to this conversion only.
- **Check the result.** Record malformed markup, invalid characters, missing resources, and broken links when found. Repair issues where the destination can be determined. For KFX, the app reads the output back to check the opening, contents order and nesting, internal links, illustrations, short sections, samples from longer chapters, and explicitly marked MathML. It converts inline and standalone SVG art to PNG for Kindle compatibility. These checks cannot guarantee that every link leads to the intended passage or that every diagram renders correctly on a device. A KFX that needs review is saved locally and skipped by automatic Kindle transfer.
- **Read or preview a book offline.** Open an EPUB, AZW3, or unencrypted KFX in the browser reader and check the text, contents links, and illustrations before copying to a device.
- **Review text with AI when an API is available.** Supply your own OpenAI API key and authorize transmission. Review can screen for likely OCR mistakes, missing text, broken sentences, and passages that are hard to read. Use the original PDF for source checks and approve proposed edits before saving a separate EPUB. [AI review and privacy](docs/AI_REVIEW.md)

| Input | Output |
| --- | --- |
| Scanned or digital PDF, EPUB, unprotected MOBI/KF8, DOCX, TXT, Markdown, and local HTML | EPUB, KFX, AZW3, HTML, and Markdown |

Batch image tools optimize supported KFX and AZW3 files. USB copy can send KFX or AZW3 to a compatible Kindle and EPUB to a KOReader folder. Kindle manages on-device search indexing after transfer.

If two books in a batch would get the same Kindle filename, the second gets a numbered name. The app skips an existing file at that generated name instead of replacing it. With backup and replacement enabled, the app verifies a computer backup before replacing an existing book. It also backs up and refreshes a different cover thumbnail after verifying the book. With replacement off, a conflicting thumbnail stays in place and the app displays a warning.

## Check chapter links and covers

A PDF bookmark can point to a valid page that belongs to another chapter. Sōta Folio compares unmatched bookmarks with printed headings in the selected pages. When it finds a unique match, it moves the link and records the old and new page numbers in the conversion report. If several pages match, it keeps the original destination and flags the ambiguity. A chapter list you supply takes precedence.

The converter also recognizes repeated divider headings, separates long chapter titles from body text, and keeps introductory sections that precede the first bookmark. For KFX, it looks for a reading start such as a preface or introduction while keeping the cover and contents accessible.

When a PDF starts with a single cover image followed by digital text, automatic conversion can use the original artwork at its natural proportions and trim wide blank borders. This avoids a second page of OCR text from the cover. Check the cover and author in the saved book, especially when the converter recovered missing metadata.

Open **Preview in browser → Contents** and try a chapter near the beginning, middle, and end. Check the heading and first paragraph after each jump. A link that opens successfully can still lead to the wrong passage.

## Tables and charts in scanned PDFs

PDF-to-EPUB and PDF-to-KFX automatically crop detected tables and charts with their captions, legends, axis labels, and adjoining source notes or footnotes. Surrounding prose stays searchable and reflows when you change the reader's font size. If Sōta Folio cannot establish a reliable crop for a detected table or figure, it keeps the full scanned page to preserve the graphic.

For PDFs with vector artwork, the converter checks for text between neighboring tables before extending a crop. It preserves detected decision trees and stacked fractions as high-resolution crops when reading their labels as ordinary text would lose the layout. Text contained in those crops is part of the image. Inspect the converted book for complex equations, diagram labels, and page order.

The converter distinguishes linked citation underlines from fraction bars so more references remain searchable. It normalizes supported Wingdings markers, legacy Chinese characters, and selected mathematical symbols. In EPUBs without embedded fonts, it can recover some legacy pinyin spellings. Check pronunciation warnings against the source. If unsupported symbols still need a special font, keep the EPUB and resolve those characters before exporting to Kindle.

## Conversion settings

Open **Optional settings** to change PDF page ranges, OCR, text and image cleanup, file naming, or Kindle transfer. Review the saved book and any warnings before transferring it to a reader.

OCR quality depends on the page image, language packs, and layout. Check faint text, multi-column pages, diagrams, and fine mathematical notation against the source. Pages that remain image-only lack searchable text unless the converter recovers a text layer.

## Browser reader

Choose **Tools → Open browser reader** or **Preview in browser** after a conversion. Drop an EPUB, AZW3, or unencrypted KFX into the reader, or use **Open book**. Keep Sōta Folio open while reading. Use a current desktop browser such as Edge or Chrome.

For a quick check without opening the converter, double-click **Open Sota Folio Reader.cmd**. You can also pass a book path in PowerShell. Leave the command window open while reading. Press Enter or Ctrl+C in that window to stop the local reader.

```powershell
& ".\Open Sota Folio Reader.cmd" "C:\path\to\input.epub"
```

**Contents** shows chapter links with their nesting. **Pages** shows print page links when the book supplies them and lets you go to a percentage of the book. Use **Previous**, **Next**, or the arrow keys to turn pages. **Search** looks for words within the open book. Under **Aa**, adjust font size, line spacing, and page color or load a local font. The reader remembers your position on this computer.

KFX previews use Boko to convert the book to EPUB in memory. Browser previews help check content and navigation. Verify Kindle-specific layout and behavior on the device.

## Privacy

Normal conversion, validation, and browser reading run locally. The reader uses a loopback address and keeps reading positions in your Windows local app data. API review requires a key and explicit permission. Source documents, conversions, review folders, and credentials belong outside the repository.

## Source and licensing

Copyright © 2026 Sōta Folio contributors. The Sōta Folio application code is licensed under GNU Affero General Public License v3.0 only (`AGPL-3.0-only`). [Application license](LICENSE)

KindleUnpack retains its GPLv3 license and modified Boko retains `GPL-3.0-or-later`. Other bundled components retain their own licenses. [Third-party notices](Licenses/Third-party%20notices.txt)

Build the source checkout with one PowerShell command after installing the developer tools. Use the corresponding-source bundle from the same release when rebuilding a portable ZIP. [Build and run on Windows](docs/DEVELOPMENT.md) · [Prepare a GitHub release](docs/RELEASING.md)
