# Build and run Sōta Folio on Windows

## Developer tools

- Windows 10 or 11, x64.
- Python 3.12 x64 with Tcl/Tk and pip.
- Stable Rust for `x86_64-pc-windows-msvc` and Visual Studio Build Tools with **Desktop development with C++** and a Windows SDK. The Kindle USB helper uses the Windows .NET Framework C# compiler.
- OpenSSL or Git for Windows with OpenSSL for a checked build.

Install the Windows OCR language packs you plan to use. The first source build needs internet access to fetch pinned Python wheels and locked Rust crates. A build can take several minutes. For immediate use, extract the prebuilt portable ZIP and open **Open Sota Folio.cmd**.

## Build and open from source

Start the build in PowerShell from the checkout.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Build\Build-Windows.ps1
```

The script creates a local virtual environment, installs the pinned Python packages, builds Boko and the Kindle USB helper, and opens the app. Use `-Target Check` to build and validate without opening the window. Pass `-Python` or `-Cargo` with the executable path if the default tool is unavailable.

For scripted conversions, run `book_pipeline.py --help` or `pdf_to_epub.py --help` with the virtual environment's Python. The optional native lossless JPEG optimizer uses `runtime/turbojpeg/turbojpeg.dll` when supplied.

## Rebuild the portable and source ZIPs

Download both ZIPs from the same trusted release. Keep the input files outside the checkout's `dist/` folder and pass their paths to the build command.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Build\Build-Windows.ps1 `
  -Target Portable -PortableZip "sota-folio-windows-x64.zip" `
  -SourceZip "sota-folio-source.zip"
```

The command verifies the portable ZIP against its source manifest, uses the matching Windows runtime and dependency sources, and compiles the native helpers from the current checkout. It writes the portable ZIP, its corresponding source ZIP, and `SHA256SUMS.txt` to `dist/`. The release build uses the bundled Rust crate sources offline. A change to the pinned Python or Cargo dependencies requires an updated release pair.

The GitHub **Windows build** workflow builds the source on pushes and pull requests. Run it with an existing release tag to build a new portable and source pair on GitHub. [Release instructions](RELEASING.md)
