"""Seeded synthetic bars and funding for tests (same shape as ``load_bars`` output)."""
from __future__ import annotations

from typing import Sequence

import numpy as np
import pandas as pd

START = pd.Timestamp("2021-01-01", tz="UTC")


def make_bars(symbols: Sequence[str], freq: str, n_bars: int, seed: int = 0) -> dict[str, pd.DataFrame]:
    """Seeded GBM bars on a shared UTC grid: columns open, high, low, close, volume, stale."""
    idx = pd.date_range(START, periods=n_bars, freq=freq, tz="UTC")
    step_years = pd.Timedelta(freq) / pd.Timedelta(days=365)
    rng = np.random.default_rng(seed)
    out: dict[str, pd.DataFrame] = {}
    for s in symbols:
        vol, drift = 0.8, 0.1
        rets = (drift - 0.5 * vol**2) * step_years + vol * np.sqrt(step_years) * rng.standard_normal(n_bars)
        close = 100.0 * np.exp(np.cumsum(rets))
        open_ = np.concatenate([[100.0], close[:-1]])
        wiggle = np.abs(rng.standard_normal(n_bars)) * vol * np.sqrt(step_years) * 0.5
        high = np.maximum(open_, close) * (1 + wiggle)
        low = np.minimum(open_, close) * (1 - wiggle)
        volume = rng.uniform(100, 1000, n_bars)
        out[s] = pd.DataFrame(
            {"open": open_, "high": high, "low": low, "close": close, "volume": volume,
             "stale": np.zeros(n_bars, dtype=bool)},
            index=idx,
        )
    return out


def make_funding(symbols: Sequence[str], index: pd.DatetimeIndex, seed: int = 0) -> dict[str, pd.Series]:
    """8-hourly funding rates (00/08/16 UTC) around 1e-4 covering ``index``."""
    stamps = pd.date_range(index[0].floor("D"), index[-1], freq="8h", tz="UTC")
    rng = np.random.default_rng(seed + 1_000)
    return {s: pd.Series(1e-4 + 5e-5 * rng.standard_normal(len(stamps)), index=stamps) for s in symbols}
