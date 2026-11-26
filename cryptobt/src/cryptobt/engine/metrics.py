"""Performance metrics for per-bar net simple return series (UTC DatetimeIndex)."""
from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
import pandas as pd
from scipy.stats import norm

from cryptobt.config import Period

EULER_GAMMA = 0.5772


def sharpe(returns: pd.Series, bars_per_year: float) -> float:
    """Annualized Sharpe, risk-free 0. Returns 0.0 when std is 0 (or undefined)."""
    std = returns.std(ddof=1)
    # Constant series give std ~1e-19 from float noise, so compare with a tolerance.
    if not np.isfinite(std) or std <= 1e-12 * max(1.0, abs(returns.mean())):
        return 0.0
    return float(returns.mean() / std * math.sqrt(bars_per_year))


def max_drawdown(equity: pd.Series) -> float:
    """Max peak-to-trough drawdown as a positive fraction (0.25 == -25%)."""
    peak = equity.cummax()
    return float((1.0 - equity / peak).max())


def total_return(returns: pd.Series) -> float:
    """Compounded total return."""
    return float((1.0 + returns).prod() - 1.0)


def total_without_best_month(returns: pd.Series) -> float:
    """Compounded return after dropping the best UTC calendar month."""
    if returns.empty:
        return 0.0
    monthly = (1.0 + returns).groupby([returns.index.year, returns.index.month]).prod()
    return float(monthly.drop(monthly.idxmax()).prod() - 1.0)


def daily_returns(returns: pd.Series) -> pd.Series:
    """Compound per-bar returns into UTC calendar-day returns."""
    if returns.empty:
        return returns
    return (1.0 + returns).resample("1D").prod() - 1.0


def daily_sharpe(returns: pd.Series) -> float:
    """Sharpe on UTC-day compounded returns, annualized with 365 (same basis at any bar size)."""
    return sharpe(daily_returns(returns), 365)


def regime_totals(returns: pd.Series, regimes: Sequence[Period]) -> dict[str, float | None]:
    """Compounded return within each regime, keyed by name.

    None when the series has no rows in that regime (shown as "n/a"); 0.0 only for real
    zero returns.
    """
    out: dict[str, float | None] = {}
    for p in regimes:
        mask = returns.index >= p.start
        if p.end_exclusive is not None:
            mask &= returns.index < p.end_exclusive
        out[p.name] = total_return(returns[mask]) if mask.any() else None
    return out


def deflated_sharpe(
    sr: float,
    n_trials: int,
    n_obs: int,
    skew: float,
    kurtosis: float,
    sr_trials_std: float,
) -> float:
    """Deflated Sharpe ratio (Bailey & Lopez de Prado 2014), a probability in [0, 1].

    `sr` is the per-bar (non-annualized) Sharpe; `kurtosis` is raw (3 for normal).
    With n_trials == 1 the expected-max term is undefined, so sr0 = 0 (plain PSR).
    """
    if n_trials <= 1:
        sr0 = 0.0
    else:
        g = EULER_GAMMA
        sr0 = sr_trials_std * (
            (1 - g) * norm.ppf(1 - 1 / n_trials)
            + g * norm.ppf(1 - 1 / (n_trials * math.e))
        )
    var_term = 1 - skew * sr + (kurtosis - 1) / 4 * sr**2
    if var_term <= 0:
        return 0.0
    return float(norm.cdf((sr - sr0) * math.sqrt(n_obs - 1) / math.sqrt(var_term)))
