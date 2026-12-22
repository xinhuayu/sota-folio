# Build and run Sōta Folio on Windows

## Developer tools

- Windows 10 or 11, x64.
- Python 3.12 x64 with Tcl/Tk and pip.
- Stable Rust for `x86_64-pc-windows-msvc` and Visual Studio Build Tools with **Desktop development with C++** and a Windows SDK. The Kindle USB helper uses the Windows .NET Framework C# compiler.
- OpenSSL or Git for Windows with OpenSSL for a checked build.

## Local OCR setup

Install the appropriate Windows OCR language packs to enable fallback. The first build runs `Build/prepare_ocr.py` to create `runtime/ocr`. The script downloads Windows x64 wheels from PyPI and the official PP-OCRv6 models from Hugging Face. It verifies their SHA-256 hashes and extracts the shared character dictionary. The PDF cleaner shares NumPy and packaging from `runtime/ocr/lib`. The same setup script installs pikepdf and lxml in `runtime/cleanup` using the Windows wheels and SHA-256 hashes in `Build/cleanup-wheels.json`. Run setup again when updating an older checkout. The portable package runs offline.

The PDF importer uses `sota_folio/pdf/preprocess.py` before language detection. Set `remove_watermark` or `clean_ocr_background` to false to disable the corresponding step. The command-line converter accepts `--no-promotion-cleanup` to disable overlay and promotional cleanup. Reports record physical page numbers under `pdf_cleanup` and `ocr_details.paper_whitened_pages`. Source maps keep the original PDF hash. The manual cleaner runs in a separate process with `python -m sota_folio.pdf.cleaner.gui`.

The pack contains the Small detector and recognizer and the Medium recognizer. Medium uses the same detected regions. The portable app runs these models on the CPU in a separate local process. Conversion never downloads a model. A release pair that already contains the pack can supply it for the next build.

### PDF configuration

| Option | Behavior |
|---|---|
| `text_direction="auto"` | Detect vertical Chinese on individual Chinese OCR pages. Use `"vertical"` to force right-to-left column order for the selected scans or `"horizontal"` to disable it. Set the OCR language to Auto or Chinese for vertical text. |
| `simplify_chinese=True` | In `convert_book`, convert Chinese text, navigation labels and title metadata offline using Windows. Defaults to false. Resource filenames, fragment IDs, image pixels and original PDF coordinates stay intact. |
| `ocr_engine="auto"` | Sample up to 15 pages per PDF. Prefer Windows OCR when substantive digital pages outnumber scan backgrounds. Otherwise prefer PaddleOCR. |
| `ocr_engine="paddle"` | Prefer Small with Medium retries for Chinese, English and Japanese. Use Windows OCR for other languages and pages without enough usable text. |
| `ocr_engine="windows"` | Use Windows OCR directly. |
| `ocr="off"` | Skip recognition during page extraction. Specify `ocr_language` to skip automatic language detection as well. |
| `ocr="force"` | Recognize scanned pages again even when a text layer exists. |

Medium retries a region when its mean score is below 0.90 or its lowest character score is below 0.75. A replacement must improve the mean by more than 0.015, score at least 0.75 on average, preserve or improve the minimum score, and retain at least three quarters of the original length. These thresholds are heuristics. If Medium is unavailable the app keeps Small’s reading.

When troubleshooting a scan, start with the physical page numbers in the warnings. The converter retries a failed raster at lower resolution and keeps successful OCR results from a partial batch. In automatic mode it can retry failed pages with another engine. Check image-only pages visually. The report includes `removed_running_lines`, `removed_footnote_lines` and `download_lines_removed`. The removed wording is under `removed_footnotes` and `removed_notice_text`. Page notes are kept unless `remove_footnotes=True`. Use `exact_watermark` for a specific standalone line and keep `remove_watermark` enabled.

The report’s `ocr_details` section lists physical PDF pages processed by each engine, Windows fallback attempts, uncertain regions, retries and changes. Counts cover page extraction. Language detection and secondary image checks are separate.

## Build prerequisites

The first source build needs internet access to fetch pinned Python wheels and locked Rust crates. A build can take several minutes. For immediate use, extract the prebuilt portable ZIP and open **Open Sota Folio.cmd**.

## Build and open from source

Start the build in PowerShell from the checkout.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Build\Build-Windows.ps1
```

The script creates a local virtual environment, installs the pinned Python packages, builds Boko and the Kindle USB helper, and opens the app. Use `-Target Check` to build and validate without opening the window. Pass `-Python` or `-Cargo` with the executable path if the default tool is unavailable.

Run these commands from the checkout with the virtual environment's Python.

```powershell
.\.venv\Scripts\python.exe -m sota_folio.convert --help
.\.venv\Scripts\python.exe -m sota_folio.pdf --help
```

The first command opens the multi-format conversion help. The second opens the PDF inspection and conversion help. Use `python -m sota_folio` to open the desktop app. The optional native lossless JPEG optimizer uses `runtime/turbojpeg/turbojpeg.dll` when supplied.

## Source layout

| Folder | What it contains |
| --- | --- |
| [sota_folio](../sota_folio) | Windows interface and shared file, image, and filename helpers |
| [sota_folio/app.py](../sota_folio/app.py) | Main window. `tool_tabs.py` holds the Clean, Shrink and Read tabs, `books.py` the per-book settings and result labels, `jobs.py` background work, and `preferences.py` the remembered choices |
| [sota_folio/convert](../sota_folio/convert) | Conversion pipeline, document import, and format-specific code for EPUB, KFX, AZW3, and MOBI |
| [sota_folio/pdf](../sota_folio/pdf) | PDF conversion, scan detection, OCR, illustration cropping, and PDF watermark cleanup |
| [sota_folio/kindle](../sota_folio/kindle) | Kindle USB transfer and cover thumbnails |
| [sota_folio/review](../sota_folio/review) | Optional AI review, review UI, and key storage |
| [sota_folio/reader](../sota_folio/reader) | Loopback browser reader, bundled rendering assets, and local reading positions |
| [Source/boko](../Source/boko) | Modified Rust KFX writer |
| [Build](../Build) | Build scripts, Windows USB helper source, and regression checks |

## Verify changes to Boko

Run the Rust tests from the repository root with the Windows Rust toolchain. Rebuild the local helper before running the application tests so that the Python checks use the revised executable.

```powershell
cargo test --manifest-path .\Source\boko\Cargo.toml --locked --no-fail-fast
.\Build\Prepare-Windows.ps1
.\runtime\python.exe -B -X utf8 -m Build.build check
```

The resolved KFX dump reads structured Ion entities and skips raw media and font payloads. The Rust regression checks that links and anchors remain visible in a book with artwork. The application tests also distinguish an unavailable diagnostic from a position mismatch and check that repeated unknown glyphs survive an EPUB and KFX round trip. Existing KFX repairs must stop if the diagnostic cannot verify the result.

## Rebuild a local portable copy

For changes to the Python code, documentation or screenshots, open PowerShell in the extracted **Sota Folio** folder. Keep a backup of any previous ZIP in `dist`. Use the included runtime and native helpers to run the checks and build the portable archive.

```powershell
& ".\Build Sota Folio.cmd" zip
```

The build runs the test suite, writes a temporary archive, checks its integrity and tests an extracted copy before replacing `dist/sota-folio-windows-x64.zip`. Pass `check` instead of `zip` to run the tests alone. Changes to Boko or the USB helper require recompiling those components using the full build below.

## Rebuild the portable and source ZIPs

Download both ZIPs from the same trusted release. Keep the input files outside the checkout's `dist/` folder and pass their paths to the build command.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Build\Build-Windows.ps1 `
  -Target Portable -PortableZip "sota-folio-windows-x64.zip" `
  -SourceZip "sota-folio-source.zip"
```

The command verifies the portable ZIP against its source manifest, uses the matching Windows runtime and dependency sources, and compiles the native helpers from the current checkout. It writes the portable ZIP, its corresponding source ZIP, and `SHA256SUMS.txt` to `dist/`. The release build uses the bundled Rust crate sources offline. A change to the pinned Python or Cargo dependencies requires an updated release pair.

The GitHub **Windows build** workflow builds the source on pushes and pull requests. Run it with an existing release tag to build a new portable and source pair on GitHub. [Release instructions](RELEASING.md)

## KFX image descriptions

The EPUB importer in `Source/boko/src/dom/transform.rs` resolves local `aria-describedby` references to hidden text blocks. The cover writer in `Source/boko/src/export/kfx/content.rs` stores the result in the image’s KFX alt-text field. Visible captions, linked notes and navigation remain separate. The Python preparation step in `sota_folio/convert/kfx/navigation.py` also handles descriptions hidden with inline styles.

After changing either path, rebuild Boko and run `python -m Build.test_kfx_linked_images` from the project root. The tests convert a synthetic EPUB directly with Boko and through Sōta Folio, then read back the KFX to check the image description and visible text. Run `cargo test --locked --lib hidden_image_description` from `Source/boko` for the Rust checks.
