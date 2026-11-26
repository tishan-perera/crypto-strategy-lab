import numpy as np
import pandas as pd
import pytest
from statsmodels.tsa.filters.hp_filter import hpfilter

from cryptobt.strategies.base import REGISTRY
from cryptobt.strategies.funding import FundingContrarian, last_known_funding
from cryptobt.strategies.hp_trend import HPTrend, one_sided_trend
from synthetic import make_bars

SYMS = ("BTCUSDT", "ETHUSDT")


def test_registered_with_defaults():
    s1 = REGISTRY["s1_hp_trend"]()
    s5 = REGISTRY["s5_funding"]()
    assert s1.params == {"lamb": 100_000, "window": 365} and s1.freq == "1D"
    assert s5.params == {"z_window": 2160, "z_entry": 2.0} and s5.freq == "1h"


def test_hp_one_sided_differs_from_two_sided():
    close = make_bars(["BTCUSDT"], "1D", 300, seed=3)["BTCUSDT"]["close"]
    window, lamb = 100, 1600
    one = one_sided_trend(close, lamb, window)
    two = pd.Series(hpfilter(np.log(close.to_numpy()), lamb=lamb)[1], index=close.index)
    t = close.index[200]
    assert abs(one[t] - two[t]) > 1e-6
    assert one.iloc[: window - 1].isna().all() and one.iloc[window - 1:].notna().all()


def test_hp_signal_up_on_rising_series():
    idx = pd.date_range("2021-01-01", periods=200, freq="1D", tz="UTC")
    close = pd.Series(100 * np.exp(0.01 * np.arange(200)), index=idx)
    bars = {s: pd.DataFrame({"close": close}) for s in SYMS}
    sig = HPTrend(lamb=1600, window=60).signals(bars, {})
    assert list(sig.columns) == list(SYMS)
    assert sig.iloc[:60].isna().all().all()
    assert (sig.iloc[60:] == 1.0).all().all()
    down = {s: pd.DataFrame({"close": close[::-1].to_numpy()}, index=idx) for s in SYMS}
    assert (HPTrend(lamb=1600, window=60).signals(down, {}).iloc[60:] == -1.0).all().all()


def test_hp_nan_close_gives_nan_signal():
    idx = pd.date_range("2021-01-01", periods=150, freq="1D", tz="UTC")
    close = pd.Series(100 * np.exp(0.01 * np.arange(150)), index=idx)
    close.iloc[100] = np.nan
    bars = {s: pd.DataFrame({"close": close}) for s in SYMS}
    sig = HPTrend(lamb=1600, window=60).signals(bars, {})
    assert sig.iloc[100].isna().all()


def _hourly(n=400):
    idx = pd.date_range("2021-01-01", periods=n, freq="1h", tz="UTC")
    return {s: pd.DataFrame({"close": 100.0}, index=idx) for s in SYMS}, idx


def _funding(idx, rates):
    stamps = pd.date_range(idx[0], idx[-1] + pd.Timedelta(hours=8), freq="8h", tz="UTC")
    return pd.Series(rates(len(stamps)), index=stamps)


def test_last_known_funding_strictly_before_close():
    bars, idx = _hourly(24)
    f = pd.Series([1.0, 2.0, 3.0], index=pd.date_range(idx[0] + pd.Timedelta(hours=1), periods=3, freq="8h", tz="UTC"))
    lk = last_known_funding(f, idx, "1h")
    # bar 00:00 closes 01:00: the print stamped 01:00 is not strictly before the close
    assert np.isnan(lk.iloc[0])
    assert lk.iloc[1] == 1.0 and lk.iloc[8] == 1.0  # bar 08:00 closes 09:00: 09:00 print excluded
    assert lk.iloc[9] == 2.0 and lk.iloc[17] == 3.0


def test_funding_short_when_crowded_long():
    bars, idx = _hourly(400)
    rng = np.random.default_rng(0)
    base = 1e-4 + 1e-5 * rng.standard_normal(60)
    f = _funding(idx, lambda n: np.where(np.arange(n) >= 40, 1e-3, base[:n]))
    sig = FundingContrarian(z_window=120, z_entry=2.0, symbols=SYMS).signals(bars, {s: f for s in SYMS})
    assert sig.iloc[:119].isna().all().all()
    assert (sig["BTCUSDT"].iloc[-80:] == -1.0).any()
    assert sig["BTCUSDT"].min() == -1.0


def test_funding_long_when_crowded_short_and_exit_through_zero():
    bars, idx = _hourly(400)
    rng = np.random.default_rng(1)
    noise = 1e-4 + 1e-5 * rng.standard_normal(60)
    r = noise.copy()
    r[40:44] = -1e-3  # crowded short, then back to normal
    sig = FundingContrarian(z_window=120, z_entry=2.0, symbols=SYMS).signals(bars, {s: _funding(idx, lambda n: r[:n]) for s in SYMS})
    col = sig["BTCUSDT"]
    assert col.max() == 1.0
    assert col.iloc[-1] == 0.0  # z crossed back through 0 -> flat


def test_funding_flat_when_normal():
    bars, idx = _hourly(400)
    rng = np.random.default_rng(2)
    r = 1e-4 + 1e-5 * rng.standard_normal(60)
    sig = FundingContrarian(z_window=120, z_entry=6.0, symbols=SYMS).signals(bars, {s: _funding(idx, lambda n: r[:n]) for s in SYMS})
    assert sig.iloc[:119].isna().all().all()
    assert (sig.iloc[119:] == 0.0).all().all()
