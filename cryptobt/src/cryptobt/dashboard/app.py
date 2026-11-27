"""The dashboard's whole request logic, as one pure-ish function the server delegates to.

The dashboard is a separate process from the bot. It reads the bot's files and drops
commands into the bot's inbox; it never trades and has no route that could switch to live.

Security, checked on every request:
- ``Host`` must be ``127.0.0.1:<port>`` or ``localhost:<port>`` (blocks DNS rebinding).
- ``GET /?key=<k>`` with the right key sets an HttpOnly, SameSite=Strict cookie (kept 30
  days, so a browser restart doesn't log you out) and redirects to ``/``; every other GET
  needs that cookie. The cookie holds HMAC-SHA256(key, "cookie"), so deleting the key file
  logs every browser out. The served page carries the key for the ``X-Dashboard-Key``
  header, so the cookie is as sensitive as the key; it is only ever sent to 127.0.0.1.
- ``POST /api/command`` also needs ``X-Dashboard-Key``, an ``Origin`` equal to the
  dashboard's own origin, ``Content-Type: application/json`` and a body of at most 1 KB.
- Keys are compared in constant time and never echoed except into the served page.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import html
import json
import math
import re
from pathlib import Path

from cryptobt.dashboard import research
from cryptobt.paper import version
from cryptobt.paper.store import COMMANDS

COOKIE = "sl_key"
MAX_BODY = 1024
ALIVE_WINDOW = dt.timedelta(minutes=30)  # 2 bars
CONFIRM = {"flatten": "FLATTEN", "stop": "STOP"}
FONTS_DIR = Path(__file__).resolve().parents[1] / "report" / "assets"
FONTS = frozenset({"Inter-Regular.ttf", "Inter-SemiBold.ttf", "JetBrainsMono-Regular.ttf"})
STATIC_NAME = re.compile(r"[A-Za-z0-9._-]+")  # used with fullmatch
CONTENT_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".ttf": "font/ttf",
    ".html": "text/html; charset=utf-8",
}
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "font-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'none'"),
}
NOT_RESPONDING = {
    "kind": "not_responding",
    "text": "The bot hasn't checked in for over 30 minutes. It may have crashed or the Mac "
            "may be asleep.",
}
FORBIDDEN_PAGE = (
    "<!doctype html><meta charset=utf-8>"
    "<meta name=viewport content=\"width=device-width,initial-scale=1\">"
    "<title>Log in to Crypto Strategy Lab</title>"
    "<style>body{margin:0;background:#F8FAFC;color:#0B1F33;"
    "font:15px/1.6 Inter,system-ui,-apple-system,sans-serif}"
    "header{background:#0B1F33;color:#F8FAFC;padding:14px 24px;font-weight:600;"
    "border-bottom:2px solid #14B8A6}"
    "main{max-width:640px;margin:48px auto;padding:0 24px}"
    "h1{font-size:20px;font-weight:600;margin:0 0 8px}"
    "pre{background:#fff;border:1px solid rgba(11,31,51,.12);border-radius:12px;"
    "padding:12px 16px;overflow-x:auto;font:13px/1.5 'JetBrains Mono',ui-monospace,monospace}"
    "p{color:rgba(11,31,51,.75)}</style>"
    "<header>Crypto Strategy Lab</header><main>"
    "<h1>This browser isn't logged in</h1>"
    "<p>Run this in Terminal. It opens the dashboard in Chrome, already logged in:</p>"
    "<pre>cd ~/Crypto-Bot/cryptobt\n../.venv/bin/python -m cryptobt paper open</pre>"
    "<p>To copy the link instead, run <code>paper url</code> in place of "
    "<code>paper open</code>. Use the link exactly as printed, with 127.0.0.1: "
    "a login on localhost doesn't carry over. The login lasts 30 days, or until the "
    "dashboard key is changed.</p></main>"
).encode()

Response = tuple[int, dict, bytes]

# Which code is running: the checkout's HEAD now (cached), and the dashboard's own at start.
HEAD = version.CachedHead()
DASHBOARD_COMMIT = version.head_commit()
KICKSTART = "launchctl kickstart -k gui/$(id -u)/com.cryptobt.{}"


def _code_changed(bot_commit: str | None) -> tuple[dict, dict | None]:
    """(running_code, needs-you item or None). Unknown versions never raise an item."""
    head = HEAD()
    running = {"bot": bot_commit, "dashboard": DASHBOARD_COMMIT, "checkout": head}
    if not head:
        return running, None
    stale = [name for name, c in (("paper-bot", bot_commit), ("paper-dashboard", DASHBOARD_COMMIT))
             if c and c != head]
    if not stale:
        return running, None
    who = " and ".join("the bot" if n == "paper-bot" else "the dashboard" for n in stale)
    cmds = " then ".join(KICKSTART.format(n) for n in stale)
    return running, {"kind": "code_changed",
                     "text": f"The code changed since {who} started (checkout at {head[:7]}). "
                             f"Restart to run it: {cmds}"}


# -- responses --------------------------------------------------------------

def _resp(status: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8",
          **extra: str) -> Response:
    headers = {**SECURITY_HEADERS, "Content-Type": ctype, **extra}
    return status, headers, body


def _text(status: int, msg: str) -> Response:
    return _resp(status, msg.encode())


def _json_clean(v):
    if isinstance(v, dict):
        return {str(k): _json_clean(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_json_clean(x) for x in v]
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def _json(status: int, obj) -> Response:
    body = json.dumps(_json_clean(obj), allow_nan=False).encode()
    return _resp(status, body, "application/json")


def _forbidden_api() -> Response:
    return _text(403, "Forbidden")


# -- request parsing --------------------------------------------------------

def _lower(headers: dict) -> dict[str, str]:
    return {str(k).lower(): str(v) for k, v in headers.items() if v is not None}


def _query_value(query: dict, name: str) -> str | None:
    v = query.get(name)
    if isinstance(v, (list, tuple)):
        v = v[0] if v else None
    return v if isinstance(v, str) else None


def _same(a: str | None, b: str) -> bool:
    if a is None:
        return False
    return hmac.compare_digest(a.encode("utf-8", "surrogateescape"), b.encode("utf-8"))


def _cookie_values(header: str | None) -> list[str]:
    out = []
    for part in (header or "").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name == COOKIE:
            out.append(value.strip())
    return out


def cookie_value(key: str) -> str:
    """What the cookie holds: derived from the key, never the key itself."""
    return hmac.new(key.encode("utf-8"), b"cookie", hashlib.sha256).hexdigest()


def _has_cookie(h: dict[str, str], key: str) -> bool:
    expected = cookie_value(key)
    return any(_same(v, expected) for v in _cookie_values(h.get("cookie")))


# -- routes -----------------------------------------------------------------

def _page(static_dir: Path, key: str) -> Response:
    try:
        text = (Path(static_dir) / "index.html").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return _text(500, "Dashboard page is missing (static/index.html).")
    meta = f'<meta name="dashboard-key" content="{html.escape(key, quote=True)}">'
    m = re.search(r"<head(?:\s[^>]*)?>", text, flags=re.IGNORECASE)
    if m is None:
        return _text(500, "Dashboard page has no <head>.")
    text = text[:m.end()] + meta + text[m.end():]
    return _resp(200, text.encode("utf-8"), CONTENT_TYPES[".html"])


def _parse_time(s) -> dt.datetime | None:
    if not isinstance(s, str):
        return None
    try:
        t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo is not None else t.replace(tzinfo=dt.timezone.utc)


def _paper(store, now: dt.datetime) -> Response:
    try:
        snap = store.read_snapshot()
    except (OSError, ValueError):
        snap = None
    if not isinstance(snap, dict):
        return _json(200, {"status": None, "bot_alive": False, "needs_you": [NOT_RESPONDING]})
    # Before the first check last_check is null; the start moment stands in for it.
    seen = _parse_time(snap.get("last_check")) or _parse_time(snap.get("paper_start"))
    alive = snap.get("status") == "stopped" or (seen is not None and now - seen <= ALIVE_WINDOW)
    needs = snap.get("needs_you")
    needs = list(needs) if isinstance(needs, list) else []
    if not alive:
        needs = [NOT_RESPONDING, *needs]
    commit = snap.get("code_commit")
    running, changed = _code_changed(commit if isinstance(commit, str) else None)
    if changed:
        needs = [*needs, changed]
    return _json(200, {**snap, "bot_alive": alive, "needs_you": needs, "running_code": running})


def _static(name: str, static_dir: Path) -> Response:
    if name.startswith("fonts/"):
        fname = name[len("fonts/"):]
        if fname not in FONTS:
            return _text(404, "Not found")
        path = FONTS_DIR / fname
    else:
        if not STATIC_NAME.fullmatch(name) or name.startswith("."):
            return _text(404, "Not found")
        path = Path(static_dir) / name
    ctype = CONTENT_TYPES.get(path.suffix.lower())
    if ctype is None or not path.is_file():
        return _text(404, "Not found")
    try:
        data = path.read_bytes()
    except OSError:
        return _text(404, "Not found")
    return _resp(200, data, ctype)


def _command(h: dict[str, str], body: bytes, store, key: str, port: int) -> Response:
    # Authentication first; any failure is 403 and nothing is touched.
    if not _has_cookie(h, key) or not _same(h.get("x-dashboard-key"), key):
        return _forbidden_api()
    if h.get("origin") not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
        return _forbidden_api()
    if h.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return _text(415, "Content-Type must be application/json")
    if len(body) > MAX_BODY:
        return _text(413, "Body too large")
    try:
        req = json.loads(body.decode("utf-8"))
    except ValueError:
        return _text(400, "Body must be JSON")
    if not isinstance(req, dict) or not set(req) <= {"cmd", "confirm"}:
        return _text(400, 'Body must be {"cmd": ..., "confirm": ...}')
    cmd = req.get("cmd")
    if not isinstance(cmd, str) or cmd not in COMMANDS:
        return _text(400, f"cmd must be one of {', '.join(COMMANDS)}")
    if cmd in CONFIRM and req.get("confirm") != CONFIRM[cmd]:
        return _text(400, f"{cmd} needs confirm {CONFIRM[cmd]!r}")
    try:
        cid = store.enqueue_command(cmd)
    except (OSError, ValueError):
        return _text(500, "Could not queue the command")
    return _json(202, {"id": cid})


def handle(method: str, path: str, query: dict, headers: dict, body: bytes, *, store,
           state_dir: Path, static_dir: Path, port: int, now: dt.datetime | None = None,
           data_cache: Path | None = None) -> Response:
    """Answer one request: (status, headers, body). ``path`` excludes the query string."""
    h = _lower(headers)
    if h.get("host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
        return _text(403, "Forbidden")
    key = store.key()

    if method == "GET":
        if path == "/":
            given = _query_value(query, "key")
            if "key" in query:
                if not _same(given, key):
                    return _resp(403, FORBIDDEN_PAGE, CONTENT_TYPES[".html"])
                return _resp(302, b"", Location="/",
                             **{"Set-Cookie": f"{COOKIE}={cookie_value(key)}; HttpOnly; "
                                              "SameSite=Strict; Path=/; Max-Age=2592000"})
            if not _has_cookie(h, key):
                return _resp(403, FORBIDDEN_PAGE, CONTENT_TYPES[".html"])
            return _page(static_dir, key)
        if path.startswith("/api/") or path.startswith("/static/"):
            if not _has_cookie(h, key):
                return _forbidden_api()
            if path == "/api/paper":
                return _paper(store, now or dt.datetime.now(dt.timezone.utc))
            if path == "/api/research":
                return _json(200, research.payload(Path(state_dir), data_cache=data_cache))
            if path.startswith("/static/"):
                return _static(path[len("/static/"):], static_dir)
        return _text(404, "Not found")

    if method == "POST":
        if path == "/api/command":
            return _command(h, body, store, key, port)
        return _text(404, "Not found")

    return _text(405, "Method not allowed")
