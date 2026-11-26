import numpy as np
import pandas as pd

from cryptobt.bot.compare import Tracking, min_capital, tracking


def _series(n=200, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2024-01-01", periods=n, freq="D", tz="UTC")
    return pd.Series(rng.normal(0.001, 0.02, n), index=idx)


def test_identical_series_track():
    s = _series()
    t = tracking(s, s)
    assert t.corr == 1.0 or abs(t.corr - 1.0) < 1e-12
    assert t.ann_diff == 0
    assert t.tracks is True


def test_low_correlation_fails():
    t = tracking(_series(seed=1), _series(seed=2))
    assert t.tracks is False
    assert t.corr < 0.95


def test_return_gap_fails():
    s = _series()
    t = tracking(s + 0.0002, s)
    assert t.ann_diff > 0.03
    assert t.tracks is False


def test_undefined_correlation_does_not_track():
    s = _series(n=1)
    assert tracking(s, s).tracks is False
    const = pd.Series(0.0, index=_series().index)
    t = tracking(const, const)
    assert t.tracks is False
    assert np.isnan(t.corr)


def test_only_common_days_used():
    s = _series()
    t = tracking(s, s.iloc[10:])
    assert t.tracks is True


def _t(ok):
    return Tracking(0.99, 0.1, 0.1, 0.0, ok)


def test_min_capital_picks_smallest_all_periods():
    res = {
        2000.0: {"dev": _t(True), "val": _t(True)},
        500.0: {"dev": _t(False), "val": _t(True)},
        1000.0: {"dev": _t(True), "val": _t(True)},
    }
    assert min_capital(res) == 1000.0
    bad = {c: {"dev": _t(False), "val": _t(False)} for c in (500.0, 1000.0)}
    assert min_capital(bad) is None
    assert min_capital({}) is None
