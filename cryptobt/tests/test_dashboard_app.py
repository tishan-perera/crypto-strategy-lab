"""Security and routing of the local dashboard's request handler (no sockets)."""
import datetime as dt
import hashlib
import hmac
import json
import shutil
from pathlib import Path

import pytest

from cryptobt.dashboard import app, server
from cryptobt.paper.store import PaperStore

PORT = 8765
HOST = f"127.0.0.1:{PORT}"
ORIGIN = f"http://127.0.0.1:{PORT}"
FIXTURES = Path(__file__).parent / "fixtures" / "dashboard"
NOW = dt.datetime(2026, 11, 26, 12, 0, tzinfo=dt.timezone.utc)
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
       "font-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
       "base-uri 'none'; form-action 'none'")


@pytest.fixture
def env(tmp_path):
    store = PaperStore(tmp_path / "paper")
    state = tmp_path / "state"
    shutil.copytree(FIXTURES, state)
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text(
        "<!doctype html><html><head><title>t</title></head><body>hi</body></html>")
    (static / "app.css").write_text("body{}")
    (static / "app.js").write_text("1;")
    return {"store": store, "state_dir": state, "static_dir": static, "port": PORT}


def call(env, method, path, *, query=None, headers=None, body=b"", now=NOW):
    h = {"Host": HOST}
    h.update(headers or {})
    return app.handle(method, path, query or {}, h, body, now=now, **env)


def cookie_value(env):
    return hmac.new(env["store"].key().encode(), b"cookie", hashlib.sha256).hexdigest()


def cookie(env):
    return {"Cookie": f"sl_key={cookie_value(env)}"}


def post_headers(env, **over):
    h = {**cookie(env), "X-Dashboard-Key": env["store"].key(), "Origin": ORIGIN,
         "Content-Type": "application/json"}
    h.update(over)
    return {k: v for k, v in h.items() if v is not None}


def post(env, payload, **over):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return call(env, "POST", "/api/command", headers=post_headers(env, **over), body=body)


def inbox(env):
    return env["store"].pending_commands()


# -- page and cookie --------------------------------------------------------

def test_page_requires_key(env):
    status, headers, body = call(env, "GET", "/")
    assert status == 403
    assert b"python -m cryptobt paper open" in body
    assert b"paper url" in body and b"127.0.0.1" in body
    assert b"paper dashboard" not in body  # fails while launchd already runs the dashboard
    assert env["store"].key().encode() not in body
    status, _, body = call(env, "GET", "/", query={"key": "wrong"})
    assert status == 403
    assert env["store"].key().encode() not in body
    status, _, _ = call(env, "GET", "/", headers={"Cookie": "sl_key=wrong"})
    assert status == 403
    # the raw key is not a valid cookie: only the derived value is
    status, _, _ = call(env, "GET", "/", headers={"Cookie": f"sl_key={env['store'].key()}"})
    assert status == 403


def test_key_sets_strict_httponly_cookie(env):
    k = env["store"].key()
    status, headers, _ = call(env, "GET", "/", query={"key": k})
    assert status == 302
    assert headers["Location"] == "/"
    assert headers["Set-Cookie"] == (
        f"sl_key={cookie_value(env)}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000")
    assert k not in headers["Set-Cookie"]
    # parse_qs-style list values work too
    status, headers, _ = call(env, "GET", "/", query={"key": [k]})
    assert status == 302


def test_index_served_with_injected_key_meta(env):
    k = env["store"].key()
    status, headers, body = call(env, "GET", "/", headers=cookie(env))
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    text = body.decode()
    assert f'<head><meta name="dashboard-key" content="{k}">' in text
    assert text.count("dashboard-key") == 1
    (env["static_dir"] / "index.html").unlink()
    status, _, body = call(env, "GET", "/", headers=cookie(env))
    assert status == 500
    assert k.encode() not in body


# -- GET API ----------------------------------------------------------------

def test_api_requires_cookie(env):
    for path in ("/api/paper", "/api/research", "/static/app.css",
                 "/static/fonts/Inter-Regular.ttf"):
        assert call(env, "GET", path)[0] == 403, path
        assert call(env, "GET", path, headers={"Cookie": "sl_key=nope"})[0] == 403, path
        assert call(env, "GET", path, headers=cookie(env))[0] == 200, path
    # the key in a query string is not a substitute for the cookie on the API
    assert call(env, "GET", "/api/paper", query={"key": env["store"].key()})[0] == 403


def test_api_paper_returns_snapshot(env):
    snap = {"status": "running", "last_check": "2026-11-26T11:50:00+00:00", "equity": 5000.0,
            "needs_you": []}
    env["store"].write_snapshot(snap)
    status, headers, body = call(env, "GET", "/api/paper", headers=cookie(env))
    assert status == 200
    assert headers["Content-Type"].startswith("application/json")
    d = json.loads(body)
    assert d["equity"] == 5000.0 and d["bot_alive"] is True and d["needs_you"] == []


def test_bot_not_responding_flag(env):
    env["store"].write_snapshot({"status": "running", "last_check": "2026-11-26T11:29:00+00:00",
                                 "needs_you": [{"kind": "stale", "text": "x"}]})
    d = json.loads(call(env, "GET", "/api/paper", headers=cookie(env))[2])
    assert d["bot_alive"] is False
    assert d["needs_you"][0]["kind"] == "not_responding"
    assert "30 minutes" in d["needs_you"][0]["text"]
    assert d["needs_you"][1]["kind"] == "stale"
    # stopped: the bot says so itself, no extra item
    env["store"].write_snapshot({"status": "stopped", "last_check": "2026-11-26T09:00:00+00:00",
                                 "needs_you": []})
    d = json.loads(call(env, "GET", "/api/paper", headers=cookie(env))[2])
    assert d["bot_alive"] is True and d["needs_you"] == []
    # exactly 30 minutes is still alive
    env["store"].write_snapshot({"status": "paused", "last_check": "2026-11-26T11:30:00+00:00",
                                 "needs_you": []})
    assert json.loads(call(env, "GET", "/api/paper", headers=cookie(env))[2])["bot_alive"]


def test_bot_not_responding_without_snapshot(env):
    d = json.loads(call(env, "GET", "/api/paper", headers=cookie(env))[2])
    assert d["bot_alive"] is False
    assert [n["kind"] for n in d["needs_you"]] == ["not_responding"]


def test_api_research_served(env):
    status, _, body = call(env, "GET", "/api/research", headers=cookie(env))
    assert status == 200
    d = json.loads(body)
    assert d["verdict"] is not None and d["readiness"]["min_capital"] == 200.0


def test_unknown_route_404(env):
    assert call(env, "GET", "/api/live", headers=cookie(env))[0] == 404
    assert call(env, "POST", "/api/live", headers=post_headers(env), body=b"{}")[0] == 404
    assert call(env, "DELETE", "/api/command", headers=post_headers(env))[0] in (404, 405)


# -- host, headers, static --------------------------------------------------

def test_wrong_host_refused(env):
    k = env["store"].key()
    for host in ("evil.example:8765", "127.0.0.1:9999", "localhost", "", None):
        h = {"Host": host} if host is not None else {}
        status, headers, _ = app.handle("GET", "/", {"key": k}, {**h, **cookie(env)}, b"",
                                        now=NOW, **env)
        assert status == 403, host
        assert "Set-Cookie" not in headers
    assert call(env, "GET", "/", headers={"Host": f"localhost:{PORT}", **cookie(env)})[0] == 200


def test_security_headers_present(env):
    responses = [call(env, "GET", "/"), call(env, "GET", "/", query={"key": env["store"].key()}),
                 call(env, "GET", "/", headers=cookie(env)),
                 call(env, "GET", "/api/paper", headers=cookie(env)),
                 call(env, "GET", "/nope", headers=cookie(env)),
                 call(env, "GET", "/", headers={"Host": "evil:1"}),
                 post(env, {"cmd": "pause"})]
    for status, headers, _ in responses:
        assert headers["X-Content-Type-Options"] == "nosniff", status
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["Referrer-Policy"] == "no-referrer"
        assert headers["Cache-Control"] == "no-store"
        assert headers["Content-Security-Policy"] == CSP


def test_static_files_and_fonts(env):
    status, headers, body = call(env, "GET", "/static/app.css", headers=cookie(env))
    assert status == 200 and body == b"body{}" and headers["Content-Type"].startswith("text/css")
    status, headers, _ = call(env, "GET", "/static/app.js", headers=cookie(env))
    assert "javascript" in headers["Content-Type"]
    status, headers, body = call(env, "GET", "/static/fonts/JetBrainsMono-Regular.ttf",
                                 headers=cookie(env))
    assert status == 200 and headers["Content-Type"] == "font/ttf" and len(body) > 1000


def test_static_path_traversal_refused(env):
    secret = env["static_dir"].parent / "secret.css"
    secret.write_text("no")
    (env["static_dir"] / "notes.txt").write_text("no")
    for path in ("/static/../secret.css", "/static/..", "/static/.", "/static/%2e%2e/secret.css",
                 "/static/sub/app.css", "/static//etc/passwd", "/static/fonts/../app.css",
                 "/static/fonts/Inter-LICENSE.txt", "/static/fonts/other.ttf",
                 "/static/notes.txt", "/static/", "/static/fonts/..%2fapp.css"):
        status, _, body = call(env, "GET", path, headers=cookie(env))
        assert status in (403, 404), path
        assert body != b"no", path


# -- POST /api/command -------------------------------------------------------

def test_pause_enqueued(env):
    status, headers, body = post(env, {"cmd": "pause"})
    assert status == 202
    cid = json.loads(body)["id"]
    assert [(c["id"], c["cmd"]) for c in inbox(env)] == [(cid, "pause")]
    assert post(env, {"cmd": "resume", "confirm": None})[0] == 202
    assert post(env, {"cmd": "pause"}, Origin=f"http://localhost:{PORT}",
                Host=f"localhost:{PORT}")[0] == 202
    assert [c["cmd"] for c in inbox(env)] == ["pause", "resume", "pause"]


def test_cross_origin_post_refused(env):
    for origin in ("http://evil.example", f"http://127.0.0.1:{PORT + 1}",
                   f"https://127.0.0.1:{PORT}", "null", f"http://127.0.0.1:{PORT}/"):
        assert post(env, {"cmd": "pause"}, Origin=origin)[0] == 403, origin
    assert inbox(env) == []


def test_missing_origin_post_refused(env):
    assert post(env, {"cmd": "pause"}, Origin=None)[0] == 403
    assert inbox(env) == []


def test_post_without_header_refused(env):
    assert post(env, {"cmd": "pause"}, **{"X-Dashboard-Key": None})[0] == 403
    assert post(env, {"cmd": "pause"}, **{"X-Dashboard-Key": "wrong"})[0] == 403
    assert post(env, {"cmd": "pause"}, Cookie=None)[0] == 403
    assert post(env, {"cmd": "pause"}, Cookie="sl_key=wrong")[0] == 403
    # the cookie value can't stand in for the header, nor the raw key for the cookie
    assert post(env, {"cmd": "pause"}, **{"X-Dashboard-Key": cookie_value(env)})[0] == 403
    assert post(env, {"cmd": "pause"}, Cookie=f"sl_key={env['store'].key()}")[0] == 403
    assert post(env, {"cmd": "pause"}, **{"X-Dashboard-Key": "é"})[0] == 403
    assert inbox(env) == []


def test_post_needs_json_content_type(env):
    for ct in (None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
        assert post(env, {"cmd": "pause"}, **{"Content-Type": ct})[0] in (400, 415), ct
    assert inbox(env) == []
    assert post(env, {"cmd": "pause"}, **{"Content-Type": "application/json; charset=utf-8"}
                )[0] == 202


def test_oversize_body_refused(env):
    big = json.dumps({"cmd": "pause", "confirm": "x" * 2000}).encode()
    assert post(env, big)[0] in (400, 413)
    assert inbox(env) == []


def test_bad_body_refused(env):
    for body in (b"", b"not json", b"[]", b'"pause"', b"\xff\xfe",
                 json.dumps({"cmd": "pause", "extra": 1}).encode(),
                 json.dumps({"cmd": ["pause"]}).encode()):
        assert post(env, body)[0] == 400, body
    assert inbox(env) == []


def test_flatten_needs_typed_confirm(env):
    for confirm in (None, "", "flatten", "FLATTEN ", "STOP", True):
        payload = {"cmd": "flatten"} if confirm is None else {"cmd": "flatten", "confirm": confirm}
        assert post(env, payload)[0] == 400, confirm
    assert inbox(env) == []
    assert post(env, {"cmd": "flatten", "confirm": "FLATTEN"})[0] == 202
    assert [c["cmd"] for c in inbox(env)] == ["flatten"]


def test_stop_needs_typed_confirm(env):
    for confirm in (None, "stop", "FLATTEN", "STOP!"):
        payload = {"cmd": "stop"} if confirm is None else {"cmd": "stop", "confirm": confirm}
        assert post(env, payload)[0] == 400, confirm
    assert inbox(env) == []
    assert post(env, {"cmd": "stop", "confirm": "STOP"})[0] == 202
    assert [c["cmd"] for c in inbox(env)] == ["stop"]


def test_no_live_switch_route(env):
    for cmd in ("live", "go_live", "set_mode", "trade", "buy", "PAUSE", "", None, 1):
        assert post(env, {"cmd": cmd, "confirm": "FLATTEN"})[0] == 400, cmd
    assert inbox(env) == []
    for path in ("/api/live", "/api/mode", "/api/order"):
        assert call(env, "POST", path, headers=post_headers(env),
                    body=b'{"cmd":"live"}')[0] == 404
    assert inbox(env) == []


def test_get_command_not_allowed(env):
    assert call(env, "GET", "/api/command", query={"cmd": "pause"}, headers=cookie(env))[0] in (
        404, 405)
    assert inbox(env) == []


# -- server wiring ----------------------------------------------------------

def test_server_binds_loopback_only(env, monkeypatch):
    import http.server

    seen = {}

    class FakeServer:
        def __init__(self, addr, handler):
            seen["addr"], seen["handler"] = addr, handler

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def serve_forever(self):
            seen["served"] = True

    monkeypatch.setattr(server, "ThreadingHTTPServer", FakeServer)
    server.serve(port=9123, store=env["store"], state_dir=env["state_dir"],
                 static_dir=env["static_dir"])
    assert seen["addr"] == ("127.0.0.1", 9123) and seen["served"]
    assert issubclass(seen["handler"], http.server.BaseHTTPRequestHandler)
    assert seen["handler"].timeout == 10
    assert server.BIND_HOST == "127.0.0.1"


def test_static_name_needs_full_match(env):
    # "$" would accept a trailing newline; the name must match in full
    assert call(env, "GET", "/static/app.css\n", headers=cookie(env))[0] == 404
    assert app.STATIC_NAME.fullmatch("app.css\n") is None


class _FakeSock:
    """Just enough of a socket for StreamRequestHandler: no network, no bind."""

    def __init__(self, raw: bytes):
        import io

        self._in = io.BytesIO(raw)
        self.out = bytearray()

    def makefile(self, mode, *a, **k):
        return self._in

    def sendall(self, b):
        self.out += b

    def settimeout(self, t):
        self.timeout = t


def test_server_handler_delegates_to_handle(env):
    cls = server.make_handler(store=env["store"], state_dir=env["state_dir"],
                              static_dir=env["static_dir"], port=PORT)
    k = env["store"].key()
    body = json.dumps({"cmd": "pause"}).encode()
    raw = (f"POST /api/command HTTP/1.1\r\nHost: {HOST}\r\nCookie: sl_key={cookie_value(env)}\r\n"
           f"X-Dashboard-Key: {k}\r\nOrigin: {ORIGIN}\r\nContent-Type: application/json\r\n"
           f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode() + body
    sock = _FakeSock(raw)
    cls(sock, ("127.0.0.1", 50000), None)
    assert sock.timeout == 10
    out = bytes(sock.out)
    assert out.startswith(b"HTTP/1.0 202") or out.startswith(b"HTTP/1.1 202")
    assert b"X-Frame-Options: DENY" in out
    assert [c["cmd"] for c in inbox(env)] == ["pause"]
    # an oversize body is cut at MAX_BODY + 1 and refused, never enqueued
    big = b"{" + b" " * 5000 + b"}"
    raw = (f"POST /api/command HTTP/1.1\r\nHost: {HOST}\r\nCookie: sl_key={cookie_value(env)}\r\n"
           f"X-Dashboard-Key: {k}\r\nOrigin: {ORIGIN}\r\nContent-Type: application/json\r\n"
           f"Content-Length: {len(big)}\r\n\r\n").encode() + big
    sock = _FakeSock(raw)
    cls(sock, ("127.0.0.1", 50000), None)
    assert b" 413 " in bytes(sock.out)
    # other methods still get the security headers
    sock = _FakeSock(f"DELETE / HTTP/1.1\r\nHost: {HOST}\r\nConnection: close\r\n\r\n".encode())
    cls(sock, ("127.0.0.1", 50000), None)
    assert b" 405 " in bytes(sock.out) and b"Content-Security-Policy" in bytes(sock.out)
    assert len(inbox(env)) == 1


# -- running code version --------------------------------------------------------------------

def _snap_with_commit(env, commit):
    import datetime as dt
    now = dt.datetime.now(dt.timezone.utc)
    env["store"].write_snapshot({"status": "running", "last_check": now.isoformat(),
                                 "needs_you": [], "code_commit": commit})


def test_code_changed_since_bot_start_needs_restart(env, monkeypatch):
    monkeypatch.setattr(app, "HEAD", lambda: "b" * 40)
    monkeypatch.setattr(app, "DASHBOARD_COMMIT", "b" * 40)
    _snap_with_commit(env, "a" * 40)
    status, _, body = call(env, "GET", "/api/paper", headers=cookie(env))
    d = json.loads(body)
    items = [n for n in d["needs_you"] if n["kind"] == "code_changed"]
    assert len(items) == 1 and "com.cryptobt.paper-bot" in items[0]["text"]
    assert "paper-dashboard" not in items[0]["text"]
    assert d["running_code"] == {"bot": "a" * 40, "dashboard": "b" * 40, "checkout": "b" * 40}


def test_dashboard_restart_also_flagged(env, monkeypatch):
    monkeypatch.setattr(app, "HEAD", lambda: "c" * 40)
    monkeypatch.setattr(app, "DASHBOARD_COMMIT", "b" * 40)
    _snap_with_commit(env, "c" * 40)
    d = json.loads(call(env, "GET", "/api/paper", headers=cookie(env))[2])
    items = [n for n in d["needs_you"] if n["kind"] == "code_changed"]
    assert len(items) == 1 and "com.cryptobt.paper-dashboard" in items[0]["text"]
    assert "com.cryptobt.paper-bot " not in items[0]["text"] + " "


def test_same_code_no_restart_item(env, monkeypatch):
    monkeypatch.setattr(app, "HEAD", lambda: "a" * 40)
    monkeypatch.setattr(app, "DASHBOARD_COMMIT", "a" * 40)
    _snap_with_commit(env, "a" * 40)
    d = json.loads(call(env, "GET", "/api/paper", headers=cookie(env))[2])
    assert d["needs_you"] == []


def test_unknown_versions_never_alert(env, monkeypatch):
    monkeypatch.setattr(app, "HEAD", lambda: None)
    _snap_with_commit(env, None)
    d = json.loads(call(env, "GET", "/api/paper", headers=cookie(env))[2])
    assert d["needs_you"] == []
