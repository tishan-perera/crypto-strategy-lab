"""Pass/fail gates: a cheap validation kill-gate and the final holdout pass bar."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy.stats import kurtosis as _kurtosis
from scipy.stats import skew as _skew

from cryptobt.config import BARS_PER_YEAR, MAX_DRAWDOWN_LIMIT, REGIMES
from cryptobt.engine.backtest import BacktestResult
from cryptobt.engine.metrics import (
    daily_sharpe,
    deflated_sharpe,
    max_drawdown,
    regime_totals,
    sharpe,
    total_return,
    total_without_best_month,
)


@dataclass
class GateResult:
    passed: bool
    checks: dict[str, bool]
    values: dict[str, float] = field(default_factory=dict)
    label: str = "fail"  # "pass" | "fail" | "fragile" | "killed_at_validation"


_DD_EPS = 1e-9  # float noise tolerance so a drawdown of exactly 0.20 passes


def _ann_sharpe(res: BacktestResult) -> float:
    return sharpe(res.returns, BARS_PER_YEAR[res.freq])


def validation_gate(res: BacktestResult) -> GateResult:
    ret = total_return(res.returns)
    dd = max_drawdown(res.equity)
    checks = {"profitable": ret > 0, "drawdown_ok": dd <= MAX_DRAWDOWN_LIMIT + _DD_EPS}
    passed = all(checks.values())
    return GateResult(
        passed=passed,
        checks=checks,
        values={"total_return": ret, "max_drawdown": dd},
        label="pass" if passed else "killed_at_validation",
    )


def _holdout_deflated_sharpe(
    holdout: BacktestResult, n_trials: int, trial_sharpes: list[float]
) -> float:
    r = holdout.returns.dropna()
    n_obs = len(r)
    bpy = BARS_PER_YEAR[holdout.freq]
    if n_obs < 3:
        return 0.0
    std = r.std(ddof=1)
    if not np.isfinite(std) or std <= 1e-12 * max(1.0, abs(r.mean())):
        return 0.0  # zero-variance holdout: SR, skew and kurtosis are undefined
    sr_bar = float(r.mean() / std)
    skew = float(_skew(r))
    kurt = float(_kurtosis(r, fisher=False))
    if len(trial_sharpes) >= 2:
        sr_trials_std = float(np.std(trial_sharpes, ddof=1)) / math.sqrt(bpy)
    else:
        sr_trials_std = 0.0
    if not (np.isfinite(skew) and np.isfinite(kurt)):
        return 0.0
    dsr = deflated_sharpe(sr_bar, n_trials, n_obs, skew, kurt, sr_trials_std)
    return dsr if np.isfinite(dsr) else 0.0


def pass_bar(
    holdout: BacktestResult,
    holdout_2x: BacktestResult,
    dev_val: BacktestResult,
    btc_bh_holdout: BacktestResult,
    ma_holdout: BacktestResult,
    n_trials: int,
    trial_sharpes: list[float],
) -> GateResult:
    h_ret = total_return(holdout.returns)
    h2_ret = total_return(holdout_2x.returns)
    # Displayed Sharpes stay at each result's own bar frequency; the gate compares
    # Sharpes on daily-compounded returns so every strategy and baseline is on one basis.
    h_sr = _ann_sharpe(holdout)
    bh_sr = _ann_sharpe(btc_bh_holdout)
    ma_sr = _ann_sharpe(ma_holdout)
    h_sr_d = daily_sharpe(holdout.returns)
    bh_sr_d = daily_sharpe(btc_bh_holdout.returns)
    ma_sr_d = daily_sharpe(ma_holdout.returns)
    combined = pd.concat([dev_val.returns, holdout.returns]).sort_index()
    # One continuous equity curve across all periods, so a drawdown spanning the
    # DEV+VAL -> holdout boundary is measured whole.
    dd = max_drawdown((1.0 + combined).cumprod()) if len(combined) else 0.0
    dd_dv = max_drawdown(dev_val.equity) if len(dev_val.equity) else 0.0
    dd_h = max_drawdown(holdout.equity) if len(holdout.equity) else 0.0
    ex_best = total_without_best_month(combined)
    regimes = regime_totals(dev_val.returns, REGIMES)
    n_regimes_pos = sum(1 for v in regimes.values() if v is not None and v > 0)
    dsr = _holdout_deflated_sharpe(holdout, n_trials, trial_sharpes)

    checks = {
        "holdout_profitable": h_ret > 0,
        "beats_buyhold_sharpe": h_sr_d > bh_sr_d,
        "beats_ma_sharpe": h_sr_d > ma_sr_d,
        "drawdown_ok": dd <= MAX_DRAWDOWN_LIMIT + _DD_EPS,
        "ex_best_month_profitable": ex_best > 0,
        "regimes_ok": n_regimes_pos >= 2,
        "survives_2x": h2_ret > 0,
    }
    values: dict[str, float | None] = {
        "holdout_total_return": h_ret,
        "holdout_2x_total_return": h2_ret,
        "holdout_sharpe": h_sr,
        "buyhold_sharpe": bh_sr,
        "ma_sharpe": ma_sr,
        "holdout_sharpe_daily": h_sr_d,
        "buyhold_sharpe_daily": bh_sr_d,
        "ma_sharpe_daily": ma_sr_d,
        "max_drawdown": dd,
        "dev_val_max_drawdown": dd_dv,
        "holdout_max_drawdown": dd_h,
        "ex_best_month_total_return": ex_best,
        "regimes_positive": float(n_regimes_pos),
        "deflated_sharpe": dsr,
        "n_trials": float(n_trials),
    }
    values.update({f"regime_{k}": v for k, v in regimes.items()})

    passed = all(checks.values())
    if passed:
        label = "pass"
    elif all(v for k, v in checks.items() if k != "survives_2x"):
        label = "fragile"
    else:
        label = "fail"
    return GateResult(passed=passed, checks=checks, values=values, label=label)
