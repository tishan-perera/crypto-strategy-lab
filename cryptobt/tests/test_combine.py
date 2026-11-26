import numpy as np
import pandas as pd
import pytest

from cryptobt.combine.kakushadze_yu import combine_returns, kakushadze_yu_weights


def _frame(means, sigmas, T=200, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2022-01-01", periods=T, freq="D")
    # Sample mean pinned to m so the sign of E is deterministic.
    data = {}
    for i, (m, s) in enumerate(zip(means, sigmas)):
        z = rng.normal(0.0, s, T)
        data[f"a{i}"] = z - z[-60:].mean() + m
    return pd.DataFrame(data, index=idx)


def test_weights_abs_sum_to_one():
    w = kakushadze_yu_weights(_frame([0.001] * 5, [0.01, 0.02, 0.015, 0.03, 0.01]))
    assert w.abs().sum() == pytest.approx(1.0)
    assert list(w.index) == [f"a{i}" for i in range(5)]


def test_single_alpha_weight_one():
    w = kakushadze_yu_weights(_frame([0.001], [0.01]))
    assert w.iloc[0] == 1.0


def test_two_alpha_fallback_inverse_vol():
    X = _frame([0.002, 0.002], [0.01, 0.03])
    w = kakushadze_yu_weights(X)
    sig = X.std(ddof=1)
    assert w.abs().sum() == pytest.approx(1.0)
    assert w["a1"] / w["a0"] == pytest.approx(sig["a0"] / sig["a1"])


def test_negative_expected_alpha_gets_zero_weight():
    X = _frame([0.002, 0.002, 0.002, -0.003], [0.01, 0.02, 0.015, 0.01])
    w = kakushadze_yu_weights(X)
    assert w["a3"] == 0.0
    assert w.abs().sum() == pytest.approx(1.0)


def test_three_plus_alphas_runs_ky():
    w = kakushadze_yu_weights(_frame([0.002] * 4, [0.01, 0.02, 0.015, 0.03]))
    assert np.isfinite(w.values).all()
    assert w.abs().sum() == pytest.approx(1.0)
    assert (w >= 0).all()


def test_combine_returns():
    X = _frame([0.001, 0.001], [0.01, 0.01], T=10)
    X.iloc[3, 0] = np.nan
    w = pd.Series({"a0": 0.25, "a1": 0.75})
    out = combine_returns(X, w)
    assert len(out) == 9
    assert out.iloc[0] == pytest.approx(0.25 * X.iloc[0, 0] + 0.75 * X.iloc[0, 1])
    w0 = pd.Series({"a0": 0.0, "a1": 1.0})
    assert len(combine_returns(X, w0)) == 10
