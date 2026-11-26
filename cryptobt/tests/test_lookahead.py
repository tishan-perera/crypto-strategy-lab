"""Every registered strategy must not use data from after the decision bar.

``assert_no_lookahead`` replaces every bar after T (prices, volume, stale flags) and every
funding print stamped at or after T's close with independent random data, then requires
signals at index <= T to be unchanged, for T at 50%, 65% and 80% of the sample. Each strategy task registers its strategy, so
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
    """Independent post-T bars chained from T's close; OHLC consistent; ~10% stale bars, and
    the first post-T bar's stale flag is always flipped (so a next-bar stale cheat is visible)."""
    df = df.copy()
    mask = df.index > t
    m = int(mask.sum())
    stale = rng.random(m) < 0.10
    if m:
        stale[0] = not bool(df.loc[mask, "stale"].iloc[0])  # always change the bar right after T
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


CUTOFFS = (0.50, 0.65, 0.80)  # fractions of the sample at which T is placed


def perturb_after(bars: dict, funding: dict, t: pd.Timestamp, freq: str, seed: int) -> tuple[dict, dict]:
    """Copies of ``bars``/``funding`` with every bar after T and every funding print at or
    after T's close replaced by independent data; checks the change is real (no vacuous pass)."""
    t_close = t + pd.Timedelta(freq)  # funding stamped before T's close is legitimately known
    rng = np.random.default_rng(seed + 99)
    bar_vol = 0.8 * np.sqrt(pd.Timedelta(freq) / pd.Timedelta(days=365))
    bars2 = {s: _scramble_future_bars(df, t, rng, bar_vol) for s, df in bars.items()}
    funding2 = {}
    for s, f in funding.items():
        future = f.index >= t_close
        f2 = f.copy()
        # independent magnitudes with the sign always flipped (a sign/rank cheat at T must be visible)
        draw = np.abs(1e-4 + 2e-4 * rng.standard_normal(int(future.sum())))
        f2[future] = -np.sign(f[future].to_numpy()) * draw
        funding2[s] = f2

    for s, df in bars.items():
        post = df.index > t
        for col in ("open", "high", "low", "close", "volume", "stale"):
            assert (df.loc[post, col].to_numpy() != bars2[s].loc[post, col].to_numpy()).any(), (s, col)
        pd.testing.assert_frame_equal(df.loc[:t], bars2[s].loc[:t])
    for s, f in funding.items():
        assert (f.to_numpy() != funding2[s].to_numpy()).any(), s
    return bars2, funding2


def assert_no_lookahead(strat, seed: int = 7) -> None:
    """Raise AssertionError if ``strat`` is malformed or its signals at <= T depend on later
    data, for T at each of ``CUTOFFS``."""
    n = DAYS[strat.freq] * BARS_PER_DAY[strat.freq]
    bars = make_bars(SYMBOLS, strat.freq, n, seed=seed)
    index = bars[SYMBOLS[0]].index
    funding = make_funding(SYMBOLS, index, seed=seed)

    sig = strat.signals(bars, funding)

    # output contract
    assert list(sig.columns) == list(strat.symbols)
    assert sig.index.equals(index)
    vals = sig.to_numpy(dtype=float)
    assert np.all(np.isnan(vals) | ((vals >= -1) & (vals <= 1)))

    # no look-ahead, at several cutoffs
    for k, frac in enumerate(CUTOFFS):
        t = index[int(n * frac)]
        bars2, funding2 = perturb_after(bars, funding, t, strat.freq, seed + k)
        sig2 = strat.signals(bars2, funding2)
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


# ---- pipeline level: sizing must not peek either (M6) ----

@pytest.mark.parametrize("name", ["s1_hp_trend", "s4_pairs_sol_btc"])
def test_pipeline_target_weights_no_lookahead(name, monkeypatch, tmp_path):
    """Perturb post-T bars and funding; ``_target_weights`` (signals + sizing) at rows <= T
    must not change. Covers a per-coin and a unit-sized (pairs) strategy."""
    from cryptobt import pipeline
    from cryptobt.strategies.base import sizing_mode

    strat = _build(name)
    assert sizing_mode(strat) == ("unit" if name.startswith("s4_pairs") else "per_coin")
    n = DAYS[strat.freq] * BARS_PER_DAY[strat.freq]
    bars = make_bars(SYMBOLS, strat.freq, n, seed=11)
    index = bars[SYMBOLS[0]].index
    funding = make_funding(SYMBOLS, index, seed=11)

    def weights_for(b, f):
        monkeypatch.setattr(pipeline, "load_bars", lambda syms, freq, cache: {s: b[s] for s in syms})
        monkeypatch.setattr(pipeline, "load_funding", lambda syms, cache: {s: f[s] for s in syms})
        return pipeline._target_weights(strat, None, tmp_path)[0]

    w = weights_for(bars, funding)
    assert (w.abs().sum(axis=1) > 0).any(), "vacuous: never holds a position"
    for k, frac in enumerate(CUTOFFS):
        t = index[int(n * frac)]
        bars2, funding2 = perturb_after(bars, funding, t, strat.freq, 11 + k)
        w2 = weights_for(bars2, funding2)
        pd.testing.assert_frame_equal(w.loc[:t], w2.loc[:t])


@pytest.mark.parametrize("name,fn", [("s1_hp_trend", "vol_target_weights"),
                                     ("s4_pairs_sol_btc", "unit_vol_target_weights")])
def test_pipeline_lookahead_test_catches_peeking_sizer(name, fn, monkeypatch, tmp_path):
    """Negative control: a sizer that reads future returns must fail the pipeline-level test."""
    from cryptobt import pipeline

    real = getattr(pipeline, fn)
    monkeypatch.setattr(pipeline, fn, lambda sig, ret, bpy: real(sig, ret.shift(-5), bpy))
    with pytest.raises(AssertionError, match="DataFrame"):
        test_pipeline_target_weights_no_lookahead(name, monkeypatch, tmp_path)
