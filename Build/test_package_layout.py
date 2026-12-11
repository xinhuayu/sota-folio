"""Check the moved modules and the paths used to launch native tools."""

from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pymupdf
from PIL import Image

from sota_folio.convert.azw3._kf8 import records
from sota_folio.convert.kfx.writer import BOKO
from sota_folio.convert.mobi._mobi import kindleunpack
from sota_folio.kindle import transfer
from sota_folio.paths import LOGO_PATH, RUNTIME_DIR
from sota_folio.pdf import scanner


def main():
    app = RUNTIME_DIR.parent / "sota_folio"
    # The embedded runtime can import through an 8.3 Windows directory alias.
    assert Path(records.__file__).parent.samefile(app / "convert" / "azw3" / "_kf8")
    assert Path(kindleunpack.__file__).parent.samefile(app / "convert" / "mobi" / "_mobi")
    assert BOKO == RUNTIME_DIR / "boko" / "boko.exe" and BOKO.is_file()
    with Image.open(LOGO_PATH) as logo:
        assert logo.mode == "RGBA" and logo.getchannel("A").getextrema() == (0, 255)

    def fake_ocr(command, **kwargs):
        worker = Path(command[command.index("-File") + 1])
        assert worker.is_file() and worker.samefile(app / "pdf" / "local_ocr.ps1")
        images, results = map(Path, command[-3:-1])
        assert (images / "1.png").is_file()
        results.mkdir()
        rows = [{"text": "Readable scanned line", "x": 0, "y": 0, "right": 40, "bottom": 12}]
        (results / "1.json").write_text(json.dumps(rows), encoding="utf-8")

    with pymupdf.open() as document, patch.object(scanner.subprocess, "run", side_effect=fake_ocr):
        document.new_page()
        lines = scanner.local_ocr(document, [1], "en-US")
    assert lines[1][0]["text"] == "Readable scanned line"

    def fake_usb(command, **kwargs):
        helper = Path(command[0])
        assert helper.is_file() and helper.samefile(RUNTIME_DIR / "kindle_usb.exe")
        assert json.loads(Path(command[1]).read_text(encoding="utf-8")) == {"action": "discover"}
        Path(command[2]).write_text('{"devices": []}', encoding="utf-8")
        return nullcontext(Mock(wait=Mock(return_value=0)))

    with patch.object(transfer.subprocess, "Popen", side_effect=fake_usb):
        assert transfer._shell({"action": "discover"}) == {"devices": []}

    for module, expected in (("sota_folio.convert", "input output"), ("sota_folio.pdf", "{inspect,convert,validate}"),
                             ("sota_folio.reader", "without launching the converter")):
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", module, "--help"],
                                cwd=RUNTIME_DIR.parent, capture_output=True, text=True, check=True)
        assert expected in result.stdout
    with TemporaryDirectory() as temporary:
        malformed = Path(temporary) / "malformed.epub"
        malformed.write_bytes(b"Invalid archive")
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "sota_folio.pdf", "validate", str(malformed)],
                                cwd=RUNTIME_DIR.parent, capture_output=True, text=True)
    assert result.returncode == 1 and result.stderr.startswith("Error:")
    print("Package layout checked: format imports, OCR worker, native helpers and module commands.")


if __name__ == "__main__":
    main()
