# Publish Sōta Folio

Build from a clean checkout of the revision you plan to tag. Keep the previous release pair outside the build output folder. Use the same revision for the portable app, corresponding source, and release tag.

Capture the four tabs and the expanded options and result panels using the Windows launcher at native display scaling. Use generic inputs, a clean preferences folder and no personal paths. Check each screenshot in `docs/images` at full size. Include every referenced PNG in `APP_FILES` in `Build/build.py`. Verify the links in the extracted README.

Before publishing, compare both ZIPs with **SHA256SUMS.txt** and check the portable hash in **SOURCE-MANIFEST.json** inside the source ZIP. Inspect the archive entries for user paths, credentials, review data, books, and converted files. Regression tests should generate synthetic inputs in temporary folders.

## Verify offline OCR

The portable ZIP must include `runtime/ocr` with both Small models, the Medium recognizer, the dictionary and the Windows inference libraries. The source ZIP includes the setup script, pinned wheel list, model checksums and license notices. A first build from an older release without the pack needs network access to prepare it.

Run the packaged OCR test from the extracted Sota Folio directory.

```powershell
.\runtime\python.exe -B -X utf8 -m Build.test_paddle_ocr
```

Check a scanned page with the network disconnected. Confirm the report lists PaddleOCR pages and verify Windows fallback separately with its language pack installed.

## Verify PDF cleanup

Run `runtime\python.exe -B -X utf8 -m Build.test_pdf_cleanup` from the extracted app. Confirm that the portable ZIP contains `runtime/cleanup` and that each file in that directory has a matching SHA-256 entry in the source manifest. The first build from a release without these libraries downloads the pinned wheels in `Build/cleanup-wheels.json`.

Check the preview on both a scanned PDF and a PDF with selectable text. Compare the original and the saved copy, including captions and faint lines. Verify that the original is unchanged and the copy keeps the page count, bookmarks and internal links.

## Release assets

Attach these files to the same tagged GitHub Release.

- **sota-folio-windows-x64.zip** for people who want to use the app.
- **sota-folio-source.zip** for people who want to build or inspect it.
- **SHA256SUMS.txt** for verifying the downloads.

Describe the platform as Windows x64. Tell readers to extract the portable ZIP
and double-click **Open Sota Folio.cmd**. The bundled app works offline for
conversion. Optional AI review sends data only with the user's permission.
The tagged release should correspond to the source used to build both ZIPs.
[Creating a GitHub Release](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository)

## Build subsequent releases

Open **Actions → Windows build → Run workflow**. Enter the tag of a release
that already has the two ZIPs attached. The workflow verifies the pair,
rebuilds the native helpers, and uploads the new ZIPs and checksums as a
workflow artifact. Download it, open the artifact ZIP, and attach the three
files inside it to the new tagged release. Publishing the release is a
separate step.

For a local rebuild, use the same pair with
[Build-Windows.ps1](DEVELOPMENT.md#rebuild-the-portable-and-source-zips).
If Python package versions or Cargo dependencies change, prepare a new
matching runtime and dependency-source set before packaging.
