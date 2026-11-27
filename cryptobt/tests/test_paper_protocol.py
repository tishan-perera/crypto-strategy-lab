"""The fixed paper-test protocol: loading, tamper check and evaluation."""
import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from cryptobt.paper import protocol
from tests.test_paper_runner import FakeClock, bars, hm, make_runner, run_until  # noqa: F401

REPO_PROTOCOL = Path(__file__).resolve().parents[1] / "paper_protocol.json"
START = "2026-11-27T16:00:00+00:00"


def write(tmp_path, **over) -> Path:
    d = {"strategy": "s1_hp_trend", "paper_start": START, "length_days": 56,
         "checks": {"replay_corr_min": 0.90, "max_drawdown_max": 0.20, "uptime_min_pct": 95.0,
                    "no_open_replay_alert": True},
         "decided_on": "2026-11-27"}
    d.update(over)
    p = tmp_path / "paper_protocol.json"
    p.write_text(json.dumps(d, indent=2) + "\n")
    protocol.write_digest(p)
    return p


def snap(**over):
    s = {"stats": {"max_drawdown": 0.05, "uptime_pct": 99.0},
         "comparison": {"corr": 0.97, "alert": False}}
    s.update(over)
    return s


def test_repo_protocol_is_valid_and_sealed():
    proto, problem = protocol.load(REPO_PROTOCOL)
    assert problem is None
    assert proto["length_days"] == 56 and proto["paper_start"] == START
    assert proto["checks"]["max_drawdown_max"] == 0.20


def test_edited_protocol_is_flagged(tmp_path):
    p = write(tmp_path)
    p.write_text(p.read_text().replace("56", "84"))
    proto, problem = protocol.load(p)
    assert proto is None and "changed" in problem


def test_missing_protocol_is_flagged(tmp_path):
    proto, problem = protocol.load(tmp_path / "nope.json")
    assert proto is None and "missing" in problem


def test_evaluate_mid_period_is_pending_with_values(tmp_path):
    proto, _ = protocol.load(write(tmp_path))
    now = pd.Timestamp(START) + pd.Timedelta(days=10)
    r = protocol.evaluate(proto, pd.Timestamp(START), now, snap())
    assert r["day_n"] == 11 and r["length_days"] == 56 and r["complete"] is False
    assert r["end"] == "2027-01-22T16:00:00+00:00"
    by = {c["id"]: c for c in r["checks"]}
    assert by["replay_corr"]["status"] == "pending" and by["replay_corr"]["value"] == 0.97
    assert by["max_drawdown"]["status"] == "pending"
    assert by["uptime"]["status"] == "pending"
    assert by["no_open_replay_alert"]["status"] == "pending"


def test_drawdown_breach_fails_at_once(tmp_path):
    proto, _ = protocol.load(write(tmp_path))
    now = pd.Timestamp(START) + pd.Timedelta(days=3)
    r = protocol.evaluate(proto, pd.Timestamp(START), now,
                          snap(stats={"max_drawdown": 0.21, "uptime_pct": 99.0}))
    by = {c["id"]: c for c in r["checks"]}
    assert by["max_drawdown"]["status"] == "fail"  # can't recover once breached


def test_evaluate_at_end_passes_or_fails(tmp_path):
    proto, _ = protocol.load(write(tmp_path))
    end = pd.Timestamp(START) + pd.Timedelta(days=56)
    r = protocol.evaluate(proto, pd.Timestamp(START), end, snap())
    assert r["complete"] is True and all(c["status"] == "pass" for c in r["checks"])
    r = protocol.evaluate(proto, pd.Timestamp(START), end,
                          snap(stats={"max_drawdown": 0.05, "uptime_pct": 90.0},
                               comparison={"corr": None, "alert": True}))
    by = {c["id"]: c for c in r["checks"]}
    assert by["uptime"]["status"] == "fail"
    assert by["replay_corr"]["status"] == "fail"  # no comparison by the end counts as a fail
    assert by["no_open_replay_alert"]["status"] == "fail"


def test_start_mismatch_is_a_problem(tmp_path):
    proto, _ = protocol.load(write(tmp_path))
    r = protocol.evaluate(proto, pd.Timestamp(START) + pd.Timedelta(days=1),
                          pd.Timestamp(START) + pd.Timedelta(days=2), snap())
    assert r["problem"] and "start" in r["problem"]


# --- in the runner's snapshot ---------------------------------------------------------------

def test_snapshot_carries_protocol_and_needs_you(tmp_path, bars):
    from tests.test_paper_runner import T0, P0
    p = write(tmp_path, paper_start=P0.isoformat(), length_days=1)
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock, start=False)
    runner.protocol_path = p
    runner.start()
    run_until(runner, clock, P0 + pd.Timedelta(hours=1))
    s = store.read_snapshot()
    assert s["protocol"]["length_days"] == 1 and s["protocol"]["day_n"] == 1
    assert not [n for n in s["needs_you"] if n["kind"].startswith("paper_test")]
    run_until(runner, clock, P0 + pd.Timedelta(days=1, hours=1))
    s = store.read_snapshot()
    assert s["protocol"]["complete"] is True
    assert [n["kind"] for n in s["needs_you"]].count("paper_test_complete") == 1


def test_snapshot_flags_tampered_protocol(tmp_path, bars):
    from tests.test_paper_runner import T0, P0
    p = write(tmp_path, paper_start=P0.isoformat())
    p.write_text(p.read_text().replace("0.9", "0.5"))
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock, start=False)
    runner.protocol_path = p
    runner.start()
    run_until(runner, clock, P0)
    s = store.read_snapshot()
    assert s["protocol"] is None
    assert "paper_test_protocol" in [n["kind"] for n in s["needs_you"]]


def test_no_protocol_configured_adds_nothing(tmp_path, bars):
    from tests.test_paper_runner import T0, P0
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, P0)
    s = store.read_snapshot()
    assert s["protocol"] is None and s["needs_you"] == []
