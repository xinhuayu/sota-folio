"""Paths to the native tools beside the application package."""

from pathlib import Path


APP_DIR = Path(__file__).resolve().parent
CLEANER_MESSAGE = "sota-folio:"     # starts each line the PDF cleaner sends to the main window
RUNTIME_DIR = APP_DIR.parent / "runtime"
LOGO_PATH = APP_DIR / "assets" / "sota-folio-logo.png"
