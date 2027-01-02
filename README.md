<p align="center">
  <img src="sota_folio/assets/sota-folio-logo.png" alt="Sōta Folio" width="110">
</p>

# Sōta Folio 1.6.1

**Scanned PDF OCR, EPUB cleanup, and Kindle conversion**

Sōta Folio is a Windows desktop app that turns scanned and digital PDFs into reflowable EPUB and Kindle ebooks. It combines local OCR, layout reconstruction, customizable EPUB formatting, and a modified Rust Boko writer. It checks the source before conversion and reads back the output to verify its structure.

[Download the portable Windows app](https://github.com/xinhuayu/sota-folio/releases/latest/download/sota-folio-windows-x64.zip) · [Source and checksums](https://github.com/xinhuayu/sota-folio/releases/latest)

## What's new in 1.6.1

- Kindle batches reserve filenames before transfer, preview replacements and verify the final copies.
- PDF checks include the prose around figures and tables. Windows OCR only also applies to cover processing.
- Word bookmark links, Markdown sections, table captions and list numbering survive more conversions. Parallel Markdown exports reserve separate image folders.
- The queue shows each book's stage and distinguishes repairs from issues requiring review.

## What's new in 1.6

- Convert up to four books at once. Auto starts up to two PDFs early and keeps the other slots available for EPUBs and other formats.
- Choose Auto or a fixed limit of one, two or three books in Settings. The queue shows active, finished and waiting counts.
- Kindle copies run one at a time. Stop after active books finish or cancel the remaining work.

## Earlier changes in 1.5.1

- KFX navigation checks recognize chapter labels repeated in notes and references. They also match chapter numbers, titles and dates split across opening lines. Incorrect destinations and missing anchors still trigger warnings.

## What's new in 1.5

- Choose **Text direction in PDF** and **Output text layout** independently. Read a vertical Chinese scan horizontally or keep right-to-left columns in EPUB and KFX.
- Local PaddleOCR detects changes in type size and side marks within a column. Reflow preserves more paragraph continuations across columns and pages. Check poetry and annotations against the scan.
- KFX uses the reader's font by default. Select **Keep embedded fonts** to retain publisher fonts. Relative sizes can distinguish verse from commentary in either layout.

## Earlier changes in 1.4

- **Author recovery.** Conversion checks for missing credits in the title, title page and copyright information. If needed, the bundled OCR reads the cover and opening images locally.
- **Kindle audit.** The **Unknown authors** filter lists missing credits and shows the evidence for suggested names. You can repair verified author fields in a batch with backups and thumbnail checks.

## Earlier changes in 1.3

- **Kindle audit in 1.3.16.** Focus on problems that interrupt reading. The Review filter hides minor warnings, and the details and CSV show why each book was flagged.
- **Text and notes in 1.3.15.** Review OCR errors, incorrect Chinese book credits and broken footnotes. Bulk repair skips optional changes unless you select those books.
- **Kindle audit in 1.3.14.** Recover linked images and table panels with permission, repair split links, and distinguish cover shortcuts from missing notes.
- **KFX repair in 1.3.13.** Restore broken opening covers and supported reading links in compatible standalone KFX books. The audit checks Kindle identifiers, skips duplicate matches and verifies the replacement and thumbnail.
- **Kindle audit and repair.** Scan a library, separate reading problems from minor warnings, preview supported repairs and replace verified copies with backups. See [Kindle audit](#kindle-audit).
- **Automatic reference repair.** During conversion, Sōta Folio reconnects broken bracketed citations when a numbered entry is unique in a recognized bibliography. It looks for moved images by filename and uses embedded cover art for broken cover pages. When an inline image is absent and has only a generic label, the app removes the broken placeholder and reports the missing file. Descriptive captions and alternative text are preserved. The original book stays unchanged.

- **Extra lossless compression.** KFX conversion and Shrink can now reduce image storage without changing the pixels produced by your selected picture settings. This optional offline step may take several minutes.
- **Pictures fitted to the Kindle screen.** KFX conversion and the **Shrink** tab now reduce pictures that are larger than a Paperwhite screen (1264 × 1680 pixels, or sideways for wide pictures). Pictures with small lettering or fine lines keep up to twice that size for zooming. The cover stays unchanged. Clear **Fit pictures to Kindle screen** or choose **Keep original** to turn this off.
- **Faster pictures in AZW3 books.** New AZW3 books store standard JPEGs, which open faster than progressive ones. In the **Shrink** tab, **Pictures in AZW3 books** now starts at **Grayscale, color cover**, which also drops color the Paperwhite cannot show. Choose **No loss of detail** to keep color.
- **KFX cover descriptions in 1.3.9.** When an EPUB image points to a hidden text description, Sōta Folio keeps the image label and description together as alt text. This prevents a second copy of the cover text from appearing in the book or triggering a text mismatch warning. Reconvert the original EPUB to apply the fix. The source file stays unchanged.
- **Vertical Chinese scans in 1.3.8.** Sōta Folio recovers more punctuation in unevenly spaced columns, including paired parentheses. It uses recurring margin positions to identify page numbers and checks printed chapter headings against bookmarks to avoid duplicates.
- **Simplified Chinese output in 1.3.8.** The converter recognizes additional traditional character forms and compares the output with OCR text in the same script. The original OCR stays available for review. Check names, quotations and poetry against the scan, especially where the print is faint.
- **Text direction.** Open a scanned PDF and leave **Text direction in PDF** on **Auto**. Sōta Folio reads vertical columns from right to left and produces horizontal text that wraps at your chosen font size. For poetry or sparse pages, select **Vertical Chinese**. Select **Horizontal** to disable reordering.
- **Optional Simplified Chinese.** Under **More options**, turn on **Convert Traditional Chinese to Simplified** for the selected book. By default the app keeps the recognized script. The setting leaves images and link targets unchanged.
- **Cleaner English scans.** The converter checks embedded OCR and newly recognized text for stray pen marks, misread parentheses and missing spaces. It compares suspect page numbers with nearby pages and lets reviewers exclude individual scan fragments from the same PDF.
- **A redesigned workspace** groups conversion, cleanup, compression and reading alongside the Kindle audit tab. Set options per book, stop after the current book or cancel a batch.
- **Better scanned books** use repeated text to check uncertain Chinese OCR, recover missing contents links from printed headings and avoid duplicated headings. Black-and-white drawings can keep their original pixels in compact PNGs.
- **More readable tables and figures** separate neighboring illustrations and keep captions and labels with the image. If the crop would split a chart, the converter can keep the page intact.
- **Safer Kindle transfers** check the converted file before copying. If a scripted OCR correction cannot be matched, the result needs review before transfer.

## Quick start

1. On 64-bit Windows 10 or 11, right-click the portable ZIP and choose **Extract All**. Open the **Sota Folio** folder and double-click **Open Sota Folio.cmd**. Keep the folder together. It contains Python, the conversion tools and the OCR models.
2. On **Convert**, drop files from Windows Explorer or click **Add books**. Select a book to set its page range, language and picture quality. For PDFs, page 1 means the first page in the file. Leave both page fields blank for the full book.
3. Choose the output beside **Make**. Use **Kindle (KFX)** for the built-in Kindle reader or **EPUB** to edit the text or run an optional AI check. Choose a save folder and click **Convert**. By default the app saves new files beside the originals and numbers any conflicting names.
4. Select the saved book. **Preview** opens the browser reader, **Show file** locates the output and **Details** shows what the converter checked. If you see **Please check**, use **Show page** or **Show pages** where available to compare the result with the original PDF.

Conversion works offline without an API key. Under **Settings → Books to convert at once**, **Auto** runs up to four books at once, including at most two PDFs. It starts PDFs early so long scans can run alongside other conversions. While two PDFs are active, EPUBs and other non-PDF books can start ahead of waiting PDFs. PDF inputs count as PDFs even if they have a text layer. Use **1**, **2**, or **3** for a fixed limit on the next batch. Choose **1** for memory-intensive scans.

**Finish active books** or **Stop after this book** leaves waiting books for later. **Cancel** requests cancellation of all active conversions and skips the rest of the queue. Kindle copies run one at a time. Completed files stay saved. A Kindle transfer already in progress finishes safely.

## Sōta Folio in use

Select any screenshot to see the full-size window.

| Convert · Set options for each book | Clean · Repair EPUBs and inspect PDFs |
| --- | --- |
| [![Scanned PDF selected with page, language and picture options](docs/images/sota-folio-window.png)](docs/images/sota-folio-window.png) | [![Visual PDF cleaner, exact line removal and EPUB repair](docs/images/sota-folio-clean.png)](docs/images/sota-folio-clean.png) |
| **Shrink · Save smaller Kindle copies** | **Read · Preview books and set up optional AI checks** |
| [![Picture choices for existing KFX and AZW3 books](docs/images/sota-folio-shrink.png)](docs/images/sota-folio-shrink.png) | [![Offline reader and recent conversions](docs/images/sota-folio-read.png)](docs/images/sota-folio-read.png) |

Adding a book opens its settings. Select a row to show **Remove selected book(s)** and **Clear all books** below the list. Ctrl-click to select individual books or Shift-click to select a range. Escape clears the selection. Remove affects only the selected rows. Clear empties the entire queue. Actions that would remove a busy book are disabled. Both actions leave files on disk untouched. **Undo removal** restores up to ten recent removals, including the books’ settings, during the session.

The app remembers the format, save folder and naming preferences. **More options → Use these choices for all books** applies shared settings to the queue and remembers them. Page ranges, language, custom filenames and extra watermark lines stay specific to each book. Switch formats to see the result for that format.

During conversion the queue shows each active book's current stage. The output format, folder and Kindle checkbox stay locked until the batch finishes. If you change the save folder afterward, select a saved book and choose **Convert again to this folder**. The previous file stays in place.

**Keep original** preserves color and turns off Kindle screen fitting. The output format may still require image conversion or compression. For a PDF with tables or figures, the text check compares surrounding prose while excluding lines already captured in the artwork. Image-only pages still need visual inspection. **Windows OCR only** also prevents a separate PaddleOCR pass for author recovery.

Word links to referenced bookmarks are preserved. Markdown input treats a leading pair of horizontal rules as metadata only when the block contains supported title or author fields. Markdown export keeps table captions and list numbering, using embedded HTML when necessary.

## Conversion and verification

1. Choose the output format and PDF page range. Sōta Folio checks the input, cleans eligible overlays on a temporary copy and extracts text or runs local OCR.
2. The converter builds a reflowable EPUB and checks its reading order, letters and digits, illustration counts, tables and equations against the imported sections. It also checks text coverage on PDF pages with enough extracted prose. A scan with no independent text still needs a visual check. These comparisons cannot establish that OCR read the original correctly.
3. For optional proofreading, save an EPUB first. Select the PDF that produced the EPUB and click **AI check (optional)**, or open **Read → Set up AI check**. Check the selected PDF and EPUB before authorizing any requests. Save approved changes separately, then convert that EPUB to KFX.
4. Direct KFX conversion runs locally without AI. Sōta Folio reads back the KFX and compares each section in order, ignoring whitespace and normalizing Unicode. A failed comparison leaves the local output available for inspection and pauses automatic transfer for that book.
5. Select a verified local result and choose **Copy to Kindle** or **Retry Kindle copy** to transfer it without reconverting. The app checks that the file still matches the saved result. With **Copy to Kindle** enabled, the final report records the transfer result, the backup file name and the KFX thumbnail outcome. For **Needs review**, inspect **Details** and the saved book. To send that book once, select **Copy to Kindle anyway** in the result panel and confirm. Automatic transfers still skip flagged books. The report retains the warnings and records your decision. **Copy failed** or **Copy skipped** means the local book was saved. **Check cover** means the file was verified but the Library thumbnail needs attention.

Before copying, the app reserves previously used Kindle names and numbers conflicting new names. Review possible replacements and the backup folder before confirming. When several books are copied, a final check compares the Kindle copies with their saved files.

A **Verified** result passed the automated checks. **Saved with repairs** means the converter corrected the book. Open **Details** to review changes. A missing link reduced to plain text triggers **Needs review** and blocks automatic copying. Inspect a few pages, especially if the source is a scan. [View the result panel](docs/images/sota-folio-result.png)

## PDF watermark and background cleanup

When you add a PDF, Sōta Folio looks at the first eight pages for a likely watermark. If it finds one, the panel beside the book list shows it on the page, and close up as it is now and after removal. Use the arrows to look at other pages. Tick what to remove. Clear marks are already ticked. Conversion then removes the ticked marks from its temporary copy in one step, so no extra file is needed. When other books in the list carry the same mark, one button ticks it there too.

To keep a cleaned PDF as well, tick **Also save the cleaned PDF as a new file**. It is saved beside the converted book, with `_no-watermark` in its name, and is cleaned on every page even when you convert only a range. The original is never changed.

This quick look can miss marks that start later or are printed into a scan. Use the PDF cleaner below for those, and to whiten the paper of a saved PDF.

Sōta Folio checks for repeated overlays before language detection and OCR. It leaves mixed-appearance matches and ordinary download citations for review. It automatically removes clearly identified marks, including tagged watermarks and repeated pale diagonal draft stamps. Untagged images, ordinary headers and uncertain matches stay available for manual review. Conversion works on a temporary copy. The original PDF stays unchanged.

By default, **Remove ads, download stamps and watermarks** removes download notices from known sites and their attached dates. In a PDF it also removes a notice from any other site when the same notice repeats in the margins of at least three pages. The comparison ignores a trailing download date or time but preserves the full link, including capitalization and query parameters. Different links on the same website count as separate notices. Other notices, dates and citations are kept. **Details** lists the removed text with its pages. For an extra line, select the PDF and use **More options → Find repeated text**. Check the wording before applying it across the book. A mark embedded in an image can remain visible.

PDF conversion removes repeated running headers and page numbers and joins broken lines across pages. **Details** lists the pages where headers or page numbers were removed. This routine cleanup does not trigger a warning. If the converter finds no chapters, **Please check** explains why the contents list has a single entry. The converter uses letter size and position to join oversized initials to headings. Check unusual display lettering in the preview.

Sōta Folio looks for character-sized graphics that recur in the book and checks how they fit between words. Recognizable symbols such as question marks, circles, squares and triangles become inline text. EPUB, AZW3 and KFX keep unrecognized images, including pictures of rare characters. Size and repetition help locate candidates. They do not justify replacing a picture with a generic symbol. Check spacing on your reader, especially around custom characters and formulas.

Small note icons inside a line of PDF text can interrupt a paragraph. Sōta Folio replaces recognized icons with inline text such as `(注)` or `(note)`. It checks the icon’s size and position against nearby text and looks for an internal link or a recurring symbol after a sentence. **Details** shows the replacement count. These markers are plain text and do not open a note.

By default, the converter keeps page footnotes after the paragraph they belong to, even when it continues on the next page. It joins wrapped lines within a note and recognizes raised reference numbers even when they touch the first word. A numbered note can start after a note marked with an asterisk or dagger. A number on the next line can also belong to a citation. For example, the converter keeps “vol. 12” together across a line break. To leave out clearly separated small print near the bottom of the page, tick **More options → Remove small-print page footnotes**. **Details** then lists the removed lines with their pages. Notes attached to detected tables and figures stay with the artwork. Text in a retained page image stays visible as printed.

For existing books, **Clean EPUBs…** also checks note icons. **Repair KFX markers…** works on standalone, unencrypted KFX files from the bundled writer. It rejoins text split by note images and saves a separate copy only if the chapter text, artwork, cover, book identifiers and links pass verification. It corrects a shifted destination only when the original position can be recovered within the same text element. Check the layout on your reader. Existing EPUB note links stay attached to their labels. New KFX exports check native link targets and character offsets, including source comparisons where the chapters and links can be matched. The position check skips raw image and font bytes. If the diagnostic cannot run, Details reports the missing check in one line. A confirmed link mismatch still requires review before automatic transfer. Repairing an existing KFX requires successful verification. If an earlier converter moved an icon into a separate block, the report flags the estimated position. For exact placement, start with the original PDF when available.

Use **Clean → EPUB cleanup → Clean EPUBs…** to save separate copies with repaired navigation, reader formatting and paragraph cleanup. For just one repeated line, enter its text in the same panel and select **Remove line…**. To adjust the settings for individual books, choose **EPUB** on the **Convert** tab and open **More options**.

Open **Clean → Open PDF cleaner** to review a batch. The cleaner loads PDFs from the book list. You can also add files or drag a folder into the cleaner.

1. Select a candidate to see its location in red. Check or clear the items to remove. Each selection affects one PDF by default. Enable matching across files only when the same mark has the same purpose throughout the batch.
2. Switch between **original** and **result**. For grey or yellow scans, start with **light** whitening. Inspect faint lines, photos, stamps and handwriting before increasing the strength.
3. Save a separate PDF beside the source or in another folder. When the cleaner was opened from Sōta Folio, it then offers to use the cleaned copy for conversion instead of the original. You can also choose **Use cleaned copy** or **Use original again** beside the book list. The book keeps its settings and name. Turn off automatic watermark removal for that book if you want to keep any suggested marks.

Select a PDF and open **More options**. There you can turn off automatic removal or paper whitening independently. In ordinary conversions whitening affects only the image sent to OCR. Illustrations retain the original paper shading. Saving a whitened PDF changes the scan itself.

The cleaner compares text, page geometry, bookmarks, link destinations and rendered pages. When an automatic edit fails these checks, conversion retries with the affected pages unchanged. If verification still fails, it uses the original PDF and adds a warning. Manual cleanup discards a failed output. The checks cannot tell whether a selected logo was meaningful. A watermark printed into the scanned pixels cannot be reliably separated from the page.

## Automatic OCR

[View the expanded PDF options](docs/images/sota-folio-options.png)

**Vertical Chinese scans.** Select a PDF and set **Text direction in PDF**. **Auto** checks each recognized Chinese page for multiple tall columns. **Vertical Chinese** forces top-to-bottom reading within each column, proceeding from right to left, even on sparse pages. **Horizontal** disables this reordering. For a scan with the wrong language detected, also select **Traditional Chinese** or **Simplified Chinese** under Language. Keep OCR enabled. The choice applies to that book only.

The ebook uses horizontal, resizable text. Sōta Folio checks uncertain short columns against a second reading and estimates missing punctuation from the printed spacing. The conversion report lists detected pages and punctuation counts under `ocr_details`. Check names, punctuation, poems and mixed layouts against the original. Embedded images remain as printed. For scripted conversions, `text_direction` accepts `auto`, `vertical` or `horizontal`.

**Chinese script** stays as printed by default. For one book, open **More options → Convert Traditional Chinese to Simplified**. Choose the input language separately for OCR. The offline Windows conversion changes recognized text, headings and navigation labels. Scans and other images retain their original lettering. Check names and historical variants after conversion.

**Automatic OCR** keeps usable PDF text. It samples each PDF separately, using the selected pages for language detection. Only pages at or after the OCR start page within that selection can be sent to a recognizer. In mostly text-based PDFs, Windows OCR handles pages that need recognition. For scanned PDFs, Sōta Folio starts with PaddleOCR v6 Small. Medium rereads uncertain regions. For difficult Chinese lines, the converter can also compare alternate images of the line. It checks whether the readings agree and whether the same wording recurs elsewhere in the book. Check names, numbers and units against the scan before relying on them. If PaddleOCR is unavailable or finds too little text on a page, the app tries Windows OCR for that page.

- **For a long scan**, try a short page range first. Include a page with small numbers or a complex table. Review the output before converting the entire book.
- **To choose an engine**, select the PDF and open **More options → Text recognition**. Choose **Choose for me**, **Windows OCR only**, or **PaddleOCR with retries**. Windows OCR requires the corresponding Windows language pack. Selecting an engine leaves usable text intact.
- **For a poor existing text layer**, turn on **Recognize scanned pages again** under **More options**. Set **Start recognition at page** to skip scanned front matter while keeping those pages as images.
- **To check results**, review the summary and conversion report. A retry counts a region that Medium examined. A change counts a different reading the converter accepted. Neither guarantees accuracy. Compare decimals, names and table labels with the scan.

If a scan fails to render, Sōta Folio retries at a lower resolution. When a recognizer returns incomplete results, the app keeps the successful pages and can try the other engine in automatic mode. With images enabled, an unreadable page can be kept as a picture. Check the conversion report for affected PDF page numbers. A picture preserves the page but its text cannot reflow. If OCR finishes without recovering text from an image-only book, the app marks the saved copy **Needs review** and withholds automatic Kindle transfer. Check the recognition language and retry a few pages. Conversion still stops if it cannot produce a usable book or validate the output.

OCR runs offline. Optional AI review is a separate step that requires a key and permission to send content.

## What it does

- **Recover text from scans.** Use offline PaddleOCR v6 to recognize scanned pages. Sōta Folio reconstructs reading order, joins broken paragraphs and words, and removes repeated page headings and page numbers.
- **Keep scanned diagrams compact.** For single-image black-and-white scans, the converter crops on the original pixel grid when possible. It checks the rendered pixels before saving a one-bit PNG so gray shading and colored annotations survive. The conversion report counts these crops and records supported Chinese OCR corrections at line breaks. Unresolved wording is flagged for review.
- **Clean annotated English scans.** Sōta Folio checks both invisible PDF text layers and freshly recognized prose for stray marks and broken punctuation. It checks garbled page numbers in the embedded layer against nearby pages. In automatic mode with pictures enabled, very faint sheets with fragmented text can be retained as images. Check the conversion report for changes and review ambiguous handwriting against the scan.
- **Reuse reviewed OCR lines in scripts.** The optional PDF configuration field `reviewed_ocr` accepts a `pdf_sha256` digest and a `lines` list. Each entry needs a one-based physical PDF `page`, the complete OCR line `before` and its corrected text `after`. The converter rejects a different PDF and skips ambiguous or missing lines. For a verified stray scan crop, the same profile can include an optional `omit_fragments` list of objects with `page` and `box` (left, top, right, bottom in PDF points). Only unique, exact crop matches up to 3,000 square points are eligible. Unmatched requests are reported for review. Keep correction files private because they contain source text.
- **Recover missing contents links.** For Chinese books with no useful PDF bookmarks, Sōta Folio can match entries in the printed contents to headings and page numbers in the text. It accounts for unnumbered dividers and repeated section names. Check the report for entries it could not place.
- **Preserve book layouts.** For PDFs without bookmarks, Sōta Folio can recognize numbered English chapter headings even when the letters are spaced apart. It groups hanging index entries by column and renders rotated tables and diagrams with their labels as a single image. Text inside these images stays fixed when you resize the surrounding paragraphs.
- **Keep the meaning of printed text.** For PDFs with a digital text layer, raised and lowered characters (10⁵, H₂O), italics, bold and web links carry over. Pages with up to five text columns are read column by column, and aligned tables without ruled lines stay as pictures. A hyphen at a line end is kept when the book or the two words suggest a compound, such as “evidence-based”. The conversion report lists those choices under `line_end_hyphens_kept` and names pages where text at the page edge was left out.
- **Customize EPUB.** Adjust paragraph cleanup, reader typography, whitespace, and image handling. The app can remove embedded fonts, repair cover information, and retain real diagrams and equations. An EPUB validated at this stage is the shared input for the other export formats.
- **Export with modified Boko.** Write reflowable, unencrypted KFX locally. The bundled Rust source handles nested contents, EPUB body anchors, illustration destinations, and a readable opening. It preserves publisher index markers and multiple authors, repairs legacy cover links, and reports unresolved links. Invalid print page references are listed in the conversion report.
- **Extra lossless compression (slow).** In KFX conversion or **Shrink**, tick this box for a final offline pass on eligible PNG and JPEG pictures. For unchanged pixels choose **Keep original** during conversion or **No loss of detail** in Shrink. Other picture modes can change color, size or detail before this pass. OxiPNG with Zopfli and progressive JPEG compression may take several minutes. The app checks decoded pixels, dimensions and rendering metadata before accepting a smaller image. This overrides the faster JPEG setting, so some pictures may open more slowly. Shrink supports standalone KFX files created by Sōta Folio. Scripts use `kfx_extra_lossless=True` in conversion settings or `extra_lossless=True` in `compress_kfx_images`.
- **Reduce KFX image size.** KFX conversion defaults to grayscale artwork and keeps the color cover. It uses a more compact image only if it passes quality checks at the original dimensions, then fits oversized pictures to the screen. Large opaque PNGs may become high-quality JPEGs. Choose **Keep original** under **Pictures** for color-coded diagrams or maps. For existing books, use the **Shrink** tab. Scripts can set `kfx_grayscale` to `False` to keep color.
- **Check symbols and book details.** The converter recognizes common list markers and legacy punctuation and checks for hex-encoded PDF titles. For Kindle output, an unidentified private character becomes □ and the report flags it for comparison with the source. Sōta Folio decodes legacy hexadecimal titles and author names, then compares the saved KFX title and author with the prepared book. If either field is missing, unreadable or different, the conversion report flags it for review. Check the title page before copying a flagged book to Kindle.
- **Keep colored pages readable.** Grayscale conversion darkens colored lines only when the picture is mostly white paper. Posters, screenshots and paintings on colored backgrounds keep their natural brightness.
- **Faster JPEGs.** Many books store progressive JPEGs, which take longer to decode. KFX conversion and the **Shrink** tab turn them into standard JPEGs without changing any brightness value, and grayscale modes also drop the unused color data. A book can grow slightly. For scripts, set `kfx_standard_jpegs` to `False` in the `convert_book` configuration to keep them as they are, or pass `standard_jpegs=True` to `compress_kfx_images`. AZW3 books get the same treatment: use `azw3_standard_jpegs` for conversion, or `standard_jpegs=True` and `grayscale_jpegs=True` with `compress_azw3_images`.
- **Fit oversized pictures.** The converter shrinks a KFX picture and enlarges it again to see whether fine detail would blur, then picks the size. It keeps the original if the result would not be a smaller file, and saves at the source JPEG's own quality level (75 or higher) so that compact pictures do not grow. In **Grayscale, color cover** mode, gray JPEGs saved at near-lossless quality are also recompressed when they pass the high-quality JPEG checks. For scripts, set `kfx_fit_screen` to `True` in the `convert_book` configuration, or pass `fit_screen=True` to `compress_kfx_images`.
- **Compress line drawings with Adaptive Ink.** For illustrated books, choose **Adaptive Ink for line drawings** under **Pictures**, or in the **Shrink** tab for existing KFX books. The app looks for grayscale JPEG drawings on light paper and tries 8 or 16 shades without resizing. It keeps the original image if compression fails the shading checks or saves no space. Color artwork and the identified cover stay unchanged. This mode is lossy. Check fine lines, especially in books that mix drawings and photographs. For scripts, set `kfx_adaptive_ink` to `True` in the `convert_book` configuration.
- **Review equation images.** Select an EPUB, choose KFX, and click **More options → Replace equation pictures**. Browse images or jump by number. Enter inline text or simple presentation MathML, such as `<math display="block"><mfrac><mn>1</mn><mn>2</mn></mfrac></math>`. Leave other entries blank to keep the images. Confirm the replacements and save the new KFX locally. Review is manual and applies to this conversion only.
- **Check the result.** Record malformed markup, invalid characters, missing resources, and broken links when found. Repair issues where the destination can be determined. For KFX, the app reads the output back to check the opening, contents order and nesting, internal links, illustrations, the full normalized text of each section, table rows and cell counts, and explicitly marked MathML. It converts inline and standalone SVG art to PNG for Kindle compatibility. These checks cannot guarantee that every link leads to the intended passage or that every diagram renders correctly on a device. A KFX that needs review is saved locally and skipped by automatic Kindle transfer.
- **Read or preview a book offline.** Open an EPUB, AZW3, or unencrypted KFX in the browser reader and check the text, contents links, and illustrations before copying to a device.
- **Review text with AI when an API is available.** Supply your own OpenAI API key and authorize transmission. Review can screen for likely OCR mistakes, missing text, broken sentences, and passages that are hard to read. Use the original PDF for source checks and approve proposed edits before saving a separate EPUB. [AI review and privacy](docs/AI_REVIEW.md)

| Input | Output |
| --- | --- |
| Scanned or digital PDF, EPUB, unprotected MOBI/KF8, DOCX, TXT, Markdown, and local HTML | EPUB, KFX, AZW3, HTML, and Markdown |

Batch image tools optimize supported KFX and AZW3 files. USB copy can send KFX or AZW3 to a compatible Kindle and EPUB to a KOReader folder. Kindle manages on-device search indexing after transfer.

Sending the same source path and format to the same Kindle reuses its verified filename, even after a restart or when the computer saves a numbered copy. Sōta Folio checks the previous file, verifies a local backup before replacement and refreshes the KFX Library thumbnail. Identical files stay in place. Local transfer records in %LOCALAPPDATA%/Sota Folio contain a hashed lookup key, Kindle filename and file digest.

Different books with matching names in one batch get distinct filenames. If an existing book is unrecognized or has changed on the device, automatic replacement stops. Check the file before enabling the same-name override in Settings for this session. The override excludes automatically numbered collisions.

## Kindle audit

Choose **Unknown authors** to review books with blank or placeholder credits such as Unknown, 未知 or 未知作者. Select individual rows or clear the selection to include all eligible metadata-only fixes in this filter. Choose **Repair & replace** and confirm the preview. The scan itself is read-only. Other filters continue to skip optional fixes in unselected batches.

For supported KFX and AZW3 files, author-only repairs retain the book IDs and original reading content. Sōta verifies the backup and replacement, and checks the thumbnail against the embedded cover. Conflicting author credits require review. Protected books are skipped and existing PDF files get suggestions only.

**Problems** highlights unreadable files, broken reading links, explicit missing passages, heavily damaged text and likely missing figures or tables. **Needs checking** keeps ambiguous images and uncertain OCR separate. **Minor warnings** includes cover shortcuts, decorative graphics and isolated punctuation. **Review** excludes minor warnings. Select a row for the reasons behind its rating. CSV exports keep the original findings.

The most serious finding determines the rating. Outside the author filter, optional fixes require explicit selection. Scanning cannot prove a book is complete or recover a missing passage without a source.

Use **Text and notes** to review possible OCR gaps, endnote numbering, citation destinations and Chinese catalog metadata. The audit compares the title page with a separate catalog entry before proposing changes to a title or replacing translator credits in the author field. A supported AZW3 header can be corrected while leaving unrelated image warnings for later.

**Repair & replace** previews changes. Outside the author filter, an unselected batch skips optional fixes such as doubled punctuation or turning a dead numbered footnote into plain text. Select the book explicitly to apply those fixes. Existing missing-note notices remain usable. Uncertain text is flagged for review. No missing prose is generated.

Scanning stays offline. For EPUB, AZW3 and compatible standalone KFX files, **Repairable** previews supported link repairs and the number of linked illustrations or table images. Repair asks separately before downloading from res.weread.qq.com, staticcdn1-5.umiwi.com or upload.yunpub.cn. These hosts see the requested paths and your IP address. Decline to skip those books. Only recognized image paths are accepted over HTTPS, without redirects. The app checks decoding and size, embeds each URL once and rechecks the book. A server can change the picture behind a URL, so review important figures against your source.

Broken cover shortcuts are minor. Missing notes without a reliable target, unavailable images, unsupported hosts and ambiguous references need manual review. The tool does not invent missing text or redraw absent tables.

**New in 1.3.12** · Filter by **Problems**, **Minor warnings**, **Needs checking** or **Repairable**. Broken reading links and missing figures are problems. Stale cover shortcuts and recognized sharing graphics are minor. Ambiguous markup needs checking. The scan and CSV export are read-only.

Choose **Repair & replace…** to preview the selected candidates or, with no selection, all eligible books in view. Confirm once for the batch. The app can reconnect unique destinations, match numbered chapter headings and replace missing linked note icons with numbered text. It skips duplicate matches and unresolved artwork. USB repair supports eligible standalone KFX and AZW3 files directly in documents. Folder repair also supports EPUB. Protected books stay read-only.

For unencrypted KFX files from the bundled writer, the audit checks for shared Kindle content IDs and skips matches. It can restore a missing opening image in a single-image SVG from an embedded cover. When the original artwork is unavailable, the preview identifies a generated title and author cover. Repairs are checked for the original book ID, ASIN, content ID, asset ID and content type before transfer. Unresolved artwork inside the book still needs manual review. Rebuilding can affect layout and reading positions.

The app checks the rebuilt file before replacing the original under the same name. Verified originals are saved under **Documents / Sota Folio backups / Audit**. Kindle KFX and AZW3 repairs keep the book identifier and refresh the device thumbnail. Select **Repair results** for backups or thumbnail warnings. Rescan before another batch.

Choose **Scan Kindle** for a USB Kindle or **Scan folder** for a mounted documents folder or backup. The USB scan reads documents and EPUB Books into temporary local files. It skips hidden entries and .sdr companion folders. You can cancel and export the completed rows. Scanning never repairs, deletes or replaces a book.

Select a row for file paths and findings. **Review** includes unreadable files, invalid reading order, broken internal targets and image problems. The scanner inspects EPUB markup and local exports of readable KFX, AZW, AZW3, MOBI and PRC books. PDF checks include pages, internal destinations and embedded image resources. External websites are never contacted. **Protected** and **Limited** indicate partial coverage. A pass applies only to the checks shown.

**Exact** matches have identical SHA-256 hashes. **Possible** matches share a normalized title and author and may be different editions. Enable **Measure lossless KFX savings** to run Shrink on temporary copies of supported standalone KFX files. The total includes each measured copy. Zero means no smaller verified output, and a dash means unmeasured. CSV export includes all scanned rows and byte counts.

For a large library, select **Quick estimate** to try the lossless JPEG optimizer and a faster PNG pass on every eligible image. It compares decoded pixels and display metadata. This estimate can differ from Shrink, which also runs the slower PNG optimizer and validates the rebuilt book. Leave Quick estimate off for a full lossless trial. Repeated missing image references are grouped by target.

## Check chapter links and covers

A PDF bookmark can point to a valid page that belongs to another chapter. Sōta Folio compares unmatched bookmarks with printed headings in the selected pages. When it finds a unique match, it moves the link and records the old and new page numbers in the conversion report. If several pages match, it keeps the original destination and flags the ambiguity. A chapter list you supply takes precedence.

In scanned Chinese interviews, an occasional speaker keeps their name even if they share a surname with a frequent speaker. The converter preserves uncertain speaker labels and flags possible variants under **Please check** with their PDF pages. It automatically corrects only a narrow set of look-alike characters when the speaker credits and repeated dialogue support the change.

The summary shows the number of OCR corrections and up to five examples. **Details** and the saved report show every correction with the PDF page, original reading and replacement for automatic OCR corrections to speaker labels, repeated phrases, disputed lines, scan text and line breaks. Check doubtful changes against the original page. These records can include excerpts from your book.

Some scanned Chinese books have a bookmark for each page. When the printed contents and chapter headings agree, Sōta Folio uses named parts, chapters and sections to rebuild the contents. Review any unconfirmed page numbers in the report. When OCR processes a name followed by a date range in parentheses, it tries to separate run-together words only if the name contains no spaces. Check unusual spellings in the preview.

The converter also recognizes repeated divider headings, separates long chapter titles from body text, and keeps introductory sections that precede the first bookmark. For KFX, it looks for a reading start such as a preface or introduction while keeping the cover and contents accessible.

When a PDF starts with a single cover image followed by digital text, automatic conversion can use the original artwork at its natural proportions and trim wide blank borders. This avoids a second page of OCR text from the cover. Check the cover and author in the saved book, especially when the converter recovered missing metadata.

Open **Preview → Contents** and try a chapter near the beginning, middle, and end. Check the heading and first paragraph after each jump. A link that opens successfully can still lead to the wrong passage.

## Tables and charts in scanned PDFs

PDF-to-EPUB and PDF-to-KFX automatically crop detected tables and charts with their captions, legends, axis labels, and adjoining source notes or footnotes. Surrounding prose stays searchable and reflows when you change the reader's font size. If Sōta Folio cannot establish a reliable crop for a detected table or figure, it keeps the full scanned page to preserve the graphic.

When a chart follows a table on the same page, the converter uses the bottom of the table to limit the chart crop. It checks slightly tilted or interrupted table rules and distinguishes common Chinese figure references in running text from captions. Check pages with several overlapping figures or unruled tables in the reader.

If an existing EPUB already has carefully cropped artwork, use that EPUB for integrity review with the original PDF. Saving approved text corrections as a separate EPUB preserves the illustrations and links. Convert that reviewed EPUB to KFX to reuse its layout. A fresh conversion from the PDF cannot recover hand-selected crop boundaries from another edition.

On line charts, check the first and last tick marks and make sure the legend is in the same picture as the plot. Sōta Folio uses aligned numbers to keep sparse axes together and recognizes some vertical category labels. Inspect both halves of tables that continue onto the next page. Use **Keep original** when colors distinguish data series.

For PDFs with vector artwork, the converter checks for text between neighboring tables before extending a crop. It preserves detected decision trees and stacked fractions as high-resolution crops when reading their labels as ordinary text would lose the layout. Text contained in those crops is part of the image. Inspect the converted book for complex equations, diagram labels, and page order.

The converter distinguishes linked citation underlines from fraction bars so more references remain searchable. It normalizes supported Wingdings markers, legacy Chinese characters, and selected mathematical symbols. In EPUBs without embedded fonts, it can recover some legacy pinyin spellings. Check pronunciation warnings against the source. If unsupported symbols still need a special font, keep the EPUB and resolve those characters before exporting to Kindle.

## Conversion settings

Select a book to change its page range, language, pictures, text recognition or cleanup. Use **Settings** for file naming and Kindle replacement. Review the saved book and any warnings before transferring it to a reader.

OCR quality depends on the page image, language packs, and layout. Check faint text, multi-column pages, diagrams, and fine mathematical notation against the source. Pages that remain image-only lack searchable text unless the converter recovers a text layer.

## Browser reader

Open the **Read** tab, or click **Preview** after a conversion. Drop an EPUB, AZW3, or unencrypted KFX into the reader, or use **Open a book**. Keep Sōta Folio open while reading. Use a current desktop browser such as Edge or Chrome.

For a quick check without opening the converter, double-click **Open Sota Folio Reader.cmd**. You can also pass a book path in PowerShell. Leave the command window open while reading. Press Enter or Ctrl+C in that window to stop the local reader.

```powershell
& ".\Open Sota Folio Reader.cmd" "C:\path\to\input.epub"
```

**Contents** shows chapter links with their nesting. **Pages** shows print page links when the book supplies them and lets you go to a percentage of the book. Use **Previous**, **Next**, or the arrow keys to turn pages. **Search** looks for words within the open book. Under **Aa**, adjust font size, line spacing, and page color or load a local font. The reader remembers your position on this computer.

KFX previews use Boko to convert the book to EPUB in memory. Browser previews help check content and navigation. Verify Kindle-specific layout and behavior on the device.

## Privacy

Normal conversion, validation, and browser reading run locally. The reader uses a loopback address and keeps reading positions in your Windows local app data. API review requires a key and explicit permission. Saved conversion reports retain book file names and internal EPUB links. The report filter hides recognized local paths, including folders with spaces. It preserves ordinary slash notation such as phonetic transcriptions, “and/or,” “either/or” and “output/results” in prose. Review the report for sensitive text before sharing it. AI review folders keep full paths so that a review can be resumed, so keep them private. Source documents, conversions, review folders, and credentials belong outside the repository.

## Windows downloads

The [published Windows release](https://github.com/xinhuayu/sota-folio/releases/latest) may differ from a local development build. To run the version described here, use the launcher in the folder that contains this README.

## Source and licensing

Copyright © 2026 Sōta Folio contributors. The Sōta Folio application code is licensed under GNU Affero General Public License v3.0 only (`AGPL-3.0-only`). [Application license](LICENSE)

KindleUnpack retains its GPLv3 license and modified Boko retains `GPL-3.0-or-later`. Other bundled components retain their own licenses. [Third-party notices](Licenses/Third-party%20notices.txt)

Build the source checkout with one PowerShell command after installing the developer tools. Use the corresponding-source bundle from the same release when rebuilding a portable ZIP. [Build and run on Windows](docs/DEVELOPMENT.md) · [Prepare a GitHub release](docs/RELEASING.md)

## Vertical Chinese

Choose the PDF source direction separately from the output writing mode. For scanned Traditional Chinese, use the local PaddleOCR pack with zh-TW. Select horizontal-tb for horizontal reading or vertical-rl for vertical columns ordered right to left. Simplification is optional. Vertical line spacing controls the distance between columns.

    python -m sota_folio.convert scan.pdf book.kfx --text-direction vertical --paddle --ocr-language zh-TW --writing-mode horizontal-tb

EPUB output uses the same options. For corrected EPUB input, omit PDF flags and use --no-paragraph-joining to preserve paragraph breaks. Relative type sizes can survive font removal. Keep embedded fonts only when needed. Scan-based size and side-mark detection is approximate. Check narrow glyphs, changes between verse and notes, and page joins against the original.
