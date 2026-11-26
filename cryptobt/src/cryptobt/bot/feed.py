"""Replay data feed that refuses to hand out data from the future."""
from __future__ import annotations

import numpy as np
import pandas as pd

from cryptobt.data.load import _resample, align_funding

_DAY = pd.Timedelta(days=1)


class FutureDataRequested(Exception):
    """Raised when a caller asks for data stamped after the current replay time."""


class ReplayFeed:
    """Serves 15-minute bars, daily bars and funding as of a movable "now".

    Everything is precomputed in ``__init__``; each per-bar call is O(1) or a slice.
    """

    def __init__(self, bars15: dict[str, pd.DataFrame], funding: dict[str, pd.Series]):
        self._bars = bars15
        self._funding = funding
        self.symbols = list(bars15)
        self.index: pd.DatetimeIndex = bars15[self.symbols[0]].index
        self._daily = {s: _resample(df, "1D") for s, df in bars15.items()}
        # a day stamped D is complete once now >= D + 1 day
        first = next(iter(self._daily.values()))
        self._daily_end = first.index + _DAY
        self._aligned = {s: align_funding(funding[s], self.index).to_numpy() for s in self.symbols}
        self._pos: int | None = None
        self._now: pd.Timestamp | None = None

    def set_time(self, t: pd.Timestamp) -> None:
        self._pos = self.index.get_loc(t)
        self._now = t

    def _require_now(self) -> pd.Timestamp:
        if self._now is None:
            raise RuntimeError("ReplayFeed.set_time has not been called")
        return self._now

    def _check(self, t: pd.Timestamp, what: str) -> None:
        now = self._require_now()
        if t > now:
            raise FutureDataRequested(f"{what} requested for {t} but now is {now}")

    def history(self, until: pd.Timestamp) -> dict[str, pd.DataFrame]:
        self._check(until, "history")
        n = self.index.searchsorted(until, side="right")
        return {s: df.iloc[:n] for s, df in self._bars.items()}

    def daily_history(self) -> dict[str, pd.DataFrame]:
        now = self._require_now()
        n = self._daily_end.searchsorted(now, side="right")
        return {s: df.iloc[:n] for s, df in self._daily.items()}

    def bar(self, t: pd.Timestamp) -> dict[str, pd.Series]:
        self._check(t, "bar")
        i = self.index.get_loc(t)
        return {s: df.iloc[i] for s, df in self._bars.items()}

    def funding_due(self, t: pd.Timestamp) -> dict[str, float]:
        self._check(t, "funding")
        i = self.index.get_loc(t)
        return {s: float(a[i]) for s, a in self._aligned.items()}

    def daily_funding(self) -> dict[str, pd.Series]:
        now = self._require_now()
        return {s: r.iloc[:r.index.searchsorted(now, side="left")] for s, r in self._funding.items()}
