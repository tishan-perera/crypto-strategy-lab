"""Walk-forward retraining with positional label purging."""
from __future__ import annotations

from typing import Callable

import numpy as np
import pandas as pd


def walk_forward(
    fit_predict: Callable[[pd.DataFrame, pd.Series, pd.DataFrame], np.ndarray],
    X: pd.DataFrame,
    y: pd.Series,
    label_horizon_bars: int,
    min_train_bars: int,
    retrain_freq: str = "MS",
) -> pd.Series:
    """Out-of-sample predictions, retraining at each retrain date (month start).

    For retrain date d at position p in X.index, training uses rows with
    position < p - label_horizon_bars that have no NaN in X or y. Test rows are
    [d, next d); the last segment runs to the end of X. Test rows with NaN
    features get NaN. Segments with fewer than min_train_bars training rows
    (and everything before the first retrain date) are NaN.
    """
    pred = pd.Series(np.nan, index=X.index, dtype=float)
    n = len(X)
    if n == 0:
        return pred

    y = y.reindex(X.index)
    x_ok = ~X.isna().any(axis=1).to_numpy()
    train_ok = x_ok & ~y.isna().to_numpy()

    dates = pd.date_range(X.index[0], X.index[-1], freq=retrain_freq)
    starts = [int(X.index.searchsorted(d, side="left")) for d in dates]
    starts = sorted(set(s for s in starts if s < n))
    bounds = starts[1:] + [n]

    for p, end in zip(starts, bounds):
        tr_pos = np.flatnonzero(train_ok[: max(p - label_horizon_bars, 0)])
        if len(tr_pos) < min_train_bars:
            continue
        te_pos = np.flatnonzero(x_ok[p:end]) + p
        if len(te_pos) == 0:
            continue
        out = np.asarray(
            fit_predict(X.iloc[tr_pos], y.iloc[tr_pos], X.iloc[te_pos]), dtype=float
        )
        pred.iloc[te_pos] = out
    return pred
