import numpy as np
import pytest
import pandas as pd

from cryptobt.engine.backtest import BacktestResult
from cryptobt.evaluate.gates import GateResult, pass_bar, validation_gate


def make_result(returns: pd.Series, freq: str = "1D") -> BacktestResult:
    equity = (1.0 + returns).cumprod()
    zeros = pd.Series(0.0, index=returns.index)
    return BacktestResult(
        returns=returns,
        equity=equity,
        weights=pd.DataFrame(index=returns.index),
        turnover=zeros,
        costs=zeros,
        funding=zeros,
        freq=freq,
    )


def daily(start: str, end: str, mean: float, amp: float) -> pd.Series:
    idx = pd.date_range(start, end, freq="D", tz="UTC")
    wiggle = amp * np.sin(np.arange(len(idx)) * 1.7)
    return pd.Series(mean + wiggle, index=idx)


def good_inputs():
    dev_val = make_result(daily("2021-01-01", "2024-12-31", 0.001, 0.002))
    holdout = make_result(daily("2025-01-01", "2025-12-31", 0.002, 0.002))
    holdout_2x = make_result(daily("2025-01-01", "2025-12-31", 0.0015, 0.002))
    btc = make_result(daily("2025-01-01", "2025-12-31", 0.001, 0.02))
    ma = make_result(daily("2025-01-01", "2025-12-31", 0.001, 0.01))
    return dict(
        holdout=holdout,
        holdout_2x=holdout_2x,
        dev_val=dev_val,
        btc_bh_holdout=btc,
        ma_holdout=ma,
        n_trials=5,
        trial_sharpes=[0.5, 0.8, 1.0, 1.2, 0.3],
    )


def _dd_returns(depth: float) -> pd.Series:
    # One drop of exactly `depth` after a flat start, then flat.
    idx = pd.date_range("2024-01-01", periods=60, freq="D", tz="UTC")
    r = pd.Series(0.01, index=idx)
    r.iloc[30] = -depth
    return r


def test_validation_gate_kills_unprofitable():
    res = make_result(daily("2024-01-01", "2024-12-31", -0.001, 0.001))
    g = validation_gate(res)
    assert isinstance(g, GateResult)
    assert not g.checks["profitable"]
    assert not g.passed
    assert g.label == "killed_at_validation"


def test_validation_gate_kills_deep_drawdown():
    deep = validation_gate(make_result(_dd_returns(0.21)))
    assert not deep.checks["drawdown_ok"]
    assert deep.label == "killed_at_validation"
    assert not deep.passed
    ok = validation_gate(make_result(_dd_returns(0.20)))
    assert ok.checks["drawdown_ok"]
    assert ok.checks["profitable"]
    assert ok.passed and ok.label == "pass"


def test_pass_bar_all_pass():
    g = pass_bar(**good_inputs())
    assert all(g.checks.values()), g.checks
    assert g.passed and g.label == "pass"
    assert "deflated_sharpe" in g.values
    assert 0.0 <= g.values["deflated_sharpe"] <= 1.0


def test_pass_bar_fragile_label():
    inp = good_inputs()
    inp["holdout_2x"] = make_result(daily("2025-01-01", "2025-12-31", -0.002, 0.002))
    g = pass_bar(**inp)
    assert not g.checks["survives_2x"]
    assert all(v for k, v in g.checks.items() if k != "survives_2x")
    assert not g.passed
    assert g.label == "fragile"


def test_pass_bar_fail_label_when_other_check_fails():
    inp = good_inputs()
    inp["btc_bh_holdout"] = make_result(daily("2025-01-01", "2025-12-31", 0.003, 0.0005))
    g = pass_bar(**inp)
    assert not g.checks["beats_buyhold_sharpe"]
    assert not g.passed and g.label == "fail"


def _dev_with_regimes(bull: float, bear: float, rec: float) -> BacktestResult:
    parts = [
        daily("2021-01-01", "2021-11-30", bull, 0.0005),
        daily("2021-12-01", "2022-12-31", bear, 0.0005),
        daily("2023-01-01", "2024-12-31", rec, 0.0005),
    ]
    return make_result(pd.concat(parts))


def test_pass_bar_regimes_two_of_three():
    inp = good_inputs()
    inp["dev_val"] = _dev_with_regimes(0.001, -0.0005, 0.001)
    assert pass_bar(**inp).checks["regimes_ok"]
    inp["dev_val"] = _dev_with_regimes(0.001, -0.0005, -0.0005)
    assert not pass_bar(**inp).checks["regimes_ok"]


def test_pass_bar_values_expose_numbers():
    g = pass_bar(**good_inputs())
    for k in ("holdout_sharpe", "buyhold_sharpe", "ma_sharpe", "max_drawdown",
              "holdout_total_return", "holdout_2x_total_return", "deflated_sharpe"):
        assert k in g.values


def test_pass_bar_fail_label_when_2x_and_other_check_fail():
    inp = good_inputs()
    inp["holdout_2x"] = make_result(daily("2025-01-01", "2025-12-31", -0.002, 0.002))
    inp["btc_bh_holdout"] = make_result(daily("2025-01-01", "2025-12-31", 0.003, 0.0005))
    g = pass_bar(**inp)
    assert not g.checks["survives_2x"] and not g.checks["beats_buyhold_sharpe"]
    assert g.label == "fail" and not g.passed


def test_pass_bar_zero_variance_holdout_dsr_is_zero():
    inp = good_inputs()
    idx = pd.date_range("2025-01-01", "2025-12-31", freq="D", tz="UTC")
    inp["holdout"] = make_result(pd.Series(0.001, index=idx))
    g = pass_bar(**inp)
    assert g.values["deflated_sharpe"] == 0.0


# ---------------------------------------------------------------- final review fixes

def test_pass_bar_drawdown_is_continuous_across_holdout_boundary():
    """I1: a drawdown that starts in DEV+VAL and deepens in the holdout is measured whole."""
    dv_idx = pd.date_range("2024-11-01", "2024-12-31", freq="D", tz="UTC")
    dv = pd.Series(0.0, index=dv_idx)
    dv.iloc[10] = 0.10    # new peak
    dv.iloc[20] = -0.10   # ends 10% below that peak
    h_idx = pd.date_range("2025-01-01", "2025-03-31", freq="D", tz="UTC")
    h = pd.Series(0.0, index=h_idx)
    h.iloc[5] = -0.12     # a further 12% fall: 1 - 0.9 * 0.88 = 20.8% from the peak
    h.iloc[40] = 0.30
    inp = good_inputs()
    inp["dev_val"], inp["holdout"] = make_result(dv), make_result(h)
    g = pass_bar(**inp)
    assert g.values["max_drawdown"] == pytest.approx(1 - 0.9 * 0.88)
    assert not g.checks["drawdown_ok"]
    # each segment alone is under the limit; both stay visible for display
    assert g.values["dev_val_max_drawdown"] == pytest.approx(0.10)
    assert g.values["holdout_max_drawdown"] == pytest.approx(0.12)


def _intraday_mean_reverting(seed: int = 0) -> pd.Series:
    """Hourly returns whose daily totals are smooth but whose bars are noisy (alternating)."""
    idx = pd.date_range("2025-01-01", "2025-12-31 23:00", freq="1h", tz="UTC")
    rng = np.random.default_rng(seed)
    n_days = len(idx) // 24
    day_drift = 0.002 + 0.001 * rng.standard_normal(n_days)
    alt = np.tile([0.01, -0.01], len(idx) // 2)
    r = np.repeat(day_drift / 24, 24) + alt
    return pd.Series(r, index=idx)


def test_pass_bar_sharpe_gates_use_daily_compounded_returns():
    """M2: every gate Sharpe is on UTC-day compounded returns annualized with 365."""
    from cryptobt.config import BARS_PER_YEAR
    from cryptobt.engine.metrics import daily_returns, sharpe

    h = make_result(_intraday_mean_reverting(), freq="1h")
    per_bar = sharpe(h.returns, BARS_PER_YEAR["1h"])
    per_day = sharpe(daily_returns(h.returns), 365)
    assert per_day > per_bar + 1.0  # the two disagree on this series
    inp = good_inputs()
    inp["holdout"] = h
    inp["holdout_2x"] = h
    # a baseline whose Sharpe sits between the per-bar and the daily figure
    idx = pd.date_range("2025-01-01", "2025-12-31", freq="D", tz="UTC")
    target = (per_bar + per_day) / 2
    wig = 0.01 * np.sin(np.arange(len(idx)) * 1.7)
    mean = target * wig.std(ddof=1) / np.sqrt(365)
    inp["btc_bh_holdout"] = make_result(pd.Series(mean + wig, index=idx))
    inp["ma_holdout"] = make_result(pd.Series(mean + wig, index=idx))
    g = pass_bar(**inp)
    assert g.values["holdout_sharpe_daily"] == pytest.approx(per_day)
    assert g.values["holdout_sharpe"] == pytest.approx(per_bar)  # display stays per-bar
    assert g.checks["beats_buyhold_sharpe"] and g.checks["beats_ma_sharpe"]


def test_pass_bar_regimes_without_data_are_not_counted():
    """M8: a regime with no data is None, not 0.0, and is not counted as positive."""
    inp = good_inputs()
    inp["dev_val"] = make_result(daily("2023-01-01", "2024-12-31", 0.001, 0.0005))
    g = pass_bar(**inp)
    assert g.values["regime_Bull"] is None and g.values["regime_Bear"] is None
    assert g.values["regimes_positive"] == 1.0
    assert not g.checks["regimes_ok"]
