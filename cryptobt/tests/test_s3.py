import numpy as np
import pandas as pd
import pytest

import cryptobt.strategies.nn_quantile as nn_mod
from cryptobt.strategies.base import REGISTRY, TEST_KWARGS
from cryptobt.strategies.nn_quantile import NNQuantile, make_features_labels
from synthetic import START, make_bars

SYMS = ("BTCUSDT", "ETHUSDT")
FAST = {"fast": True, "min_train_bars": 960}


def _xy(n: int, seed: int = 0):
    bars = make_bars(("BTCUSDT",), "15min", n, seed=seed)["BTCUSDT"]
    X, y = make_features_labels(bars)
    ok = X.notna().all(axis=1) & y.notna()
    return X[ok], y[ok]


def test_registered_with_defaults():
    s = REGISTRY["s3_nn_quantile"]()
    assert s.params["n_buckets"] == 5 and s.params["hidden"] == 32 and s.params["epochs"] == 20
    assert s.params["min_train_bars"] == 8640 and s.params["max_train_bars"] == 35_040
    assert s.freq == "15min" and s.symbols == SYMS and s.sized is True
    assert TEST_KWARGS["s3_nn_quantile"] == FAST


def test_fast_sets_small_model():
    s = NNQuantile(fast=True)
    assert s.params["epochs"] == 2 and s.params["hidden"] == 8


def test_label_alignment():
    opens = np.linspace(10, 20, 60) ** 1.1
    idx = pd.date_range(START, periods=60, freq="15min", tz="UTC")
    df = pd.DataFrame({"open": opens, "close": opens * 1.003}, index=idx)
    X, y = make_features_labels(df)
    for t in range(len(opens) - 2):
        assert y.iloc[t] == pytest.approx(opens[t + 2] / opens[t + 1] - 1.0), t
    assert y.iloc[-2:].isna().all()
    assert list(X.columns) == [f"ret_{i}" for i in range(1, 17)] + ["vol_16", "hour_sin", "hour_cos"]
    # features at t use only closes up to t
    c = df["close"].to_numpy()
    t = 30
    for i in (1, 2, 16):  # lag-i 1-bar log return, trailing only
        assert X[f"ret_{i}"].iloc[t] == pytest.approx(np.log(c[t - i + 1] / c[t - i]))
    assert X["ret_16"].iloc[:16].isna().all() and X["ret_16"].iloc[16:].notna().all()
    r = np.diff(np.log(c))  # r[j] = return of bar j+1; 16 returns ending at t -> r[t-16:t]
    assert X["vol_16"].iloc[t] == pytest.approx(r[t - 16:t].std(ddof=1))
    h = idx[t].hour + idx[t].minute / 60
    assert X["hour_sin"].iloc[t] == pytest.approx(np.sin(2 * np.pi * h / 24))
    assert X["hour_cos"].iloc[t] == pytest.approx(np.cos(2 * np.pi * h / 24))


def test_bucket_edges_from_training_only():
    X, y = _xy(1800)
    Xtr, ytr, Xte = X.iloc[:1500], y.iloc[:1500], X.iloc[1500:]
    s = NNQuantile(fast=True)
    s._fit_predict(Xtr, ytr, Xte)
    edges = s.last_edges.copy()
    expected = np.quantile(ytr.to_numpy(), np.linspace(0, 1, 6)[1:-1])
    assert np.allclose(edges, expected) and len(edges) == 4
    s2 = NNQuantile(fast=True)
    s2._fit_predict(Xtr, ytr, Xte * 3.0 + 1.0)  # different test data
    assert np.array_equal(s2.last_edges, edges)


def test_deterministic_with_seed():
    X, y = _xy(1800)
    args = (X.iloc[:1500], y.iloc[:1500], X.iloc[1500:])
    a = NNQuantile(fast=True, seed=3)._fit_predict(*args)
    b = NNQuantile(fast=True, seed=3)._fit_predict(*args)
    assert np.array_equal(a, b)


def test_trades_only_outer_buckets():
    probs = np.array([[.9, .1, 0, 0, 0], [0, .1, .8, .1, 0], [0, 0, 0, .1, .9], [0, 0, .3, .4, .3]])
    assert list(nn_mod.signal_from_proba(probs)) == [-1.0, 0.0, 1.0, 0.0]
    X, y = _xy(1800)
    args = (X.iloc[:1500], y.iloc[:1500], X.iloc[1500:])
    out = NNQuantile(fast=True)._fit_predict(*args)
    assert set(np.unique(out)) <= {-1.0, 0.0, 1.0}
    out3 = NNQuantile(fast=True, n_buckets=3)._fit_predict(*args)
    assert set(np.unique(out3)) <= {-1.0, 0.0, 1.0}


def test_train_window_capped(monkeypatch):
    seen = []
    real = nn_mod._fit_mlp

    def spy(Xs, yb, *a, **kw):
        seen.append((len(Xs), len(yb)))
        return real(Xs, yb, *a, **kw)

    monkeypatch.setattr(nn_mod, "_fit_mlp", spy)
    X, y = _xy(2500)
    s = NNQuantile(fast=True, max_train_bars=700)
    s._fit_predict(X.iloc[:2000], y.iloc[:2000], X.iloc[2000:])
    assert seen == [(700, 700)]
    # edges come from the capped (most recent) window only
    assert np.allclose(s.last_edges, np.quantile(y.iloc[1300:2000].to_numpy(), np.linspace(0, 1, 6)[1:-1]))


def test_uses_walk_forward(monkeypatch):
    calls = []
    real = nn_mod.walk_forward

    def spy(fit_predict, X, y, label_horizon_bars, min_train_bars, **kw):
        calls.append((label_horizon_bars, min_train_bars))
        return real(fit_predict, X, y, label_horizon_bars, min_train_bars, **kw)

    monkeypatch.setattr(nn_mod, "walk_forward", spy)
    bars = make_bars(SYMS, "15min", 3200, seed=2)  # ~33 days: two monthly segments
    sig = NNQuantile(fast=True, min_train_bars=960).signals(bars, {})
    assert calls == [(2, 960), (2, 960)]
    assert list(sig.columns) == list(SYMS) and sig.index.equals(bars["BTCUSDT"].index)
    v = sig.to_numpy(dtype=float)
    assert np.isnan(v).any() and (~np.isnan(v)).any()
    assert set(np.unique(v[~np.isnan(v)])) <= {-1.0, 0.0, 1.0}


def test_too_little_history_is_all_nan():
    bars = make_bars(SYMS, "15min", 500, seed=3)
    sig = NNQuantile(fast=True).signals(bars, {})
    assert sig.isna().all().all()
