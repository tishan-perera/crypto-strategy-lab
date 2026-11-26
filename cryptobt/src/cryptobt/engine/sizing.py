"""Volatility-target position sizing."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from cryptobt.config import GROSS_CAP, TARGET_VOL


def vol_target_weights(
    signals: pd.DataFrame,
    returns: pd.DataFrame,
    bars_per_year: float,
    lookback_bars: int | None = None,
    target_vol: float = TARGET_VOL,
    gross_cap: float = GROSS_CAP,
) -> pd.DataFrame:
    """Target weights decided at the close of each bar.

    Each active coin gets risk budget ``target_vol / n_active`` and weight
    ``signal * budget / trailing_vol``, where trailing_vol is the annualized rolling
    sample std of ``returns`` over ``lookback_bars`` bars up to and including bar t
    (``min_periods = lookback_bars``; weight 0 before that). A coin is active when its
    signal is non-NaN and non-zero and its vol is finite and positive. Each row is then
    scaled down so that sum(|w|) <= gross_cap. ``lookback_bars=None`` means 30 days.
    """
    if lookback_bars is None:
        lookback_bars = int(round(30 * bars_per_year / 365))
    if lookback_bars < 2:
        raise ValueError("lookback_bars must be >= 2 for a sample std")

    rets = returns.reindex(index=signals.index, columns=signals.columns)
    vol = rets.rolling(lookback_bars, min_periods=lookback_bars).std() * math.sqrt(bars_per_year)

    sig = signals.to_numpy(dtype=float)
    v = vol.to_numpy(dtype=float)
    active = np.isfinite(sig) & (sig != 0) & np.isfinite(v) & (v > 0)
    n_active = active.sum(axis=1, keepdims=True)
    budget = np.divide(target_vol, n_active, out=np.zeros(n_active.shape), where=n_active > 0)

    w = np.zeros_like(sig)
    np.divide(sig * budget, v, out=w, where=active)

    gross = np.abs(w).sum(axis=1, keepdims=True)
    scale = np.ones_like(gross)
    np.divide(gross_cap, gross, out=scale, where=gross > gross_cap)
    return pd.DataFrame(w * scale, index=signals.index, columns=signals.columns)


def unit_vol_target_weights(
    signals: pd.DataFrame,
    returns: pd.DataFrame,
    bars_per_year: float,
    lookback_bars: int | None = None,
    target_vol: float = TARGET_VOL,
    gross_cap: float = GROSS_CAP,
) -> pd.DataFrame:
    """Size the whole row as one unit (pairs): scale every leg by the same factor.

    At bar t the book is the signal row s_t. Its trailing annualized vol is
    sqrt(s_t' C_t s_t), where C_t is the rolling sample covariance of ``returns`` over
    ``lookback_bars`` bars up to and including t (so it is the vol of the spread's
    return series w_a*r_a + w_b*r_b with today's leg weights, from past data only).
    Weights are s_t * target_vol / that vol, so the ratio between legs (the hedge ratio)
    is unchanged. The row is then scaled down so that sum(|w|) <= gross_cap. NaN
    signals count as 0; a row whose active legs lack a full covariance window is 0.
    ``lookback_bars=None`` means 30 days.
    """
    if lookback_bars is None:
        lookback_bars = int(round(30 * bars_per_year / 365))
    if lookback_bars < 2:
        raise ValueError("lookback_bars must be >= 2 for a sample covariance")

    cols = list(signals.columns)
    rets = returns.reindex(index=signals.index, columns=cols)
    sig = np.nan_to_num(signals.to_numpy(dtype=float), nan=0.0, posinf=0.0, neginf=0.0)
    n, k = sig.shape
    var = np.zeros(n)
    bad = np.zeros(n, dtype=bool)
    for i in range(k):
        for j in range(i, k):
            c = (rets[cols[i]].rolling(lookback_bars, min_periods=lookback_bars).cov(rets[cols[j]])
                 .to_numpy(dtype=float) * bars_per_year)
            used = (sig[:, i] != 0) & (sig[:, j] != 0)
            bad |= used & ~np.isfinite(c)
            term = np.where(used, sig[:, i] * sig[:, j] * np.nan_to_num(c), 0.0)
            var += term if i == j else 2.0 * term
    ok = ~bad & (var > 0)
    scale = np.zeros(n)
    np.divide(target_vol, np.sqrt(var, where=ok, out=np.zeros(n)), out=scale, where=ok)
    w = sig * scale[:, None]

    gross = np.abs(w).sum(axis=1, keepdims=True)
    cap = np.ones_like(gross)
    np.divide(gross_cap, gross, out=cap, where=gross > gross_cap)
    return pd.DataFrame(w * cap, index=signals.index, columns=signals.columns)
