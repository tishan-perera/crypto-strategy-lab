"""Every registered strategy must not use data from after the decision bar.

``assert_no_lookahead`` replaces every bar after T (prices, volume, stale flags) and every
funding print stamped at or after T's close with independent random data, then requires
signals at index <= T to be unchanged. Each strategy task registers its strategy, so
``test_no_lookahead`` picks it up automatically (built with ``TEST_KWARGS``, e.g. fast=True).
"""
import numpy as np
import pandas as pd
import pytest

import cryptobt.strategies  # noqa: F401  (fills the registry)
from cryptobt.config import SYMBOLS
from cryptobt.strategies.base import REGISTRY, TEST_KWARGS
from synthetic import make_bars, make_funding

DAYS = {"1D": 800, "1h": 800, "15min": 120}  # 15min shortened for runtime
BARS_PER_DAY = {"1D": 1, "1h": 24, "15min": 96}
EXPECTED_STRATEGIES = {"buyhold_btc", "ma_btc", "s1_hp_trend", "s5_funding",
                       "s4_pairs_eth_btc", "s4_pairs_sol_btc", "s4_pairs_xrp_btc", "s2_knn", "s3_nn_quantile"}  # later tasks extend this set


def _scramble_future_bars(df: pd.DataFrame, t: pd.Timestamp, rng: np.random.Generator, bar_vol: float) -> pd.DataFrame:
    """Independent post-T bars chained from T's close; OHLC consistent; ~10% stale bars."""
    df = df.copy()
    mask = df.index > t
    m = int(mask.sum())
    stale = rng.random(m) < 0.10
    r = np.where(stale, 0.0, bar_vol * rng.standard_normal(m))
    close = df.loc[t, "close"] * np.exp(np.cumsum(r))
    open_ = np.concatenate([[df.loc[t, "close"]], close[:-1]])
    wig = np.where(stale, 0.0, np.abs(rng.standard_normal(m)) * bar_vol)
    df.loc[mask, "open"] = open_
    df.loc[mask, "close"] = close
    df.loc[mask, "high"] = np.maximum(open_, close) * (1 + wig)
    df.loc[mask, "low"] = np.minimum(open_, close) * (1 - wig)
    df.loc[mask, "volume"] = np.where(stale, 0.0, rng.uniform(1, 5000, m))
    df.loc[mask, "stale"] = stale
    return df


def assert_no_lookahead(strat, seed: int = 7) -> None:
    """Raise AssertionError if ``strat`` is malformed or its signals at <= T depend on later data."""
    n = DAYS[strat.freq] * BARS_PER_DAY[strat.freq]
    bars = make_bars(SYMBOLS, strat.freq, n, seed=seed)
    index = bars[SYMBOLS[0]].index
    funding = make_funding(SYMBOLS, index, seed=seed)

    t = index[int(n * 0.75)]
    t_close = t + pd.Timedelta(strat.freq)  # funding stamped before T's close is legitimately known
    rng = np.random.default_rng(seed + 99)
    bar_vol = 0.8 * np.sqrt(pd.Timedelta(strat.freq) / pd.Timedelta(days=365))
    bars2 = {s: _scramble_future_bars(df, t, rng, bar_vol) for s, df in bars.items()}
    funding2 = {}
    for s, f in funding.items():
        future = f.index >= t_close
        f2 = f.copy()
        # independent magnitudes with the sign always flipped (a sign/rank cheat at T must be visible)
        draw = np.abs(1e-4 + 2e-4 * rng.standard_normal(int(future.sum())))
        f2[future] = -np.sign(f[future].to_numpy()) * draw
        funding2[s] = f2

    # the perturbation must really change every future input (no vacuous pass)
    post = index > t
    for s in SYMBOLS:
        for col in ("open", "high", "low", "close", "volume", "stale"):
            assert (bars[s].loc[post, col].to_numpy() != bars2[s].loc[post, col].to_numpy()).any(), (s, col)
        assert (funding[s].to_numpy() != funding2[s].to_numpy()).any(), s
        pd.testing.assert_frame_equal(bars[s].loc[:t], bars2[s].loc[:t])

    sig = strat.signals(bars, funding)
    sig2 = strat.signals(bars2, funding2)

    # output contract
    assert list(sig.columns) == list(strat.symbols)
    assert sig.index.equals(index)
    vals = sig.to_numpy(dtype=float)
    assert np.all(np.isnan(vals) | ((vals >= -1) & (vals <= 1)))

    # no look-ahead
    pd.testing.assert_frame_equal(sig.loc[:t], sig2.loc[:t])


def _build(name):
    return REGISTRY[name](**TEST_KWARGS.get(name, {}))


def test_registry_contains_expected():
    assert EXPECTED_STRATEGIES <= set(REGISTRY)


@pytest.mark.parametrize("name", sorted(REGISTRY))
def test_no_lookahead(name):
    assert_no_lookahead(_build(name))


# ---- negative controls: the helper must catch deliberate cheaters (not registered) ----

class _Cheat:
    symbols = SYMBOLS
    freq = "1D"
    sized = True
    params: dict = {}

    def _col(self, s, bars, funding):
        raise NotImplementedError

    def signals(self, bars, funding):
        return pd.DataFrame({s: self._col(s, bars, funding) for s in self.symbols})


class _NextClose(_Cheat):
    def _col(self, s, bars, funding):
        c = bars[s]["close"]
        return (c.shift(-1) > c).astype(float)


class _NextCandle(_Cheat):  # intra-bar ratio of the next bar
    def _col(self, s, bars, funding):
        b = bars[s]
        return ((b["close"] / b["open"]).shift(-1) > 1).astype(float)


class _NextVolume(_Cheat):
    def _col(self, s, bars, funding):
        v = bars[s]["volume"]
        return (v.shift(-1) > v).astype(float)


class _NextStale(_Cheat):
    def _col(self, s, bars, funding):
        return bars[s]["stale"].shift(-1, fill_value=False).astype(float)


class _FutureFundingSign(_Cheat):
    def _col(self, s, bars, funding):
        idx = bars[s].index
        nxt = funding[s].reindex(idx + pd.Timedelta(self.freq))
        return pd.Series(np.sign(nxt.to_numpy()), index=idx).fillna(0.0)


@pytest.mark.parametrize("cheat", [_NextClose, _NextCandle, _NextVolume, _NextStale, _FutureFundingSign],
                         ids=lambda c: c.__name__)
def test_helper_catches_cheaters(cheat):
    c = cheat()
    c.name = cheat.__name__
    with pytest.raises(AssertionError, match="DataFrame"):
        assert_no_lookahead(c)
    assert c.name not in REGISTRY
