"""Check the source checkout or build a portable Windows ZIP."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parent.parent
PACKAGE_ROOT = "Sota Folio"
ZIP_NAME = "sota-folio-windows-x64.zip"
APP_FILES = (
    "ai_integrity.py", "ai_key_store.py", "ai_review_ui.py",
    "azw3_high_quality.py", "azw3_image_compression.py", "azw3_jpeg_compatibility.py",
    "book_checks.py", "book_cleanup.py", "book_documents.py", "book_export.py",
    "book_filenames.py", "book_kfx.py", "book_pipeline.py", "book_repair.py",
    "epub_jpeg_compatibility.py", "epub_to_azw3.py", "epub_watermarks.py",
    "kfx_image_compression.py", "kfx_navigation.py", "kindle_cover.py", "kindle_transfer.py",
    "local_ocr.ps1", "lossless_images.py", "mobi_conversion.py", "pdf_to_epub.py",
    "pdf_to_epub_app.pyw", "pdf_watermarks.py", "Open Sota Folio.cmd",
    "Build Sota Folio.cmd", "README.md", "LICENSE", "Build/build.py", "Build/KindleUsb.cs",
    "Build/Prepare-Windows.ps1", "Build/Build-Windows.ps1", "Build/make_release.py",
    "requirements.txt", "docs/DEVELOPMENT.md", "docs/AI_REVIEW.md", "docs/RELEASING.md",
    ".gitattributes", ".gitignore", ".github/workflows/windows.yml",
)
TESTS = (
    "test_azw3_structure", "test_compact_azw3", "test_text_boundaries", "test_pdf_page_ranges",
    "test_kindle_transfer", "test_image_quality", "test_review_fixes", "test_scan_headings",
    "test_mobi_conversion", "test_kindle_replace", "test_pdf_layout", "test_aged_scans",
    "test_document_pipeline", "test_epub_jpeg", "test_kfx_linked_images",
    "test_kindle_navigation", "test_ai_integrity", "test_ai_recovery", "test_runtime_security",
)
ARCHIVES = (
    "pymupdf-1.28.2.tar.gz", "mupdf-1.28.2-source.tar.gz", "KindleUnpack.zip",
    "chardet-5.2.0.tar.gz", "html5lib-1.1.tar.gz", "markdown-3.9.tar.gz", "six-1.17.0.tar.gz",
)
RUNTIME_FILES = (
    "python.exe", "pythonw.exe", "python3.dll", "python312.dll", "python312._pth",
    "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt", "kindle_usb.exe",
    "boko/boko.exe", "boko/STIXTwoMath-Regular.otf",
)
RUNTIME_TREES = ("Lib", "DLLs", "packages", "tcl", "turbojpeg")
EXCLUDED_PARTS = {"__pycache__", "target", ".git", "work", "dist", "source-pages", "vendor"}
PRIVATE_SUFFIXES = {".pyc", ".pyo", ".pdf", ".epub", ".azw", ".azw3", ".kfx", ".mobi", ".prc",
                    ".docx", ".pem", ".key", ".pfx", ".p12", ".log", ".pdb"}


def test_suite(python):
    for name in TESTS:
        subprocess.run([str(python), "-B", "-X", "utf8", "-m", f"Build.{name}"], cwd=ROOT, check=True)


def tree_files(folder):
    if not folder.is_dir():
        raise FileNotFoundError(folder)
    for path in folder.rglob("*"):
        relative = path.relative_to(folder)
        if (path.is_file()
                and not set(relative.parts).intersection(EXCLUDED_PARTS)
                # pip console launchers can embed the installation's Python path.
                and not (folder.name == "packages" and relative.parts[0] == "bin")
                and path.suffix.lower() not in PRIVATE_SUFFIXES
                and not path.name.startswith((".env", "Conversion report"))
                and path.name not in {"Review.json", "Review.html", "openai-key.bin"}):
            yield path


def package_files():
    paths = [ROOT / name for name in APP_FILES]
    paths.extend(ROOT / "Build" / f"{test}.py" for test in TESTS)
    paths.extend(ROOT / "runtime" / name for name in RUNTIME_FILES)
    paths.extend(ROOT / "Source" / "archives" / name for name in ARCHIVES)
    for directory in ("_mobi", "_kf8", "Licenses", "Source/boko", "Source/fonts"):
        paths.extend(tree_files(ROOT / directory))
    for directory in RUNTIME_TREES:
        paths.extend(tree_files(ROOT / "runtime" / directory))
    for path in paths:
        if not path.is_file():
            raise FileNotFoundError(f"Missing portable build input: {path.relative_to(ROOT)}. See docs/DEVELOPMENT.md.")
    return sorted(set(paths))


def build_zip():
    paths = package_files()
    test_suite(ROOT / "runtime" / "python.exe")
    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="package-", dir=output) as stage:
        package = Path(stage) / ZIP_NAME
        with zipfile.ZipFile(package, "w", compresslevel=6) as archive:
            for path in paths:
                relative = path.relative_to(ROOT)
                mode = zipfile.ZIP_STORED if relative.parts[:2] == ("Source", "archives") else zipfile.ZIP_DEFLATED
                archive.write(path, f"{PACKAGE_ROOT}/{relative.as_posix()}", mode)
        with tempfile.TemporaryDirectory(prefix="sota-folio-check-") as unpacked:
            with zipfile.ZipFile(package) as archive:
                corrupt = archive.testzip()
                if corrupt:
                    raise ValueError(f"ZIP integrity check failed: {corrupt}")
                archive.extractall(unpacked)
            release = Path(unpacked) / PACKAGE_ROOT
            subprocess.run([str(release / "runtime" / "python.exe"), "-B", "-X", "utf8",
                            "-m", "Build.test_runtime_security"], cwd=release, check=True)
        destination = output / ZIP_NAME
        package.replace(destination)
        print(f"Built {destination}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", nargs="?", choices=("check", "zip"), default="zip")
    args = parser.parse_args()
    try:
        if os.name != "nt":
            raise OSError("The Windows app and portable build require Windows.")
        if args.target == "check":
            test_suite(sys.executable)
        else:
            build_zip()
    except (OSError, ValueError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        parser.exit(1, f"Build failed: {error}\n")


if __name__ == "__main__":
    main()
