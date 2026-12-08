<p align="center">
  <img src="sota_folio/assets/sota-folio-logo.png" alt="Sōta Folio" width="110">
</p>

# Sōta Folio

**Scanned PDF OCR, EPUB cleanup, and Kindle conversion**

Sōta Folio is a Windows desktop app that turns scanned and digital PDFs into reflowable EPUB and Kindle ebooks. It combines local OCR, layout reconstruction, customizable EPUB formatting, and a modified Rust Boko writer. It checks the source before conversion and reads back the output to verify its structure.

## Quick start

1. In GitHub **Releases**, download **sota-folio-windows-x64.zip**. Use 64-bit Windows 10 or 11.
2. Right-click the ZIP and choose **Extract All**. Open the extracted **Sota Folio** folder and double-click **Open Sota Folio.cmd**.
3. Select a file, choose your output format, and click **Convert and save**. KFX is selected by default for Kindle. Choose EPUB for an editable ebook or optional AI review.

The ZIP includes Python and the conversion tools. You can convert books offline after extraction. For scanned PDFs, install the Windows OCR language packs for the languages you plan to convert.

## Sōta Folio in use

[![Four Sōta Folio screenshots showing a completed KFX batch, optional AI review, PDF and OCR settings, and text and image settings](docs/images/sota-folio-in-use.png)](docs/images/sota-folio-in-use.png)

## What it does

- **Recover text from scans.** Reuse a usable PDF text layer or recognize text with the Windows OCR language packs. Correct reading order, reconnect paragraphs and split words, and remove repeated page headings and folios. Choose a physical PDF page range or an OCR start page.
- **Customize EPUB.** Adjust paragraph cleanup, reader typography, whitespace, and image handling. The app can remove embedded fonts, repair cover information, and retain real diagrams and equations. An EPUB validated at this stage is the shared input for the other export formats.
- **Export with modified Boko.** Write reflowable, unencrypted KFX locally. The bundled Rust source handles nested contents, EPUB body anchors, illustration destinations, and a readable opening. It reports unresolved links and preserves their visible text.
- **Check the result.** Record malformed markup, invalid characters, missing resources, and broken links when found. Repair issues where the destination can be determined. For KFX, the app reads the output back to check the opening, contents destinations, selected source text, and explicitly marked MathML. A KFX that needs review is saved locally and skipped by automatic Kindle transfer.
- **Review text with AI when an API is available.** Supply your own OpenAI API key and authorize transmission. Review can screen for likely OCR mistakes, missing text, broken sentences, and passages that are hard to read. Use the original PDF for source checks and approve proposed edits before saving a separate EPUB. [AI review and privacy](docs/AI_REVIEW.md)

| Input | Output |
| --- | --- |
| Scanned or digital PDF, EPUB, unprotected MOBI/KF8, DOCX, TXT, Markdown, and local HTML | EPUB, KFX, AZW3, HTML, and Markdown |

Batch image tools optimize supported KFX and AZW3 files. USB copy can send KFX or AZW3 to a compatible Kindle and EPUB to a KOReader folder. Kindle manages on-device search indexing after transfer.

## Tables and charts in scanned PDFs

PDF-to-EPUB and PDF-to-KFX automatically crop detected tables and charts with their captions, legends, axis labels, and adjoining source notes or footnotes. Surrounding prose stays searchable and reflows when you change the reader's font size. If Sōta Folio cannot establish a reliable crop for a detected table or figure, it keeps the full scanned page to preserve the graphic.

## Conversion settings

Open **Optional settings** to change PDF page ranges, OCR, text and image cleanup, file naming, or Kindle transfer. Review the saved book and any warnings before transferring it to a reader.

OCR quality depends on the page image, language packs, and layout. Check faint text, multi-column pages, diagrams, and fine mathematical notation against the source. Pages that remain image-only lack searchable text unless the converter recovers a text layer.

## Privacy

Normal conversion and validation run locally. API review requires a key and explicit permission. Source documents, conversions, review folders, and credentials belong outside the repository.

## Source and licensing

Copyright © 2026 Sōta Folio contributors. The Sōta Folio application code is licensed under GNU Affero General Public License v3.0 only (`AGPL-3.0-only`). [Application license](LICENSE)

KindleUnpack retains its GPLv3 license and modified Boko retains `GPL-3.0-or-later`. Other bundled components retain their own licenses. [Third-party notices](Licenses/Third-party%20notices.txt)

Build the source checkout with one PowerShell command after installing the developer tools. Use the corresponding-source bundle from the same release when rebuilding a portable ZIP. [Build and run on Windows](docs/DEVELOPMENT.md) · [Prepare a GitHub release](docs/RELEASING.md)
