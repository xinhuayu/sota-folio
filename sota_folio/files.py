"""Temporary output files and retries for Windows file locks."""

import tempfile
import time
from contextlib import contextmanager
from pathlib import Path


def retry_file_lock(operation):
    for delay in (0.1, 0.2, 0.4, 0.8, 1.6, None):
        try:
            return operation()
        except OSError as error:
            if delay is None or getattr(error, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)


@contextmanager
def staged_book(dest, force, cleanup_warnings):
    if dest.exists() and not force:
        raise FileExistsError(f"Output exists: {dest}. Use --force to replace it.")

    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=dest.parent, prefix=dest.suffix.lower() + "-", suffix=".tmp", delete=False
    ) as handle:
        staged = Path(handle.name)
    try:
        yield staged
        move = staged.replace if force else staged.rename
        try:
            retry_file_lock(lambda: move(dest))
        except PermissionError as error:
            raise PermissionError(
                f"Could not save {dest.name}. If the book is open in another app, "
                "close it and retry, or choose a different output name or folder."
            ) from error
    finally:
        try:
            retry_file_lock(lambda: staged.unlink(missing_ok=True))
        except OSError:
            cleanup_warnings.append(f"Windows could not remove the temporary file {staged}.")
