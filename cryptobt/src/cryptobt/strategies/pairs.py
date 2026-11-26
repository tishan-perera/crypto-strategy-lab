"""S4: pairs mean reversion. Trade the log-spread between two coins (log a - beta * log b), fading
z-score extremes; market-neutral by construction (legs have opposite sign when beta > 0)."""
from __future__ import annotations

import numpy as np
import pandas as pd

from cryptobt.strategies.base import register


def _pairs_signals(z: np.ndarray, beta: np.ndarray, ok: np.ndarray, z_entry: float, z_exit: float) -> np.ndarray:
    """State machine over a z array -> (n, 2) weights for (a, b).

    Short the spread (a=-1, b=+beta) when z > z_entry, long (a=+1, b=-beta) when z < -z_entry, hold
    until |z| < z_exit, then go flat. Both legs are divided by max(1, |beta|). A NaN z, beta, or
    ``ok == False`` (a leg's close is missing) gives NaN for both legs and resets to flat."""
    n = len(z)
    out = np.full((n, 2), np.nan)
    state = 0  # -1 short spread, +1 long spread, 0 flat
    for i in range(n):
        v = z[i]
        if np.isnan(v) or np.isnan(beta[i]) or not ok[i]:
            state = 0
            continue
        if state != 0 and abs(v) < z_exit:
            state = 0
        if state == 0:
            if v > z_entry:
                state = -1
            elif v < -z_entry:
                state = 1
        scale = max(1.0, abs(beta[i]))
        out[i, 0] = state / scale
        out[i, 1] = -state * beta[i] / scale
    return out


class PairsMeanReversion:
    freq = "1h"
    sized = True
    # Size the pair as one unit (vol of the spread, same factor on both legs) so the
    # hedge ratio survives sizing and the book stays market-neutral.
    sizing = "unit"

    def __init__(self, leg_a: str = "ETHUSDT", leg_b: str = "BTCUSDT", beta_window: int = 720,
                 z_window: int = 720, z_entry: float = 2.0, z_exit: float = 0.5,
                 name: str = "s4_pairs_eth_btc") -> None:
        if beta_window < 2 or z_window < 2:
            raise ValueError("beta_window and z_window must be >= 2")
        self.name = name
        self.symbols = (leg_a, leg_b)
        self.params = {"beta_window": beta_window, "z_window": z_window, "z_entry": z_entry, "z_exit": z_exit}

    @staticmethod
    def hedge_ratio(la: pd.Series, lb: pd.Series, window: int) -> pd.Series:
        """Rolling OLS slope (with intercept) of la on lb over the trailing window, inclusive of t."""
        return la.rolling(window, min_periods=window).cov(lb) / lb.rolling(window, min_periods=window).var()

    def signals(self, bars: dict[str, pd.DataFrame], funding: dict[str, pd.Series]) -> pd.DataFrame:
        p = self.params
        a, b = self.symbols
        ca, cb = bars[a]["close"], bars[b]["close"]
        la, lb = np.log(ca), np.log(cb)
        beta = self.hedge_ratio(la, lb, p["beta_window"])
        spread = la - beta * lb
        roll = spread.rolling(p["z_window"], min_periods=p["z_window"])
        z = ((spread - roll.mean()) / roll.std()).to_numpy()
        ok = (ca.notna() & cb.notna()).to_numpy()
        out = _pairs_signals(z, beta.to_numpy(), ok, p["z_entry"], p["z_exit"])
        return pd.DataFrame(out, index=ca.index, columns=list(self.symbols))


for _tag, _leg in (("eth", "ETHUSDT"), ("sol", "SOLUSDT"), ("xrp", "XRPUSDT")):
    _name = f"s4_pairs_{_tag}_btc"
    register(_name, lambda _leg=_leg, _name=_name, **kw: PairsMeanReversion(_leg, "BTCUSDT", name=_name, **kw))
