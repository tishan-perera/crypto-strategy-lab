"""The ``replay`` pipeline step, its CLI command and the branded replay report."""
from __future__ import annotations

import json
import math
import re
import shutil
from pathlib import Path

import pandas as pd
import pytest

from cryptobt import config, pipeline
from cryptobt.config import Period
from test_pipeline import develop_and_select, root, run, shared_cache  # noqa: F401  (fixtures)

GRID = (500, 1e5)
BOT_DIR = Path(pipeline.__file__).resolve().parent / "bot"

# Short stand-ins for DEV and VALIDATION: record_targets costs about 20 s per replayed year,
# so the full three-year DEV would make each replay call take minutes. The code path is the same.
SHORT_DEV = Period("development", pd.Timestamp("2023-11-01", tz="UTC"), pd.Timestamp("2023-12-31", tz="UTC"))
SHORT_VAL = Period("validation", pd.Timestamp("2024-11-01", tz="UTC"), pd.Timestamp("2024-12-31", tz="UTC"))


def _set_verdict(root: Path, name: str, label: str) -> None:
    path = root / "state" / "holdout_verdicts.json"
    verdicts = json.loads(path.read_text()) if path.exists() else {}
    verdicts[name] = {"label": label, "passed": label == "pass"}
    path.write_text(json.dumps(verdicts))


@pytest.fixture(scope="module")
def opened_template(tmp_path_factory, shared_cache):  # noqa: F811
    """A root taken through develop -> select -> validate -> combine -> freeze -> holdout once,
    with the s1 holdout verdict forced to "pass"."""
    r = tmp_path_factory.mktemp("replay") / "work"
    r.mkdir()
    (r / "data_cache").symlink_to(shared_cache, target_is_directory=True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(config, "PLACEHOLDER_FEES", False)
        develop_and_select(r)
        for step in ("validate", "combine", "freeze", "holdout"):
            assert run(r, step) == 0, step
    _set_verdict(r, "s1_hp_trend", "pass")
    return r


@pytest.fixture
def opened(opened_template, tmp_path, monkeypatch):
    r = tmp_path / "work"
    shutil.copytree(opened_template, r, symlinks=True)
    monkeypatch.setattr(config, "CAPITAL_GRID", GRID)
    monkeypatch.setattr(pipeline, "DEV", SHORT_DEV)
    monkeypatch.setattr(pipeline, "VALIDATION", SHORT_VAL)
    return r


def test_replay_refused_before_freeze(root, capsys):
    develop_and_select(root)
    capsys.readouterr()
    assert run(root, "replay") == 1
    assert "freeze first" in capsys.readouterr().err
    assert not (root / "state" / "replay.json").exists()


def test_replay_refused_for_non_survivor(opened, capsys):
    _set_verdict(opened, "s1_hp_trend", "fail")
    assert run(opened, "replay") == 1
    assert "did not pass the holdout" in capsys.readouterr().err
    assert not (opened / "state" / "replay.json").exists()


def test_replay_refused_without_holdout_verdicts(opened, capsys):
    (opened / "state" / "holdout_verdicts.json").unlink()
    assert run(opened, "replay") == 1
    assert "did not pass the holdout" in capsys.readouterr().err


def test_replay_refused_for_strategy_not_frozen(opened, capsys):
    assert run(opened, "replay", "--strategy", "s2_knn") == 1
    assert "not in the frozen manifest" in capsys.readouterr().err


def test_replay_refused_when_freeze_tampered(opened, capsys):
    f = opened / "state" / "freeze.json"
    f.write_text(f.read_text().replace('"window": 30', '"window": 31'))
    assert run(opened, "replay") == 1
    assert "sha256" in capsys.readouterr().err
    assert not (opened / "state" / "replay.json").exists()


def test_replay_writes_state_and_report(opened, capsys):
    assert run(opened, "replay") == 0
    out = capsys.readouterr().out
    assert "minimum capital" in out.lower() and "$500" in out and "reference" in out.lower()
    assert "report.html" in out

    raw = (opened / "state" / "replay.json").read_text()
    assert "NaN" not in raw and "Infinity" not in raw
    data = json.loads(raw)
    for key in ("strategy", "params", "periods", "runs", "min_capital", "reference_tracks",
                "drawdown_500_ok", "commit"):
        assert key in data, key
    assert data["strategy"] == "s1_hp_trend"
    assert data["params"] == {"window": 30}
    assert data["commit"] == "abc123"
    names = [p["name"] for p in data["periods"]]
    assert names == ["development", "validation", "holdout"]  # the holdout is open
    grid_runs = {(r["capital"], r["period"]) for r in data["runs"] if not r["reference"]}
    assert grid_runs == {(float(c), n) for c in GRID for n in names}
    ref = [r for r in data["runs"] if r["reference"]]
    assert sorted(r["period"] for r in ref) == sorted(names)
    assert all(r["capital"] == config.REFERENCE_CAPITAL for r in ref)
    assert data["min_capital"] is None or data["min_capital"] in [float(c) for c in GRID]
    assert data["reference_tracks"] == all(r["tracking"]["tracks"] for r in ref)
    at500 = [r for r in data["runs"] if r["capital"] == 500 and not r["reference"]]
    assert data["drawdown_500_ok"] == all(r["max_drawdown"] <= config.MAX_DRAWDOWN_LIMIT for r in at500)
    for r in data["runs"]:
        for k in ("total_return", "daily_sharpe", "max_drawdown", "fees_paid", "funding_paid",
                  "untradable_days", "mean_intended_gross", "mean_actual_gross", "loss_limit_days",
                  "rejected_orders"):
            assert k in r, k
        assert set(r["tracking"]) == {"corr", "ann_return_replay", "ann_return_harness", "ann_diff", "tracks"}
        assert r["max_drawdown"] >= 0 and r["fees_paid"] >= 0
    big = [r for r in data["runs"] if r["capital"] >= 1e5]
    assert any(r["fees_paid"] > 0 for r in big), "the bot should trade at large capital"
    assert all(math.isfinite(r["total_return"]) for r in data["runs"])

    html = (opened / "reports" / "replay" / "report.html").read_text()
    assert "$500" in html and "Minimum capital" in html
    assert "daily-return correlation with the harness" in html and "0.95" in html
    assert "3 percentage points" in html
    assert "@font-face" in html and 'font-family:"Inter"' in html
    assert "~/.claude" not in html and ".claude" not in html
    assert "bar-open prices" in html
    assert "tick sizes" in html.lower() and "funding" in html.lower()


def test_amber_only_on_failed_drawdown(opened, monkeypatch):
    for limit, expect_ok in ((10.0, True), (-1.0, False)):
        monkeypatch.setattr(config, "MAX_DRAWDOWN_LIMIT", limit)
        data = pipeline.replay(opened, git_info=lambda: ("abc123", False))
        assert data["drawdown_500_ok"] is expect_ok
        html = (opened / "reports" / "replay" / "report.html").read_text()
        assert ('class="banner"' in html) is (not expect_ok)
        assert ("--amber" in html) is (not expect_ok)


def test_reference_gap_uses_neutral_style():
    from cryptobt.report.replay_html import ReplayReport, build_replay_html

    data = ReplayReport(
        strategy="s1_hp_trend", params={"window": 30}, commit="abc123", periods=["development"],
        capitals=[500.0], reference_capital=1e6, rows=[], equity={}, min_capital=None,
        reference_tracks=False, drawdown_500_ok=True, max_drawdown_limit=0.2, notes=[])
    html = build_replay_html(data)
    assert "replay and harness disagree at large capital: explain before paper trading" in html
    assert 'class="info"' in html and "--amber" not in html


def test_bot_package_has_no_network():
    files = sorted(BOT_DIR.rglob("*.py"))
    assert files
    for f in files:
        text = f.read_text()
        for word in ("requests", "urllib", "http", "socket", "api.coinbase"):
            assert word not in text, f"{f.name} mentions {word}"


def _synthetic_report(**kw):
    from cryptobt.report.replay_html import ReplayReport, ReplayRow

    idx = pd.date_range("2024-01-01", periods=60, freq="D", tz="UTC")
    curve = lambda k: pd.Series([1.0 + k * i / 100 for i in range(60)], index=idx)  # noqa: E731
    row = ReplayRow(period="development", capital=500.0, reference=False, total_return=0.1,
                    daily_sharpe=1.0, max_drawdown=0.05, fees_paid=1.0, funding_paid=0.0,
                    untradable_days=695, mean_intended_gross=1.0, mean_actual_gross=0.2,
                    loss_limit_days=0, rejected_orders=0, corr=0.5, ann_diff=0.01, tracks=False)
    base = dict(
        strategy="s1_hp_trend", params={"window": 30}, commit="abc123", periods=["development"],
        capitals=[500.0], reference_capital=1e6, rows=[row],
        equity={"development": {"$500": curve(1), "$5,000 (minimum capital)": curve(2),
                                "harness (1x costs)": curve(3)}},
        min_capital=5000.0, reference_tracks=True, drawdown_500_ok=True, max_drawdown_limit=0.2,
        notes=[], period_days={"development": 1095})
    base.update(kw)
    return ReplayReport(**base)


def test_harness_line_is_dashed_navy_tint_not_teal():
    from cryptobt.report.html import BASELINE_COLOR
    from cryptobt.report.replay_html import build_replay_html

    html = build_replay_html(_synthetic_report())
    paths = {m.group(0) for m in re.finditer(r"<polyline[^>]*>", html)}
    harness = [p for p in paths if f'stroke="{BASELINE_COLOR}"' in p]
    assert len(harness) == 1 and 'stroke-dasharray="6 4"' in harness[0]
    assert "#0B7A6E" not in "".join(harness)
    solid = [p for p in paths if 'stroke-dasharray' not in p and "stroke=" in p and "fill=\"none\"" in p]
    assert len(solid) == 2  # the two bot lines stay solid


def test_untradable_share_on_500_card():
    from cryptobt.report.replay_html import build_replay_html

    html = build_replay_html(_synthetic_report())
    assert "not tradable on 695 of 1,095 days in development" in html


def test_replay_notes_mention_drawdown_frequency():
    notes = " ".join(pipeline._replay_notes(False))
    assert "15-minute equity" in notes and "not directly comparable" in notes
