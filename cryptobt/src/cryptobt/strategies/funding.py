"""S5: funding-rate contrarian. Fade crowded positioning: short when funding is unusually high,
long when unusually low, flat once the z-score crosses back through zero."""
from __future__ import annotations

import numpy as np
import pandas as pd

from cryptobt.config import SYMBOLS
from cryptobt.strategies.base import register


def last_known_funding(funding: pd.Series, index: pd.DatetimeIndex, freq: str) -> pd.Series:
    """For each bar (open time in ``index``), the latest funding rate stamped strictly before the
    bar's close (open + freq). A step series; NaN before the first print."""
    stamps = funding.index.to_numpy()
    closes = (index + pd.Timedelta(freq)).to_numpy()
    pos = np.searchsorted(stamps, closes, side="left") - 1
    vals = funding.to_numpy(dtype=float)
    out = np.where(pos >= 0, vals[np.clip(pos, 0, None)], np.nan)
    return pd.Series(out, index=index)


def _position_from_z(z: np.ndarray, z_entry: float) -> np.ndarray:
    pos = np.full(len(z), np.nan)
    cur = 0.0
    for i, v in enumerate(z):
        if np.isnan(v):
            cur = 0.0
            continue
        if cur == -1.0 and v <= 0:
            cur = 0.0
        elif cur == 1.0 and v >= 0:
            cur = 0.0
        if cur == 0.0:
            if v > z_entry:
                cur = -1.0
            elif v < -z_entry:
                cur = 1.0
        pos[i] = cur
    return pos


class FundingContrarian:
    name = "s5_funding"
    freq = "1h"
    sized = True

    def __init__(self, z_window: int = 2160, z_entry: float = 2.0, symbols=SYMBOLS) -> None:
        if z_window < 2:
            raise ValueError("z_window must be >= 2")
        self.symbols = tuple(symbols)
        self.params = {"z_window": z_window, "z_entry": z_entry}

    def signals(self, bars: dict[str, pd.DataFrame], funding: dict[str, pd.Series]) -> pd.DataFrame:
        w, entry = self.params["z_window"], self.params["z_entry"]
        index = bars[self.symbols[0]].index
        cols = {}
        for s in self.symbols:
            rate = last_known_funding(funding[s], index, self.freq)
            roll = rate.rolling(w, min_periods=w)
            z = ((rate - roll.mean()) / roll.std()).to_numpy()
            cols[s] = _position_from_z(z, entry)
        return pd.DataFrame(cols, index=index)


register(FundingContrarian.name, FundingContrarian)
