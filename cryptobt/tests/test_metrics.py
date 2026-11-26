import math

import numpy as np
import pandas as pd
import pytest
from scipy.stats import norm

from cryptobt.config import REGIMES
from cryptobt.engine.metrics import (
    deflated_sharpe,
    max_drawdown,
    daily_returns,
    regime_totals,
    sharpe,
    total_return,
    total_without_best_month,
)


def _daily(values, start="2021-01-01"):
    idx = pd.date_range(start, periods=len(values), freq="D", tz="UTC")
    return pd.Series(values, index=idx, dtype=float)


def test_sharpe_known_series():
    signs = np.array([1, -1] * 5)
    r = _daily(0.001 + 0.01 * signs)
    std = 0.01 * math.sqrt(10 / 9)  # sample std, ddof=1
    expected = 0.001 / std * math.sqrt(365)
    assert sharpe(r, 365) == pytest.approx(expected)


def test_sharpe_zero_std_is_zero():
    assert sharpe(_daily([0.001] * 10), 365) == 0.0


def test_max_drawdown_simple():
    eq = _daily([1.0, 1.2, 0.9, 1.3])
    assert max_drawdown(eq) == pytest.approx(0.25)


def test_total_return_compounded():
    assert total_return(_daily([0.1, 0.1])) == pytest.approx(0.21)


def test_total_without_best_month():
    # Jan: +10% (best), Feb: +5%, Mar: -2%; one bar per month.
    idx = pd.to_datetime(["2021-01-15", "2021-02-15", "2021-03-15"], utc=True)
    r = pd.Series([0.10, 0.05, -0.02], index=idx)
    assert total_without_best_month(r) == pytest.approx(1.05 * 0.98 - 1)


def test_regime_totals_keys_match_regimes():
    idx = pd.date_range("2021-01-01", "2024-12-31", freq="D", tz="UTC")
    r = pd.Series(0.001, index=idx)
    out = regime_totals(r, REGIMES)
    assert list(out) == [p.name for p in REGIMES]
    bull_days = (pd.Timestamp("2021-12-01", tz="UTC") - pd.Timestamp("2021-01-01", tz="UTC")).days
    assert out["Bull"] == pytest.approx(1.001**bull_days - 1)


def test_regime_totals_empty_regime_is_none():
    idx = pd.date_range("2021-01-01", "2021-01-10", freq="D", tz="UTC")
    out = regime_totals(pd.Series(0.01, index=idx), REGIMES)
    assert out["Bear"] is None  # no data in the slice (M8)
    assert out["Bull"] > 0


def test_regime_totals_real_zero_returns_stay_zero():
    idx = pd.date_range("2021-12-01", "2021-12-10", freq="D", tz="UTC")
    out = regime_totals(pd.Series(0.0, index=idx), REGIMES)
    assert out["Bear"] == 0.0 and out["Bull"] is None


def test_daily_returns_compounds_to_utc_days():
    idx = pd.date_range("2024-01-01", periods=48, freq="1h", tz="UTC")
    d = daily_returns(pd.Series(0.01, index=idx))
    assert len(d) == 2 and d.iloc[0] == pytest.approx(1.01**24 - 1)


def test_deflated_sharpe_single_trial_equals_psr():
    sr, n, skew, kurt = 0.1, 500, -0.3, 5.0
    psr = norm.cdf(sr * math.sqrt(n - 1) / math.sqrt(1 - skew * sr + (kurt - 1) / 4 * sr**2))
    assert deflated_sharpe(sr, 1, n, skew, kurt, 0.05) == pytest.approx(psr)


def test_deflated_sharpe_decreases_with_trials():
    vals = [deflated_sharpe(0.1, n, 500, 0.0, 3.0, 0.05) for n in (1, 5, 50, 500)]
    assert all(a > b for a, b in zip(vals, vals[1:]))
    assert all(0.0 <= v <= 1.0 for v in vals)


def test_deflated_sharpe_nonpositive_variance_returns_zero():
    assert deflated_sharpe(10.0, 1, 100, 5.0, 1.0, 0.0) == 0.0
