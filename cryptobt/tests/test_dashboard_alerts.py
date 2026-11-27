"""Local Needs-you notifications from the dashboard process (no osascript is run)."""
import datetime as dt

from cryptobt.dashboard import alerts
from cryptobt.paper.store import PaperStore

NOW = dt.datetime(2026, 11, 28, 12, 0, tzinfo=dt.timezone.utc)


def snap(store, needs, last_check=NOW):
    store.write_snapshot({"status": "running", "last_check": last_check.isoformat(),
                          "needs_you": needs})


def make(tmp_path):
    store = PaperStore(tmp_path / "paper")
    sent = []
    return store, sent, alerts.Alerter(store, notify=lambda t, x: sent.append((t, x)))


def test_posts_each_kind_once(tmp_path):
    store, sent, a = make(tmp_path)
    snap(store, [{"kind": "stale", "text": "Data stale for 61 minutes"}])
    assert a.tick(NOW) == ["stale"]
    assert sent == [("Crypto Strategy Lab", "Data stale for 61 minutes")]
    snap(store, [{"kind": "stale", "text": "Data stale for 75 minutes"}])
    assert a.tick(NOW) == [] and len(sent) == 1  # same kind, still open: not repeated


def test_restart_does_not_repeat(tmp_path):
    store, sent, a = make(tmp_path)
    snap(store, [{"kind": "downtime", "text": "Missed 4 checks"}])
    a.tick(NOW)
    a2 = alerts.Alerter(store, notify=lambda t, x: sent.append((t, x)))
    assert a2.tick(NOW) == [] and len(sent) == 1


def test_cleared_kind_posts_again_when_it_returns(tmp_path):
    store, sent, a = make(tmp_path)
    snap(store, [{"kind": "loss_limit", "text": "Loss limit hit"}])
    a.tick(NOW)
    snap(store, [])
    assert a.tick(NOW) == []
    snap(store, [{"kind": "loss_limit", "text": "Loss limit hit"}])
    assert a.tick(NOW) == ["loss_limit"] and len(sent) == 2


def test_bot_not_responding_is_posted(tmp_path):
    store, sent, a = make(tmp_path)
    snap(store, [], last_check=NOW - dt.timedelta(hours=2))
    assert a.tick(NOW) == ["not_responding"]
    assert "hasn't checked in" in sent[0][1]


def test_no_snapshot_is_not_responding(tmp_path):
    store, sent, a = make(tmp_path)
    assert a.tick(NOW) == ["not_responding"]


def test_applescript_quoting():
    s = alerts._applescript_string('say "hi" \\ now\nplease')
    assert s == '"say \\"hi\\" \\\\ now please"'


def test_serve_starts_alerts_only_when_asked(tmp_path, monkeypatch):
    from cryptobt.dashboard import server
    started = []

    class FakeServer:
        def __init__(self, addr, handler):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def serve_forever(self):
            pass

    monkeypatch.setattr(server, "ThreadingHTTPServer", FakeServer)
    monkeypatch.setattr(alerts, "start_thread", lambda store, **kw: started.append(store))
    store = PaperStore(tmp_path / "paper")
    server.serve(port=9, store=store, state_dir=tmp_path)
    assert started == []
    server.serve(port=9, store=store, state_dir=tmp_path, alerts=True)
    assert started == [store]


def test_cli_dashboard_turns_alerts_on(tmp_path, monkeypatch):
    from cryptobt import __main__ as cli
    from cryptobt.dashboard import server
    seen = {}
    monkeypatch.setattr(server, "serve", lambda **kw: seen.update(kw))
    cli.main(["paper", "dashboard", "--root", str(tmp_path)])
    assert seen["alerts"] is True
