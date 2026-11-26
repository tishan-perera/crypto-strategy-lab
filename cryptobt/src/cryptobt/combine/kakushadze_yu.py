"""Kakushadze-Yu alpha combination ("How to Combine a Billion Alphas", 2017).

Weights are fitted on development + validation daily returns only.

Note: with few strategies and a long history, KY reduces to roughly
inverse-volatility weights over the positive-E strategies. That is expected.
"""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

LOOKBACK_D = 60
_EPS = 1e-12


def _inverse_vol(sigma: pd.Series) -> pd.Series:
    w = 1.0 / sigma
    return w / w.abs().sum()


def kakushadze_yu_weights(alpha_returns: pd.DataFrame) -> pd.Series:
    """Return weights (|w| sums to 1) indexed by the original columns.

    Strategies whose expected return E (mean of the last 60 daily rows, or all
    rows if fewer) is <= 0 get weight exactly 0 and are dropped before the
    algorithm runs. N == 0 -> all zeros (warning); N == 1 -> 1.0; N == 2 ->
    inverse-vol (logged); N >= 3 -> KY regression residual, falling back to
    inverse-vol if degenerate.
    """
    out = pd.Series(0.0, index=alpha_returns.columns, dtype=float)
    X = alpha_returns.dropna(how="any")

    E_all = X.tail(LOOKBACK_D).mean()
    keep = [c for c in X.columns if E_all[c] > 0]
    if not keep:
        logger.warning("KY combine: no strategy has positive expected return; all weights 0")
        return out
    if len(keep) == 1:
        out[keep[0]] = 1.0
        return out

    X = X[keep]
    E = E_all[keep]
    R = X - X.mean()
    sigma = R.std(ddof=1)

    if len(keep) == 2:
        logger.info("KY combine: N=2, falling back to inverse-volatility weights")
        out[keep] = _inverse_vol(sigma)
        return out

    Y = R / sigma
    lam = Y.sub(Y.mean(axis=1), axis=0).to_numpy()[:-1]  # (T-1) x N
    e_norm = (E / sigma).to_numpy()
    coef, *_ = np.linalg.lstsq(lam.T, e_norm, rcond=None)
    eps = e_norm - lam.T @ coef
    w = eps / sigma.to_numpy()
    total = np.abs(w).sum()
    if not np.isfinite(total) or total < _EPS:
        logger.info("KY combine: degenerate regression, falling back to inverse-volatility")
        out[keep] = _inverse_vol(sigma)
        return out
    out[keep] = w / total
    return out


def combine_returns(alpha_returns: pd.DataFrame, weights: pd.Series) -> pd.Series:
    """Sum_i w_i * returns_i on rows where every weighted (w != 0) column is present."""
    active = [c for c in weights.index if weights[c] != 0]
    sub = alpha_returns[active].dropna(how="any")
    return (sub * weights[active]).sum(axis=1)
