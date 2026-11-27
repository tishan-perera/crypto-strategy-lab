"""Thin standard-library HTTP adapter: binds 127.0.0.1 and hands every request to ``app.handle``.

All routing and security lives in ``app.handle``; this module only moves bytes.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from cryptobt.config import DASHBOARD_PORT
from cryptobt.dashboard import app

BIND_HOST = "127.0.0.1"
PACKAGE_ROOT = Path(__file__).resolve().parents[3]  # .../cryptobt
DEFAULT_STATE_DIR = PACKAGE_ROOT / "state"
DEFAULT_STATIC_DIR = Path(__file__).resolve().parent / "static"


def address(port: int) -> tuple[str, int]:
    return (BIND_HOST, port)


def make_handler(*, store, state_dir: Path, static_dir: Path, port: int):
    class Handler(BaseHTTPRequestHandler):
        server_version = "cryptobt-dashboard"
        sys_version = ""
        timeout = 10  # seconds; a stalled client can't hold a thread forever

        def _dispatch(self, method: str) -> None:
            url = urlsplit(self.path)
            try:
                length = max(0, int(self.headers.get("Content-Length") or 0))
            except ValueError:
                length = 0
            # Read at most one byte past the limit so app.handle can see the body is too big.
            body = self.rfile.read(min(length, app.MAX_BODY + 1)) if length else b""
            status, headers, payload = app.handle(
                method, url.path, parse_qs(url.query), dict(self.headers.items()), body,
                store=store, state_dir=state_dir, static_dir=static_dir, port=port)
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(payload)
            if length > len(body):
                self.close_connection = True  # unread body left on the socket

        def do_GET(self):  # noqa: N802 (http.server naming)
            self._dispatch("GET")

        def do_POST(self):  # noqa: N802
            self._dispatch("POST")

        # Everything else still goes through handle, so it gets 405 with the security headers.
        def do_HEAD(self):  # noqa: N802
            self._dispatch("HEAD")

        def do_PUT(self):  # noqa: N802
            self._dispatch("PUT")

        def do_DELETE(self):  # noqa: N802
            self._dispatch("DELETE")

        def do_PATCH(self):  # noqa: N802
            self._dispatch("PATCH")

        def do_OPTIONS(self):  # noqa: N802
            self._dispatch("OPTIONS")

        def log_message(self, format, *args):  # noqa: A002
            pass  # never log URLs: the first one carries the key

    return Handler


def serve(port: int = DASHBOARD_PORT, store=None, state_dir: Path = DEFAULT_STATE_DIR,
          static_dir: Path = DEFAULT_STATIC_DIR, alerts: bool = False) -> None:
    """Serve until killed. ``alerts`` starts the local Needs-you notifier, only once the port
    is bound, so a second copy that can't bind never posts duplicates."""
    if store is None:
        from cryptobt.paper.store import PaperStore

        store = PaperStore(PACKAGE_ROOT / "paper")
    handler = make_handler(store=store, state_dir=Path(state_dir), static_dir=Path(static_dir),
                           port=port)
    with ThreadingHTTPServer(address(port), handler) as httpd:
        if alerts:
            from cryptobt.dashboard import alerts as needs_alerts
            needs_alerts.start_thread(store)
        httpd.serve_forever()
