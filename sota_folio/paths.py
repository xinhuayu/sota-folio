"""Paths to the native tools beside the application package."""

from pathlib import Path


APP_DIR = Path(__file__).resolve().parent
RUNTIME_DIR = APP_DIR.parent / "runtime"
LOGO_PATH = APP_DIR / "assets" / "sota-folio-logo.png"
