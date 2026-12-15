"""Scan routing, selective line retries and page-level recovery."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import subprocess

import pymupdf

from sota_folio.pdf import paddle_worker as worker, scanner


def main():
    assert worker.uncertain(("text", .98, .63))
    assert worker.uncertain(("text", .88, .82))
    assert not worker.uncertain(("text", .98, .85))
    assert worker.prefer_retry(("text", .97, .63), ("test", .999, .98))
    assert not worker.prefer_retry(("text", .89, .43), ("t", .99, .99))
    assert not worker.prefer_retry(("text", .89, .43), ("test", .87, .73))

    def incomplete(cmd, **kwargs):
        out = Path(cmd[-1])
        row = dict(text="A readable scanned line", x=27, y=54, right=270, bottom=81)
        result = dict(rows=[row], stats=dict(uncertain=1, retried=1, changed=1))
        (out / "1.json").write_text(json.dumps(result))
        (out / "2.json").write_text("incomplete")
        raise subprocess.TimeoutExpired(cmd, 30)

    with pymupdf.open() as doc, TemporaryDirectory() as temp:
        pack = Path(temp)
        (pack / "small_det.onnx").touch()
        doc.new_page()
        doc.new_page()
        stats = {}
        with patch.object(worker, "PACK", pack), \
                patch.object(scanner.subprocess, "run", side_effect=incomplete), \
                patch.object(scanner, "_windows_ocr", return_value={2: ["fallback"]}) as windows:
            found = scanner.local_ocr(doc, [1, 2], "zh-CN", clean_background=False, stats=stats)
            assert windows.call_args.args[1] == [2]
            assert found[1][0]["x"] == 10 and found[2] == ["fallback"]
            assert stats["retried"] == 1 and stats["paddle_pages"] == [1]
        with patch.object(scanner, "_paddle_pages") as small, \
                patch.object(scanner, "_windows_ocr", return_value={}) as windows:
            assert scanner.local_ocr(doc, [], "en-US") == {}
            windows.assert_not_called()
            scanner.local_ocr(doc, [1], "en-US", engine="windows")
            small.assert_not_called()
            windows.assert_called_once()
        # A real text page must never be sent for recognition.
        text_page = doc.new_page()
        text_page.insert_text((30, 100), "An existing readable paragraph about the sample document.\n" * 8)
        assert not scanner.ocr_candidate(text_page)
        assert scanner.preferred_engine(doc) == "windows"
        image = text_page.get_pixmap()
        scan = doc.new_page()
        scan.insert_image(scan.rect, pixmap=image)
        assert scanner.preferred_engine(doc) == "paddle"
        digital = doc.new_page()
        digital.insert_text((30, 100), "Digital pages have searchable native text already." * 2)
        assert scanner.preferred_engine(doc) == "windows"
        with patch.object(scanner, "_paddle_pages", return_value={4: ["scan"]}) as small, \
                patch.object(scanner, "_windows_ocr", return_value={4: ["fast"]}) as windows:
            assert scanner.local_ocr(doc, [4], "en-US")[4] == ["fast"]
            small.assert_not_called()
            assert scanner.local_ocr(doc, [4], "en-US", engine="paddle")[4] == ["scan"]
            windows.assert_called_once()
            windows.side_effect = scanner.OcrLanguageUnavailable("missing pack")
            assert scanner.local_ocr(doc, [4], "en-US")[4] == ["scan"]
            try:
                scanner.local_ocr(doc, [4], "en-US", engine="windows")
            except scanner.OcrLanguageUnavailable:
                pass
            else:
                raise AssertionError("Windows-only override was ignored")
        # An invisible OCR layer does not make a scan a digital page.
        digital.insert_image(digital.rect, pixmap=image)
        assert scanner.preferred_engine(doc) == "paddle"
    if (worker.PACK / "small_det.onnx").is_file():
        # Verify actual model loading and inference in the packaged Python process.
        import sys
        with TemporaryDirectory() as folder:
            source = Path(folder) / "pages"
            source.mkdir()
            with pymupdf.open() as doc:
                page = doc.new_page(width=520, height=180)
                page.insert_text((25, 92), "Automatic recognition sample", fontsize=24)
                page.get_pixmap(matrix=pymupdf.Matrix(2, 2)).save(source / "1.png")
            subprocess.run([sys.executable, "-B", "-X", "utf8", "-m",
                            "sota_folio.pdf.paddle_worker", str(source), folder],
                           cwd=worker.PACK.parents[1], check=True, timeout=90)
            rows = json.loads((Path(folder) / "1.json").read_text("utf8"))["rows"]
            assert "recognition" in " ".join(row["text"] for row in rows).lower(), rows
    print("PaddleOCR routing, confidence checks, partial worker failure and Windows fallback passed.")


if __name__ == "__main__":
    main()
