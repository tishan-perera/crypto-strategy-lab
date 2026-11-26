import numpy as np
import pandas as pd
import pytest

import cryptobt.strategies  # noqa: F401  (fills the registry)
from cryptobt.strategies.base import REGISTRY
from cryptobt.strategies.pairs import PairsMeanReversion, _pairs_signals
from synthetic import START

N = 400
SPIKE = slice(250, 255)


def _bars(spread: np.ndarray, seed: int = 0) -> dict[str, pd.DataFrame]:
    """b is a random walk; a = b + spread in logs, so the true hedge ratio is ~1."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range(START, periods=len(spread), freq="1h", tz="UTC")
    lb = np.log(100.0) + np.cumsum(0.01 * rng.standard_normal(len(spread)))
    la = lb + spread
    out = {}
    for s, lx in (("ETHUSDT", la), ("BTCUSDT", lb)):
        c = np.exp(lx)
        out[s] = pd.DataFrame({"open": c, "high": c, "low": c, "close": c,
                               "volume": 1.0, "stale": False}, index=idx)
    return out


def _strat(**kw):
    return PairsMeanReversion("ETHUSDT", "BTCUSDT", beta_window=50, z_window=50, **kw)


def _signals(spread):
    return _strat().signals(_bars(spread), {})


def _spread(sign: float = 1.0) -> np.ndarray:
    e = 0.01 * np.random.default_rng(5).standard_normal(N)
    e[SPIKE] += sign * 0.3
    return e


def test_registered_with_defaults():
    for name, a in (("s4_pairs_eth_btc", "ETHUSDT"), ("s4_pairs_sol_btc", "SOLUSDT"),
                    ("s4_pairs_xrp_btc", "XRPUSDT")):
        s = REGISTRY[name]()
        assert s.symbols == (a, "BTCUSDT") and s.freq == "1h"
        assert s.params == {"beta_window": 720, "z_window": 720, "z_entry": 2.0, "z_exit": 0.5}


def test_enters_on_wide_spread():
    sig = _signals(_spread(+1.0))
    first = sig.iloc[SPIKE.start]
    assert first["ETHUSDT"] < 0 and first["BTCUSDT"] > 0  # spread too wide: short a, long b
    # mirror image for a spread that is too narrow
    mirror = _signals(_spread(-1.0)).iloc[SPIKE.start]
    assert mirror["ETHUSDT"] > 0 and mirror["BTCUSDT"] < 0


def test_exits_on_reversion():
    sig = _signals(_spread(+1.0))
    assert (sig.iloc[SPIKE.start].abs() > 0).all()
    assert (sig.iloc[-1] == 0).all()


def test_legs_have_opposite_sign():
    for sign in (1.0, -1.0):
        v = _signals(_spread(sign)).dropna()
        held = v[(v != 0).all(axis=1)]
        assert len(held) > 0
        assert (np.sign(held["ETHUSDT"]) == -np.sign(held["BTCUSDT"])).all()  # beta ~ 1 > 0
        assert held.abs().to_numpy().max() <= 1.0 + 1e-12


def test_output_contract():
    sig = _signals(_spread(+1.0))
    assert list(sig.columns) == ["ETHUSDT", "BTCUSDT"]
    assert sig.iloc[:49].isna().all().all()  # warm-up: beta (50) then z (50 more)


def test_nan_close_resets_to_flat():
    bars = _bars(_spread(+1.0))
    bars["BTCUSDT"].iloc[SPIKE.start + 1, bars["BTCUSDT"].columns.get_loc("close")] = np.nan
    sig = _strat().signals(bars, {})
    assert sig.iloc[SPIKE.start + 1].isna().all()


def test_hedge_ratio_causal_formula():
    spread = _spread(+1.0)
    bars = _bars(spread)
    la, lb = np.log(bars["ETHUSDT"]["close"]), np.log(bars["BTCUSDT"]["close"])
    t = 120
    w = slice(t - 49, t + 1)
    beta = np.cov(la.iloc[w], lb.iloc[w])[0, 1] / np.var(lb.iloc[w], ddof=1)
    assert PairsMeanReversion.hedge_ratio(la, lb, 50).iloc[t] == pytest.approx(beta)


def test_state_machine_direct():
    nan = np.nan
    #      warm  no-entry  entry-short  hold  hold  hold(|z|=.5)  exit  flat  entry-long  hold  nan   re-enter
    z = np.array([nan, 2.0, 2.01, 1.0, 0.5, -0.5, 0.49, 0.0, -2.5, -1.0, nan, 3.0])
    beta = np.full(len(z), 1.0)
    ok = np.ones(len(z), dtype=bool)
    out = _pairs_signals(z, beta, ok, 2.0, 0.5)
    a, b = out[:, 0], out[:, 1]
    assert np.isnan(a[0]) and np.isnan(b[0])
    assert a[1] == 0 and b[1] == 0                    # z exactly at z_entry: no entry
    assert (a[2], b[2]) == (-1.0, 1.0)                # entry short the spread
    assert (a[3], b[3]) == (-1.0, 1.0)                # hold
    assert (a[4], b[4]) == (-1.0, 1.0)                # |z| == z_exit: still holding
    assert (a[5], b[5]) == (-1.0, 1.0)                # even with the sign flipped, |z| >= z_exit
    assert (a[6], b[6]) == (0.0, 0.0)                 # exit
    assert (a[7], b[7]) == (0.0, 0.0)
    assert (a[8], b[8]) == (1.0, -1.0)                # entry long
    assert (a[9], b[9]) == (1.0, -1.0)
    assert np.isnan(a[10]) and np.isnan(b[10])        # NaN z resets
    assert (a[11], b[11]) == (-1.0, 1.0)              # fresh entry after reset


def test_state_machine_scales_by_beta_and_nan_leg():
    z = np.array([3.0, 3.0, 3.0, 3.0])
    beta = np.array([2.0, 0.5, -1.0, 1.0])
    ok = np.array([True, True, True, False])
    out = _pairs_signals(z, beta, ok, 2.0, 0.5)
    np.testing.assert_allclose(out[0], [-0.5, 1.0])   # /max(1,2)
    np.testing.assert_allclose(out[1], [-1.0, 0.5])
    np.testing.assert_allclose(out[2], [-1.0, -1.0])  # non-positive beta kept: same-sign legs
    assert np.isnan(out[3]).all()                     # NaN close -> NaN both legs


# ---------------------------------------------------------------- strategy families (I3)

def test_family_pools_pairs_and_keeps_others_alone():
    from cryptobt.strategies.base import family

    for tag in ("eth", "sol", "xrp"):
        assert family(f"s4_pairs_{tag}_btc") == "s4_pairs"
    for name in ("s1_hp_trend", "s2_knn", "s3_nn_quantile", "s5_funding", "buyhold_btc", "ma_btc"):
        assert family(name) == name
    # every registered name maps to a family, and only the pairs share one
    fams = {family(n) for n in REGISTRY}
    assert "s4_pairs" in fams and not any(f.startswith("s4_pairs_") for f in fams)
