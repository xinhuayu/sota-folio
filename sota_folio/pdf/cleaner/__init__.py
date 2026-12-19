"""Adapted from the local pdfwatermark 0.4.0 project."""
import sys
from sota_folio.paths import RUNTIME_DIR

for folder in (RUNTIME_DIR / "cleanup", RUNTIME_DIR / "ocr" / "lib"):
    if folder.is_dir() and str(folder) not in sys.path:
        sys.path.append(str(folder))

from .core import Candidate, Report, WatermarkError, find_watermarks, preview, remove_watermarks

__all__ = ["Candidate", "Report", "WatermarkError", "find_watermarks", "preview", "remove_watermarks"]
