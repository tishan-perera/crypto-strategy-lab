"""Replay-vs-harness tracking metrics and the minimum-capital search."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from cryptobt.config import TRACK_MAX_ANN_DIFF, TRACK_MIN_CORR

DAYS_PER_YEAR = 365


@dataclass(frozen=True)
class Tracking:
    corr: float
    ann_return_replay: float
    ann_return_harness: float
    ann_diff: float
    tracks: bool


def _annualized(r: pd.Series) -> float:
    n = len(r)
    if n == 0:
        return float("nan")
    return float(np.prod(1.0 + r.to_numpy()) ** (DAYS_PER_YEAR / n) - 1.0)


def tracking(replay_daily: pd.Series, harness_daily: pd.Series) -> Tracking:
    """Compare two UTC-daily return series on their common days.

    Undefined correlation (< 2 common days or a constant series) is NaN and never tracks.
    """
    both = pd.concat([replay_daily, harness_daily], axis=1, join="inner").dropna()
    rep, har = both.iloc[:, 0], both.iloc[:, 1]
    if len(both) < 2 or rep.std() == 0 or har.std() == 0:
        corr = float("nan")
    else:
        corr = float(rep.corr(har))
    a_rep, a_har = _annualized(rep), _annualized(har)
    diff = abs(a_rep - a_har) if len(both) else float("nan")
    tracks = bool(corr >= TRACK_MIN_CORR and diff <= TRACK_MAX_ANN_DIFF)  # NaN compares False
    return Tracking(corr, a_rep, a_har, diff, tracks)


def min_capital(results: dict[float, dict[str, Tracking]]) -> float | None:
    """Smallest capital for which every period tracks, else None."""
    passing = [c for c, periods in results.items() if periods and all(t.tracks for t in periods.values())]
    return min(passing) if passing else None
