"""Choices remembered between sessions. Never stores book names, pages or keys."""

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import tempfile

from sota_folio.books import FORMATS


def preferences_file():
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Sota Folio" / "settings.json"


def default_backup_folder():
    downloads = Path.home() / "Downloads"
    legacy = downloads / "Ebook Converter Kindle backups"
    return str(legacy if legacy.is_dir() else downloads / "Sota Folio Kindle backups")


@dataclass
class Preferences:
    output_format: str = "Kindle (KFX)"
    save_folder: str = ""           # blank means beside each source book
    romanize: bool = True
    compact_azw3: bool = False
    backup_folder: str = field(default_factory=default_backup_folder)
    book_defaults: dict = field(default_factory=dict)
    parallel_books: int = 0  # Auto allows four books, including up to two PDFs


def load(path=None):
    """Return usable preferences even when the file is missing or damaged."""
    chosen = Preferences()
    try:
        values = json.loads(Path(path or preferences_file()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return chosen
    if not isinstance(values, dict):
        return chosen
    for name, default in asdict(chosen).items():
        if type(values.get(name)) is type(default):
            setattr(chosen, name, values[name])
    if chosen.output_format not in FORMATS:
        chosen.output_format = Preferences.output_format
    if chosen.parallel_books not in (0, 1, 2, 3):
        chosen.parallel_books = Preferences.parallel_books
    return chosen


def save(preferences, path=None):
    """Write atomically. Losing a preference must never interrupt a conversion."""
    target = Path(path or preferences_file())
    temporary = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=target.parent, prefix=".settings-", suffix=".tmp",
                                         delete=False, encoding="utf-8") as stream:
            temporary = Path(stream.name)
            json.dump(asdict(preferences), stream, ensure_ascii=False, indent=2)
        os.replace(temporary, target)
        return True
    except OSError:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        return False
