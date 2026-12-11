"""Check the reader's offline routes, isolation, and position storage."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request, urlopen

from sota_folio.reader.server import BrowserReader
from sota_folio.reader.__main__ import main


class BrowserReaderTests(unittest.TestCase):
    def test_standalone_command_opens_book_and_stops(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "sample ebook.epub"
            source.write_bytes(b"book selected on the command line")
            opened = []

            def browser(url, *, new):
                opened.append(url)
                parts = urlsplit(url)
                book = parse_qs(parts.query)["book"][0]
                with urlopen(f"{parts.scheme}://{parts.netloc}{parts.path}books/{book}", timeout=5) as reply:
                    self.assertEqual(reply.read(), source.read_bytes())
                return True

            with patch("sota_folio.reader.server.webbrowser.open", side_effect=browser), patch("builtins.input", return_value=""):
                main([str(source)])
            self.assertEqual(len(opened), 1)
            with self.assertRaises(OSError):
                urlopen(opened[0], timeout=3)

    def test_offline_preview_lifecycle(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "样本.epub"
            path.write_bytes(b"sample contents")
            state = Path(folder) / "positions.sqlite3"
            reader = BrowserReader(state)
            self.addCleanup(reader.close)
            root = reader.url()
            origin = f"http://{urlsplit(root).netloc}"
            self.assertTrue(origin.startswith("http://127.0.0.1:"))
            with urlopen(root, timeout=5) as response:
                self.assertIn("strict-dynamic", response.headers["Content-Security-Policy"])
                self.assertIn(b"Table of contents", response.read())
            for asset in ("reader.js", "reader.css", "foliate/view.js", "foliate/deps/zip.js", "foliate/deps/fflate.js"):
                with urlopen(root + asset, timeout=5) as response:
                    self.assertTrue(response.read())

            book_id = parse_qs(urlsplit(reader.url(path)).query)["book"][0]
            with urlopen(root + "books/" + book_id, timeout=5) as response:
                self.assertEqual(response.headers["X-Sota-Book-Name"], quote(path.name, safe=""))
                self.assertEqual(response.read(), b"sample contents")
            for request in (
                Request(origin + "/read-me"),
                Request(root + "books/unknown"),
                Request(root + "%2e%2e/%2e%2e/server.py"),
                Request(root + "reader.js", headers={"Host": "outside.invalid"}),
                Request(root + "kfx", b"external", headers={"Origin": "https://outside.invalid"}),
            ):
                with self.assertRaises(HTTPError) as denied:
                    urlopen(request, timeout=5)
                self.assertEqual(denied.exception.code, 404)
                denied.exception.close()

            with patch("sota_folio.reader.server.preview_kfx", return_value=b"PK\x03\x04epub") as convert:
                with urlopen(Request(root + "kfx", b"unencrypted sample", headers={"Origin": origin}), timeout=5) as response:
                    self.assertEqual(response.read(), b"PK\x03\x04epub")
                convert.assert_called_once_with(b"unencrypted sample")

            position_key = "positions/" + "1" * 64
            location = "epubcfi(/6/2!/4/2)"
            request = Request(root + position_key, json.dumps(location).encode(), headers={"Origin": origin})
            with urlopen(request, timeout=5) as response:
                self.assertEqual(json.load(response)["location"], location)
            reader.close()
            with urlopen(reader.url() + position_key, timeout=5) as response:
                self.assertEqual(json.load(response)["location"], location)
            self.assertEqual(path.read_bytes(), b"sample contents")
            reader.close()


if __name__ == "__main__":
    unittest.main()
