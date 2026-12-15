"""Cancellation leaves existing outputs intact and releases worker files."""
import sys
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Timer
from unittest.mock import patch

from sota_folio.cancellation import ConversionCancelled, cancellable, checkpoint, run_worker
from sota_folio.convert.pipeline import convert_book


def main():
    request = Event()
    with TemporaryDirectory() as folder:
        root = Path(folder)
        src, dest = root / "input.txt", root / "out.epub"
        src.write_text("Paragraph 01. " * 60, encoding="utf8")
        dest.write_bytes(b"previous")
        inputs = {p: p.read_bytes() for p in root.iterdir()}

        def interrupt(source, raw, **options):
            raw.write_bytes(b"incomplete")
            request.set()
            return {}

        with patch("sota_folio.convert.documents.write_document_epub", interrupt):
            try:
                with cancellable(request):
                    convert_book(src, dest, force=True)
            except ConversionCancelled:
                pass
            else:
                raise AssertionError("Cancellation was ignored")
        assert inputs == {p: p.read_bytes() for p in root.iterdir()}
        checkpoint()  # request must be scoped to this job
        request.clear()
        marker = root / "worker"
        cmd = [sys.executable, "-B", "-c",
               "import pathlib,sys,time; pathlib.Path(sys.argv[1]).touch(); time.sleep(30)", str(marker)]
        timer = Timer(1, request.set)
        timer.start()
        try:
            with cancellable(request):
                run_worker(cmd, timeout=10, capture_output=True, check=True)
        except ConversionCancelled:
            assert marker.exists()
        else:
            raise AssertionError("Worker did not cancel")
        finally:
            timer.cancel()
            timer.join()
        request.clear()
        with cancellable(request):
            result = run_worker([sys.executable, "-B", "-c", "import time;time.sleep(.45);print(42)"],
                                timeout=10, stdout=subprocess.PIPE, encoding="utf8", check=True)
            assert result.stdout.strip() == "42"
            convert_book(src, dest, force=True)
        assert dest.read_bytes().startswith(b"PK")
    print("Cancellation, worker shutdown, output preservation and retry passed.")


if __name__ == "__main__":
    main()
