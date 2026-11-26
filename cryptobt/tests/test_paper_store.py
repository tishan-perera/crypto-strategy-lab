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


def test_commands_fifo_and_moved(tmp_path):
    s = PaperStore(tmp_path)
    ids = [s.enqueue_command(c) for c in ("pause", "resume", "flatten", "stop")]
    files = sorted((tmp_path / "commands" / "inbox").iterdir())
    assert len(files) == 4 and all(not f.name.endswith(".tmp") for f in files)
    name = files[0].name
    stem, rest = name.split("-", 1)
    assert len(stem) == 20 and stem.isdigit() and rest.endswith(".json")
    got = s.take_commands()
    assert [c["id"] for c in got] == ids
    assert [c["cmd"] for c in got] == ["pause", "resume", "flatten", "stop"]
    assert all("ts" in c for c in got)
    assert list((tmp_path / "commands" / "inbox").iterdir()) == []
    assert len(list((tmp_path / "commands" / "done").iterdir())) == 4
    assert s.take_commands() == []


def test_bad_command_file_kept_with_bad_suffix(tmp_path):
    s = PaperStore(tmp_path)
    s.enqueue_command("pause")
    bad = tmp_path / "commands" / "inbox" / "99999999999999999999-x.json"
    bad.write_text("{not json")
    got = s.take_commands()
    assert [c["cmd"] for c in got] == ["pause"]
    assert (tmp_path / "commands" / "done" / (bad.name + ".bad")).read_text() == "{not json"
    assert not bad.exists()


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
