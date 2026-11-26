"""S1: one-sided Hodrick-Prescott trend. The filter is re-run on a trailing window at every day,
keeping only the last trend value, so no future data leaks into the trend at t."""
from __future__ import annotations

import numpy as np
import pandas as pd
from statsmodels.tsa.filters.hp_filter import hpfilter

from cryptobt.strategies.base import register


def one_sided_trend(close: pd.Series, lamb: float, window: int) -> pd.Series:
    """Log-price HP trend at t using only the ``window`` closes ending at t (NaN until a full
    window of non-NaN closes exists, and wherever the trailing window contains a NaN)."""
    logc = np.log(close.to_numpy(dtype=float))
    out = np.full(len(logc), np.nan)
    ok = ~np.isnan(logc)
    first = int(np.argmax(ok)) if ok.any() else len(logc)
    for t in range(first + window - 1, len(logc)):
        w = logc[t - window + 1: t + 1]
        if np.isnan(w).any():
            continue
        out[t] = hpfilter(w, lamb=lamb)[1][-1]
    return pd.Series(out, index=close.index)


class HPTrend:
    name = "s1_hp_trend"
    freq = "1D"
    sized = True

    def __init__(self, lamb: float = 100_000, window: int = 365, symbols=("BTCUSDT", "ETHUSDT")) -> None:
        if window < 3:
            raise ValueError("window must be >= 3")
        self.symbols = tuple(symbols)
        self.params = {"lamb": lamb, "window": window}

    def signals(self, bars: dict[str, pd.DataFrame], funding: dict[str, pd.Series]) -> pd.DataFrame:
        cols = {}
        for s in self.symbols:
            trend = one_sided_trend(bars[s]["close"], self.params["lamb"], self.params["window"])
            cols[s] = np.sign(trend.diff())  # NaN wherever either trend value is NaN
        return pd.DataFrame(cols, index=bars[self.symbols[0]].index)


register(HPTrend.name, HPTrend)
