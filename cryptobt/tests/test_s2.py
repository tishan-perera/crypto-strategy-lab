import numpy as np
import pandas as pd
import pytest

import cryptobt.strategies.knn as knn_mod
from cryptobt.strategies.base import REGISTRY
from cryptobt.strategies.knn import KNNDirection, make_features_labels
from synthetic import START, make_bars

SYMS = ("BTCUSDT", "ETHUSDT")


def _pattern_bars(n: int, seed: int) -> pd.DataFrame:
    """Next bar's return sign is a deterministic function of the last return (flip after a big move)."""
    rng = np.random.default_rng(seed)
    r = np.empty(n)
    r[0] = 0.01
    for t in range(1, n):
        mag = abs(rng.standard_normal()) * 0.01
        flip = abs(r[t - 1]) > 0.008
        r[t] = (-1 if flip else 1) * np.sign(r[t - 1]) * max(mag, 1e-4)
    close = 100 * np.exp(np.cumsum(r))
    open_ = np.concatenate([[100.0], close[:-1]])
    idx = pd.date_range(START, periods=n, freq="1h", tz="UTC")
    return pd.DataFrame({"open": open_, "high": close, "low": open_, "close": close,
                         "volume": 1.0, "stale": False}, index=idx)


def test_registered_with_defaults():
    s = REGISTRY["s2_knn"]()
    assert s.params == {"k": 50, "lags": (1, 2, 4, 8, 24), "min_train_bars": 4320}
    assert s.freq == "1h" and s.symbols == SYMS and s.sized is True


def test_label_alignment():
    opens = [10.0, 11.0, 12.0, 11.0, 11.0, 13.0, 12.0, 12.5]
    idx = pd.date_range(START, periods=len(opens), freq="1h", tz="UTC")
    df = pd.DataFrame({"open": opens, "close": np.array(opens) * 1.01}, index=idx)
    X, y = make_features_labels(df, (1, 2))
    o = np.array(opens)
    for t in range(len(o) - 2):
        assert y.iloc[t] == np.sign(o[t + 2] / o[t + 1] - 1), t
    assert y.iloc[-2:].isna().all()
    assert set(y.dropna().unique()) <= {-1.0, 0.0, 1.0}
    assert (y.iloc[1], y.iloc[2], y.iloc[3]) == (-1.0, 0.0, 1.0)
    assert list(X.columns) == ["ret_1", "ret_2", "vol_24"]
    # features at t use only closes up to t
    c = df["close"].to_numpy()
    assert X["ret_2"].iloc[5] == pytest.approx(np.log(c[5] / c[3]))


def test_knn_learns_trivial_pattern():
    df = _pattern_bars(3500, seed=1)
    strat = KNNDirection(k=15, lags=(1,), min_train_bars=500, symbols=("BTCUSDT",))
    sig = strat.signals({"BTCUSDT": df}, {})["BTCUSDT"]
    _, y = make_features_labels(df, strat.params["lags"])
    m = sig.notna() & y.notna() & (y != 0) & (sig != 0)
    assert m.sum() > 1000
    hit = (np.sign(sig[m]) == y[m]).mean()
    assert hit > 0.9, hit
    assert sig.dropna().abs().max() <= 1.0


def test_knn_uses_walk_forward(monkeypatch):
    calls = []
    real = knn_mod.walk_forward

    def spy(fit_predict, X, y, label_horizon_bars, min_train_bars, **kw):
        calls.append((label_horizon_bars, min_train_bars))
        return real(fit_predict, X, y, label_horizon_bars, min_train_bars, **kw)

    monkeypatch.setattr(knn_mod, "walk_forward", spy)
    bars = make_bars(SYMS, "1h", 1500, seed=2)
    KNNDirection(min_train_bars=300).signals(bars, {})
    assert calls == [(2, 300), (2, 300)]


def test_too_little_history_is_all_nan():
    bars = make_bars(SYMS, "1h", 200, seed=3)
    sig = KNNDirection().signals(bars, {})
    assert list(sig.columns) == list(SYMS) and sig.isna().all().all()


def test_missing_class_counts_as_zero():
    X = pd.DataFrame(np.random.default_rng(0).standard_normal((60, 3)))
    y = pd.Series(1.0, index=X.index)  # only "up" seen in training
    out = KNNDirection(k=50)._fit_predict(X.iloc[:50], y.iloc[:50], X.iloc[50:])
    assert np.allclose(out, 1.0)
