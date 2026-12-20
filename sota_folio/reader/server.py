"""Serve the ebook reader on an authenticated loopback address."""

import json
import os
import re
import secrets
import sqlite3
import subprocess
import threading
import webbrowser
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urlsplit

from sota_folio.paths import RUNTIME_DIR


WEB = Path(__file__).with_name("web")
BOKO = RUNTIME_DIR / "boko" / "boko.exe"
EXTENSIONS = frozenset((".epub", ".azw3", ".kfx"))
BOOK_LIMIT = 256 * 1024 * 1024
BOOK_ID = re.compile(r"[0-9a-f]{64}\Z")
ASSETS = {".js": "text/javascript", ".css": "text/css", ".html": "text/html"}


def preview_kfx(data):
    """Render a reflowable KFX through a temporary EPUB held in memory."""
    if not BOKO.is_file():
        raise ValueError("The bundled Boko converter is missing. Extract the full portable ZIP.")
    completed = subprocess.run(
        [str(BOKO), "convert", "-", "-", "-f", "kfx", "-t", "epub", "-q"],
        input=data, capture_output=True, timeout=90,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode or not completed.stdout.startswith(b"PK\x03\x04"):
        raise ValueError("Boko could not read this KFX. Choose a complete, unencrypted KFX book.")
    return completed.stdout


class _ReaderServer(ThreadingHTTPServer):
    def __init__(self, state_file):
        super().__init__(("127.0.0.1", 0), _ReaderRequest)
        self.address = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.address}"
        self.prefix = "/" + secrets.token_urlsafe(24) + "/"
        self.books = {}
        self.state_file = state_file
        self.conversion = threading.BoundedSemaphore(1)

    def location(self, book_id, value=None):
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.state_file)) as database, database:
            database.execute("CREATE TABLE IF NOT EXISTS positions (book TEXT PRIMARY KEY, cfi TEXT NOT NULL)")
            if value is not None:
                database.execute("INSERT OR REPLACE INTO positions VALUES (?, ?)", (book_id, value))
                return value
            row = database.execute("SELECT cfi FROM positions WHERE book = ?", (book_id,)).fetchone()
            return row[0] if row else None


class _ReaderRequest(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(25)

    def log_message(self, *_args):
        pass

    def _route(self, *, posting=False):
        url = urlsplit(self.path)
        if (url.scheme or url.netloc or self.headers.get("Host") != self.server.address
                or not url.path.startswith(self.server.prefix)
                or self.headers.get("Sec-Fetch-Site") == "cross-site"
                or posting and self.headers.get("Origin") != self.server.origin):
            # On Windows, closing with unread POST bytes can reset the
            # connection before the caller sees the denial. Discard only
            # small bodies with a strict time bound, without parsing them.
            length = self.headers.get("Content-Length", "")
            if posting and re.fullmatch(r"[0-9]{1,4}", length) and int(length) <= 4096:
                try:
                    self.connection.settimeout(.25)
                    self.rfile.read1(int(length))
                except OSError:
                    pass
            self._error(404, "Reader address unavailable.")
            return None
        return unquote(url.path[len(self.server.prefix):])

    def _send(self, data, kind, *, status=200, nonce=None, book_name=None):
        policy = ("default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
                  "connect-src 'self' blob:; frame-src blob:; style-src 'self' 'unsafe-inline' blob:; "
                  "img-src blob: data:; font-src blob: data:; media-src blob: data:; "
                  "object-src 'none'; script-src ")
        policy += f"'nonce-{nonce}' 'strict-dynamic'" if nonce else "'none'"
        try:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Security-Policy", policy)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            if book_name is not None:
                self.send_header("X-Sota-Book-Name", quote(book_name, safe=""))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def _json(self, value, status=200):
        self._send(json.dumps(value).encode(), "application/json", status=status)

    def _error(self, status, message):
        self._json({"error": message}, status)

    def do_GET(self):
        route = self._route()
        if route is None:
            return
        if route.startswith("books/"):
            key = route.removeprefix("books/")
            path = self.server.books.get(key)
            if path is None:
                self._error(404, "Choose the book again in the reader.")
                return
            try:
                with path.open("rb") as stream:
                    data = stream.read(BOOK_LIMIT + 1)
                if len(data) > BOOK_LIMIT:
                    self._error(413, "The reader supports files up to 256 MiB.")
                else:
                    self._send(data, "application/octet-stream", book_name=path.name)
            except OSError:
                self._error(404, "The book is unavailable. Check its location and try again.")
            return
        if route.startswith("positions/"):
            self._position(route)
            return
        asset = (WEB / (route or "index.html")).resolve()
        kind = ASSETS.get(asset.suffix)
        if not kind or not asset.is_relative_to(WEB) or not asset.is_file():
            self._error(404, "Reader resource unavailable.")
            return
        data = asset.read_bytes()
        nonce = None
        if kind == "text/html":
            nonce = secrets.token_urlsafe(24)
            data = data.replace(b"{{NONCE}}", nonce.encode())
        self._send(data, kind + "; charset=utf-8", nonce=nonce)

    def _body(self, limit):
        length = self.headers.get("Content-Length", "")
        if not length.isascii() or not length.isdigit() or len(length) > 10:
            raise ValueError("Missing or invalid request size.")
        size = int(length)
        if not 0 < size <= limit:
            raise ValueError("The request exceeds the reader size limit.")
        data = self.rfile.read(size)
        if len(data) != size:
            raise ValueError("The transfer was interrupted.")
        return data

    def _position(self, route, *, posting=False):
        key = route.removeprefix("positions/")
        if not BOOK_ID.fullmatch(key):
            self._error(404, "Unknown book.")
            return
        try:
            value = None
            if posting:
                value = json.loads(self._body(32768))
                if not isinstance(value, str) or not value.startswith("epubcfi(") or not value.endswith(")"):
                    raise ValueError("Invalid reading position.")
            self._json({"location": self.server.location(key, value)})
        except ValueError:
            self._error(400, "Invalid reading position.")
        except (OSError, sqlite3.Error):
            self._error(500, "Reading position could not be saved or loaded on this computer.")

    def do_POST(self):
        route = self._route(posting=True)
        if route is None:
            return
        if route.startswith("positions/"):
            self._position(route, posting=True)
        elif route != "kfx":
            self._error(404, "Reader address unavailable.")
        elif not self.server.conversion.acquire(blocking=False):
            self._error(503, "Another KFX is being opened. Try again when it finishes.")
        else:
            try:
                self._send(preview_kfx(self._body(BOOK_LIMIT)), "application/epub+zip")
            except ValueError as error:
                self._error(422, str(error))
            except subprocess.TimeoutExpired:
                self._error(504, "Opening this KFX took too long.")
            except OSError:
                self._error(500, "The local KFX converter could not complete the preview.")
            finally:
                self.server.conversion.release()


class BrowserReader:
    def __init__(self, state_file=None):
        self.state_file = (state_file if state_file is not None else
                           Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Sota Folio" / "reader.sqlite3")
        self.server = None

    def url(self, path=None):
        if path is not None:
            path = Path(path).resolve(strict=True)
            if not path.is_file() or path.suffix.lower() not in EXTENSIONS:
                raise ValueError("Choose an EPUB, AZW3, or KFX book.")
        if self.server is None:
            self.server = _ReaderServer(self.state_file)
            threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        url = self.server.origin + self.server.prefix
        if path is not None:
            key = secrets.token_urlsafe(18)
            self.server.books[key] = path
            url += "?" + urlencode({"book": key})
        return url

    def open(self, path=None):
        url = self.url(path)
        if not webbrowser.open(url, new=2):
            raise OSError("Windows could not open the default browser.")

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
