import json
import os
import stat
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from cryptobt.paper.store import PaperStore

REPO = Path(__file__).resolve().parents[2]


def _row(ts, close=100.0, stale=False):
    idx = pd.DatetimeIndex([pd.Timestamp(ts, tz="UTC")])
    return pd.DataFrame({"open": [close], "high": [close], "low": [close], "close": [close],
                         "volume": [1.0], "stale": [stale]}, index=idx)


def test_state_roundtrip_atomic(tmp_path, monkeypatch):
    s = PaperStore(tmp_path)
    assert s.load_state() is None
    s.save_state({"cash": 1.0})
    assert s.load_state() == {"cash": 1.0}

    def boom(*a, **k):
        raise OSError("crash before replace")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        s.save_state({"cash": 2.0})
    monkeypatch.undo()
    assert s.load_state() == {"cash": 1.0}


def test_snapshot_roundtrip(tmp_path):
    s = PaperStore(tmp_path)
    assert s.read_snapshot() is None
    s.write_snapshot({"a": 1})
    assert s.read_snapshot() == {"a": 1}


def test_commands_fifo_and_not_moved_until_ack(tmp_path):
    s = PaperStore(tmp_path)
    ids = [s.enqueue_command(c) for c in ("pause", "resume", "flatten", "stop")]
    inbox = tmp_path / "commands" / "inbox"
    files = sorted(inbox.iterdir())
    assert len(files) == 4 and all(not f.name.endswith(".tmp") for f in files)
    stem, rest = files[0].name.split("-", 1)
    assert len(stem) == 20 and stem.isdigit() and rest.endswith(".json")
    got = s.pending_commands()
    assert [c["id"] for c in got] == ids
    assert [c["cmd"] for c in got] == ["pause", "resume", "flatten", "stop"]
    assert all("ts" in c for c in got)
    assert len(list(inbox.iterdir())) == 4  # a crash before ack loses nothing
    assert [c["id"] for c in s.pending_commands()] == ids
    s.ack_command(ids[0])
    assert [c["id"] for c in s.pending_commands()] == ids[1:]
    assert len(list((tmp_path / "commands" / "done").iterdir())) == 1


def test_ack_is_idempotent(tmp_path):
    s = PaperStore(tmp_path)
    cid = s.enqueue_command("pause")
    s.ack_command(cid)
    s.ack_command(cid)
    s.ack_command("nonexistent")
    assert s.pending_commands() == []
    assert len(list((tmp_path / "commands" / "done").iterdir())) == 1


def test_unknown_cmd_in_inbox_goes_bad(tmp_path):
    s = PaperStore(tmp_path)
    s.enqueue_command("pause")
    inbox = tmp_path / "commands" / "inbox"
    bad1 = inbox / "99999999999999999998-x.json"
    bad1.write_text("{not json")
    bad2 = inbox / "99999999999999999999-y.json"
    bad2.write_text('{"id": "y", "cmd": "live", "ts": "t"}')
    got = s.pending_commands()
    assert [c["cmd"] for c in got] == ["pause"]
    done = tmp_path / "commands" / "done"
    assert (done / (bad1.name + ".bad")).read_text() == "{not json"
    assert (done / (bad2.name + ".bad")).exists()
    assert not bad1.exists() and not bad2.exists()


def test_non_utf8_command_goes_bad_and_unblocks(tmp_path):
    s = PaperStore(tmp_path)
    inbox = tmp_path / "commands" / "inbox"
    bad = inbox / "00000000000000000001-bad.json"
    bad.write_bytes(b"\xff\xfe{")
    cid = s.enqueue_command("stop")
    got = s.pending_commands()
    assert [c["id"] for c in got] == [cid]
    assert not bad.exists()
    assert (tmp_path / "commands" / "done" / (bad.name + ".bad")).read_bytes() == b"\xff\xfe{"


def test_oserror_in_pending_propagates(tmp_path, monkeypatch):
    s = PaperStore(tmp_path)
    s.enqueue_command("pause")

    def boom(self, *a, **k):
        raise PermissionError("transient")

    monkeypatch.setattr(Path, "read_bytes", boom)
    with pytest.raises(PermissionError):
        s.pending_commands()
    monkeypatch.undo()
    assert len(s.pending_commands()) == 1  # file untouched


def test_unknown_command_rejected(tmp_path):
    s = PaperStore(tmp_path)
    with pytest.raises(ValueError):
        s.enqueue_command("live")
    assert not list((tmp_path / "commands" / "inbox").glob("*"))


def test_key_created_once_mode_0600(tmp_path):
    s = PaperStore(tmp_path)
    k = s.key()
    assert len(k) >= 40
    p = tmp_path / "dashboard.key"
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert PaperStore(tmp_path).key() == k
    p.chmod(0o644)
    assert PaperStore(tmp_path).key() == k
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_bars_append_dedup(tmp_path):
    s = PaperStore(tmp_path)
    empty = s.bars("BTC")
    assert empty.empty and list(empty.columns) == ["open", "high", "low", "close", "volume", "stale"]
    assert empty["stale"].dtype == bool
    s.append_bars("BTC", _row("2024-01-01 00:00", 100.0, stale=True))
    s.append_bars("BTC", _row("2024-01-01 00:15", 101.0))
    s.append_bars("BTC", _row("2024-01-01 00:00", 105.0, stale=False))  # retry replaces
    df = s.bars("BTC")
    assert len(df) == 2
    assert str(df.index.tz) == "UTC" and df.index.is_monotonic_increasing
    assert df["stale"].dtype == bool
    assert df["close"].iloc[0] == 105.0 and not df["stale"].iloc[0]


def test_events_roundtrip_and_validation(tmp_path):
    s = PaperStore(tmp_path)
    s.append_event("start")
    s.append_event("check", at=pd.Timestamp("2024-01-01", tz="UTC"), px=float("nan"), n=np.int64(3))
    s.append_event("fill", qty=np.float64(1.5))
    with pytest.raises(ValueError):
        s.append_event("bogus")
    ev = s.events()
    assert [e["kind"] for e in ev] == ["start", "check", "fill"]
    assert ev[0]["ts"].endswith("Z") and len(ev[0]["ts"]) == 20
    assert ev[1]["at"].startswith("2024-01-01") and ev[1]["px"] is None and ev[1]["n"] == 3
    assert [e["kind"] for e in s.events(limit=2)] == ["check", "fill"]
    assert s.events(limit=0) == []
    assert "NaN" not in (tmp_path / "logs" / "events.jsonl").read_text()


def test_events_empty(tmp_path):
    assert PaperStore(tmp_path).events() == []


def test_paper_dir_gitignored():
    try:
        r = subprocess.run(["git", "check-ignore", "-q", "cryptobt/paper/"], cwd=REPO, capture_output=True)
        if r.returncode in (0, 1):
            assert r.returncode == 0
            return
    except OSError:
        pass
    lines = [ln.strip() for ln in (REPO / ".gitignore").read_text().splitlines()]
    assert "cryptobt/paper/" in lines


def test_key_mode_0600_even_with_open_umask(tmp_path):
    old = os.umask(0)
    try:
        PaperStore(tmp_path).key()
    finally:
        os.umask(old)
    assert stat.S_IMODE((tmp_path / "dashboard.key").stat().st_mode) == 0o600
    assert not list(tmp_path.glob("dashboard.key.*"))


def test_event_after_torn_line(tmp_path):
    s = PaperStore(tmp_path)
    s.append_event("start")
    with (tmp_path / "logs" / "events.jsonl").open("a") as f:
        f.write('{"kind": "che')  # crash mid-write, no newline
    s.append_event("stop")
    assert [e["kind"] for e in s.events()] == ["start", "stop"]


def test_bars_header_only_and_float_roundtrip(tmp_path):
    s = PaperStore(tmp_path)
    (tmp_path / "bars" / "ETH.csv").write_text("ts,open,high,low,close,volume,stale\n")
    e = s.bars("ETH")
    assert e.empty and e["stale"].dtype == bool and str(e.index.tz) == "UTC"
    x = 0.1 + 0.2
    s.append_bars("ETH", _row("2024-01-01", x))
    assert s.bars("ETH")["close"].iloc[0] == x


def test_default_root():
    import inspect
    assert inspect.signature(PaperStore).parameters["root"].default == Path("cryptobt/paper")
