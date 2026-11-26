import math

import numpy as np
import pandas as pd
import pytest

from cryptobt.engine.backtest import BacktestResult, CostModel, run_backtest
from cryptobt.engine.sizing import vol_target_weights

ZERO_COST = CostModel(taker_bps=0.0, slippage_bps=0.0)


def _index(n, start="2024-01-01", freq="15min"):
    return pd.date_range(start, periods=n, freq=freq, tz="UTC")


def _bars(opens, index, stale=None):
    """Bars whose close equals the next bar's open (last close = last open)."""
    opens = np.asarray(opens, dtype=float)
    closes = np.append(opens[1:], opens[-1])
    df = pd.DataFrame({
        "open": opens, "high": np.fmax(opens, closes), "low": np.fmin(opens, closes),
        "close": closes, "volume": 1.0,
        "stale": np.zeros(len(opens), dtype=bool) if stale is None else np.asarray(stale, dtype=bool),
    }, index=index)
    return df


def _weights(values, index, col="BTCUSDT"):
    return pd.DataFrame({col: np.asarray(values, dtype=float)}, index=index)


# ---------------------------------------------------------------- engine timing


def test_next_bar_open_fill():
    n = 8
    idx = _index(n)
    opens = 100.0 * 1.01 ** np.arange(n)  # +1% per bar
    tw = _weights([0, 0, 0, 1, 1, 1, 1, 1], idx)  # flips to 1 at close of bar 3
    res = run_backtest(tw, {"BTCUSDT": _bars(opens, idx)}, {}, ZERO_COST, "15min")
    assert isinstance(res, BacktestResult)
    # Bar 3's PnL is unaffected by the flip decided at its close.
    assert res.returns.iloc[3] == 0.0
    assert res.weights["BTCUSDT"].iloc[3] == 0.0
    # Bar 4 holds the position and earns open[4] -> open[5].
    assert res.weights["BTCUSDT"].iloc[4] == 1.0
    assert res.returns.iloc[4] == pytest.approx(opens[5] / opens[4] - 1)


def test_first_bar_holds_zero():
    idx = _index(5)
    opens = [100, 110, 120, 130, 140]
    tw = _weights([1, 1, 1, 1, 1], idx)
    res = run_backtest(tw, {"BTCUSDT": _bars(opens, idx)}, {}, CostModel(5, 5), "15min")
    assert res.weights["BTCUSDT"].iloc[0] == 0.0
    assert res.returns.iloc[0] == 0.0
    assert res.costs.iloc[0] == 0.0
    assert res.weights["BTCUSDT"].iloc[1] == 1.0


def test_last_bar_return_zero():
    idx = _index(4)
    opens = [100, 100, 100, 200]  # the last bar has no next open
    tw = _weights([1, 1, 1, 1], idx)
    res = run_backtest(tw, {"BTCUSDT": _bars(opens, idx)}, {}, ZERO_COST, "15min")
    assert res.returns.iloc[2] == pytest.approx(1.0)  # open 100 -> 200
    assert res.returns.iloc[3] == 0.0


def test_held_weights_are_lagged_targets_and_equity_compounds():
    idx = _index(6)
    opens = [100, 101, 99, 102, 103, 101]
    tw = _weights([0.5, -1.0, 0.25, 0.0, 1.0, 1.0], idx)
    res = run_backtest(tw, {"BTCUSDT": _bars(opens, idx)}, {}, CostModel(4, 1), "15min",
                       daily_loss_limit=1.0)  # keep the loss limit out of this test
    expected_held = tw["BTCUSDT"].shift(1).fillna(0.0)
    pd.testing.assert_series_equal(res.weights["BTCUSDT"], expected_held, check_names=False)
    o = np.array(opens, dtype=float)
    r_open = np.append(o[1:] / o[:-1] - 1, 0.0)
    turnover = np.abs(np.diff(np.append(0.0, expected_held.to_numpy())))
    expected = expected_held.to_numpy() * r_open - turnover * 5e-4
    np.testing.assert_allclose(res.returns.to_numpy(), expected)
    np.testing.assert_allclose(res.turnover.to_numpy(), turnover)
    np.testing.assert_allclose(res.equity.to_numpy(), np.cumprod(1 + expected))
    assert res.freq == "15min"


# ---------------------------------------------------------------- costs


def test_costs_charged_on_change_only():
    idx = _index(10)
    opens = 100 + np.arange(10.0)
    tw = _weights(np.ones(10), idx)
    cm = CostModel(taker_bps=6.0, slippage_bps=4.0)  # 10 bps total
    assert cm.rate == pytest.approx(0.001)
    res = run_backtest(tw, {"BTCUSDT": _bars(opens, idx)}, {}, cm, "15min")
    assert (res.costs > 0).sum() == 1
    assert res.costs.iloc[1] == pytest.approx(0.001)
    assert res.costs.sum() == pytest.approx(0.001)


def test_per_symbol_fees_charge_each_coin_its_own_rate():
    idx = _index(4)
    opens = [100.0, 100.0, 100.0, 100.0]
    bars = {"BTCUSDT": _bars(opens, idx), "ETHUSDT": _bars(opens, idx)}
    tw = pd.DataFrame({"BTCUSDT": [0.5, 0.5, 0.5, 0.5], "ETHUSDT": [-0.5, -0.5, -0.5, -0.5]}, index=idx)
    cm = CostModel(taker_bps={"BTCUSDT": 3.0, "ETHUSDT": 11.0}, slippage_bps=3.0)
    np.testing.assert_allclose(cm.rates(["BTCUSDT", "ETHUSDT"]), [6e-4, 14e-4])
    res = run_backtest(tw, bars, {}, cm, "15min")
    assert res.costs.iloc[1] == pytest.approx(0.5 * 6e-4 + 0.5 * 14e-4)
    stress = run_backtest(tw, bars, {}, CostModel(cm.taker_bps, 3.0, multiplier=2.0), "15min")
    assert stress.costs.iloc[1] == pytest.approx(2 * res.costs.iloc[1])


def test_per_symbol_fees_missing_coin_raises():
    cm = CostModel(taker_bps={"BTCUSDT": 3.0}, slippage_bps=3.0)
    with pytest.raises(ValueError, match="ETHUSDT"):
        cm.rates(["BTCUSDT", "ETHUSDT"])


def test_cost_multiplier_doubles_costs():
    idx = _index(8)
    opens = [100, 102, 101, 103, 99, 100, 104, 105]
    tw = _weights([1, -1, 0.5, 0.5, 0, 1, -0.5, 0], idx)
    bars = {"BTCUSDT": _bars(opens, idx)}
    base = run_backtest(tw, bars, {}, CostModel(6, 3), "15min")
    stress = run_backtest(tw, bars, {}, CostModel(6, 3, multiplier=2.0), "15min")
    assert base.costs.sum() > 0
    np.testing.assert_allclose(stress.costs.to_numpy(), 2 * base.costs.to_numpy())
    np.testing.assert_allclose(stress.turnover.to_numpy(), base.turnover.to_numpy())


# ---------------------------------------------------------------- funding


def test_funding_long_pays_positive_rate():
    idx = _index(8, start="2024-01-01 07:00")
    opens = np.full(8, 100.0)  # flat price: PnL is funding only
    bars = {"BTCUSDT": _bars(opens, idx), "ETHUSDT": _bars(opens, idx)}
    rates = {
        "BTCUSDT": pd.Series([0.0001], index=pd.DatetimeIndex([pd.Timestamp("2024-01-01 08:00", tz="UTC")])),
        "ETHUSDT": pd.Series([0.0001], index=pd.DatetimeIndex([pd.Timestamp("2024-01-01 08:00", tz="UTC")])),
    }
    long_tw = pd.DataFrame({"BTCUSDT": 1.0}, index=idx)
    res = run_backtest(long_tw, bars, rates, ZERO_COST, "15min")
    bar = idx.get_loc(pd.Timestamp("2024-01-01 08:00", tz="UTC"))
    assert res.funding.iloc[bar] == pytest.approx(0.0001)
    assert res.returns.iloc[bar] == pytest.approx(-0.0001)
    assert res.funding.drop(idx[bar]).abs().sum() == 0.0

    short_tw = pd.DataFrame({"BTCUSDT": -1.0, "ETHUSDT": -1.0}, index=idx)
    res = run_backtest(short_tw, bars, rates, ZERO_COST, "15min")
    assert res.funding.iloc[bar] == pytest.approx(-0.0002)
    assert res.returns.iloc[bar] == pytest.approx(0.0002)


def test_missing_funding_symbol_is_zero():
    idx = _index(5)
    tw = _weights(np.ones(5), idx, col="SOLUSDT")
    res = run_backtest(tw, {"SOLUSDT": _bars(np.full(5, 10.0), idx)}, {}, ZERO_COST, "15min")
    assert res.funding.abs().sum() == 0.0


# ---------------------------------------------------------------- risk rules


def test_loss_limit_resumes_next_utc_day():
    idx = pd.date_range("2024-01-01 00:00", "2024-01-02 01:00", freq="15min", tz="UTC")
    t10 = pd.Timestamp("2024-01-01 10:00", tz="UTC")
    opens = np.where(idx <= t10, 100.0, 96.0)  # open 10:00 -> 10:15 is -4%
    tw = _weights(np.ones(len(idx)), idx)
    res = run_backtest(tw, {"BTCUSDT": _bars(opens, idx)}, {}, ZERO_COST, "15min",
                       daily_loss_limit=0.03)
    w = res.weights["BTCUSDT"]
    assert w.loc[t10] == 1.0
    assert res.returns.loc[t10] == pytest.approx(-0.04)
    locked = w.loc["2024-01-01 10:15":"2024-01-01 23:45"]
    assert len(locked) == 55 and (locked == 0.0).all()
    assert w.loc["2024-01-02 00:00"] == 1.0
    assert (w.loc["2024-01-02 00:00":] == 1.0).all()


def test_loss_limit_flatten_cost_charged_next_bar():
    idx = pd.date_range("2024-01-01 00:00", periods=8, freq="15min", tz="UTC")
    opens = [100, 100, 95, 95, 95, 95, 95, 95]  # bar 1 loses 5%
    tw = _weights(np.ones(8), idx)
    res = run_backtest(tw, {"BTCUSDT": _bars(opens, idx)}, {}, CostModel(5, 5), "15min")
    assert res.costs.iloc[1] == pytest.approx(0.001)  # entry
    assert res.weights["BTCUSDT"].iloc[2] == 0.0
    assert res.costs.iloc[2] == pytest.approx(0.001)  # flatten
    assert res.costs.iloc[3:].sum() == 0.0


def test_no_trade_on_stale_bar():
    idx = _index(7)
    opens = [100, 101, 102, 102, 103, 104, 105]
    stale = [False, False, False, True, False, False, False]
    tw = _weights([1, 1, 0.5, 0.5, 0.5, 0.5, 0.5], idx)  # wants 0.5 from bar 3 on
    res = run_backtest(tw, {"BTCUSDT": _bars(opens, idx, stale)}, {}, CostModel(5, 5), "15min")
    w = res.weights["BTCUSDT"]
    assert w.iloc[3] == 1.0  # stale: held unchanged
    assert res.costs.iloc[3] == 0.0
    assert w.iloc[4] == 0.5  # trades on the next fresh bar
    assert res.costs.iloc[4] == pytest.approx(0.5 * 0.001)
    assert res.returns.iloc[3] == pytest.approx(1.0 * (103 / 102 - 1))


def test_nan_prices_mean_zero_position():
    idx = _index(8)
    btc = _bars(100 + np.arange(8.0), idx)
    sol_opens = np.r_[np.full(4, np.nan), 10.0, 11.0, 12.0, 13.0]
    sol = _bars(sol_opens, idx)
    tw = pd.DataFrame({"BTCUSDT": 0.5, "SOLUSDT": 0.5}, index=idx)
    res = run_backtest(tw, {"BTCUSDT": btc, "SOLUSDT": sol}, {}, ZERO_COST, "15min")
    assert (res.weights["SOLUSDT"].iloc[:4] == 0.0).all()
    assert (res.weights["SOLUSDT"].iloc[4:] == 0.5).all()
    assert np.isfinite(res.returns).all()
    assert res.returns.iloc[4] == pytest.approx(0.5 * (101 + 4) / (100 + 4) - 0.5 + 0.5 * (11 / 10 - 1))


def test_unknown_symbol_raises():
    idx = _index(4)
    tw = _weights(np.ones(4), idx, col="DOGEUSDT")
    with pytest.raises(ValueError):
        run_backtest(tw, {"BTCUSDT": _bars(np.full(4, 1.0), idx)}, {}, ZERO_COST, "15min")


def test_extra_bars_symbols_ignored():
    idx = _index(4)
    tw = _weights(np.ones(4), idx)
    bars = {"BTCUSDT": _bars(np.full(4, 1.0), idx), "ETHUSDT": _bars(np.full(4, 2.0), idx)}
    res = run_backtest(tw, bars, {}, ZERO_COST, "15min")
    assert list(res.weights.columns) == ["BTCUSDT"]


# ---------------------------------------------------------------- sizing


def _gbm(n, ann_vol, bars_per_year, seed):
    rng = np.random.default_rng(seed)
    sigma = ann_vol / math.sqrt(bars_per_year)
    return 100 * np.exp(np.cumsum(rng.normal(-0.5 * sigma**2, sigma, n)))


def test_vol_target_hits_target_on_synthetic_gbm():
    bpy = 365 * 24
    n = 2 * 365 * 24
    idx = _index(n, freq="1h")
    opens = _gbm(n, 0.60, bpy, seed=7)
    bars = _bars(opens, idx)
    rets = pd.DataFrame({"BTCUSDT": bars["close"].pct_change()})
    sig = pd.DataFrame({"BTCUSDT": 1.0}, index=idx)
    lookback = 30 * 24
    tw = vol_target_weights(sig, rets, bpy, lookback_bars=lookback)
    res = run_backtest(tw, {"BTCUSDT": bars}, {}, ZERO_COST, "1h")
    live = res.returns.iloc[lookback + 2:-1]
    realized = live.std() * math.sqrt(bpy)
    assert abs(realized - 0.15) <= 0.03


def test_gross_cap_enforced():
    bpy = 365.0
    n = 400
    idx = _index(n, freq="1D")
    rng = np.random.default_rng(3)
    rets = pd.DataFrame({
        "BTCUSDT": rng.normal(0, 0.05 / math.sqrt(bpy), n),
        "ETHUSDT": rng.normal(0, 0.05 / math.sqrt(bpy), n),
    }, index=idx)
    sig = pd.DataFrame({"BTCUSDT": 1.0, "ETHUSDT": 1.0}, index=idx)
    w = vol_target_weights(sig, rets, bpy, lookback_bars=30)
    live = w.iloc[30:]
    # Uncapped each coin would be ~0.075 / 0.05 = 1.5, so Σ|w| ~ 3 before the cap.
    np.testing.assert_allclose(live.abs().sum(axis=1).to_numpy(), 2.0)
    assert (live > 0.5).all().all()


def test_vol_target_weight_formula_and_warmup():
    bpy = 365.0
    idx = _index(6, freq="1D")
    rets = pd.DataFrame({"A": [np.nan, 0.01, -0.01, 0.02, 0.0, -0.02],
                         "B": [np.nan, 0.03, -0.03, 0.01, 0.02, -0.01]}, index=idx)
    sig = pd.DataFrame({"A": [1, 1, 1, 1, -1, np.nan], "B": [1, 1, 1, 0, 1, 1]}, index=idx, dtype=float)
    w = vol_target_weights(sig, rets, bpy, lookback_bars=3, target_vol=0.15, gross_cap=100.0)
    vol = rets.rolling(3, min_periods=3).std() * math.sqrt(bpy)
    # Rows 0-2 have no full window yet.
    assert (w.iloc[:3] == 0.0).all().all()
    # Row 3: A active, B signal 0 -> only A, full budget.
    assert w["A"].iloc[3] == pytest.approx(0.15 / vol["A"].iloc[3])
    assert w["B"].iloc[3] == 0.0
    # Row 4: both active, half budget each, A short.
    assert w["A"].iloc[4] == pytest.approx(-0.075 / vol["A"].iloc[4])
    assert w["B"].iloc[4] == pytest.approx(0.075 / vol["B"].iloc[4])
    # Row 5: A NaN signal -> 0, B gets the full budget.
    assert w["A"].iloc[5] == 0.0
    assert w["B"].iloc[5] == pytest.approx(0.15 / vol["B"].iloc[5])


def test_vol_target_default_lookback_is_30_days():
    bpy = 365.0
    n = 40
    idx = _index(n, freq="1D")
    rng = np.random.default_rng(0)
    rets = pd.DataFrame({"A": rng.normal(0, 0.02, n)}, index=idx)
    sig = pd.DataFrame({"A": 1.0}, index=idx)
    w = vol_target_weights(sig, rets, bpy)
    assert (w["A"].iloc[:29] == 0.0).all()
    assert (w["A"].iloc[29:] != 0.0).all()
