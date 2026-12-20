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


def test_file_drop():
    from sota_folio.drop import split_drop
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        files = [folder / name for name in ("first book.EPUB", "中文 文档.pdf", "art.KFX", "skip.exe")]
        for file in files:
            file.touch()
        items = [*files, files[0], folder]
        assert split_drop(items) == (tuple(files[:2]), (files[2],), (files[3], folder))
        if sys.platform != "win32":
            return
        import ctypes as ct
        import struct
        import tkinter as tk
        from sota_folio.drop import install

        root = tk.Tk()
        try:
            root.withdraw()
            root.update_idletasks()
            received = []
            install(root, received.append)
            kernel = ct.WinDLL("kernel32")
            user = ct.WinDLL("user32")
            ptr = ct.c_void_p
            kernel.GlobalAlloc.argtypes = [ct.c_uint, ct.c_size_t]
            kernel.GlobalAlloc.restype = ptr
            kernel.GlobalLock.argtypes = [ptr]
            kernel.GlobalLock.restype = ptr
            kernel.GlobalUnlock.argtypes = [ptr]
            user.GetAncestor.argtypes = [ptr, ct.c_uint]
            user.GetAncestor.restype = ptr
            user.PostMessageW.argtypes = [ptr, ct.c_uint, ct.c_size_t, ct.c_ssize_t]
            user.PostMessageW.restype = ct.c_ssize_t
            hwnd = user.GetAncestor(root.winfo_id(), 2)
            names = tuple(map(str, files))
            payload = struct.pack("<5I", 20, 0, 0, 0, 1) + ("\0".join(names) + "\0\0").encode("utf-16le")
            for _ in range(2):
                block = kernel.GlobalAlloc(0x42, len(payload))
                address = kernel.GlobalLock(block)
                assert address
                ct.memmove(address, payload, len(payload))
                kernel.GlobalUnlock(block)
                assert user.PostMessageW(hwnd, 0x233, block, 0)
            # Pump real posted messages inside Tcl, as Explorer does.
            # A synchronous SendMessage bypasses the critical thread transition.
            def finish():
                if len(received) >= 2:
                    root.quit()
                else:
                    root.after(25, finish)
            finish()
            timeout = root.after(4000, root.quit)
            root.mainloop()
            root.after_cancel(timeout)
            assert received == [names, names]
        finally:
            root.destroy()


def main():
    from Build.build import tree_files
    with TemporaryDirectory() as temporary:
        folder = Path(temporary)
        for filename in ("README.md", "book.odt", "settings.local.json", "reader.sqlite3",
                         "review.JSON", "notes.sdr/data.bin", "CONVERSION REPORT 1.json"):
            entry = folder / filename
            entry.parent.mkdir(exist_ok=True)
            entry.touch()
        assert list(tree_files(folder)) == [folder / "README.md"]
    test_file_drop()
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
        lines = scanner.local_ocr(document, [1], "en-US", engine="windows")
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
