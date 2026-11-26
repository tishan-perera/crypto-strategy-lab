"""Baseline strategies: buy-and-hold BTC and a daily moving-average cross on BTC."""
from __future__ import annotations

import numpy as np
import pandas as pd

from cryptobt.strategies.base import register

SYMBOL = "BTCUSDT"


class BuyHoldBTC:
    name = "buyhold_btc"
    symbols = (SYMBOL,)
    freq = "1D"
    sized = False
    pays_funding = False  # "buying and holding BTC" is spot: no perpetual funding

    def __init__(self) -> None:
        self.params: dict = {}

    def signals(self, bars: dict[str, pd.DataFrame], funding: dict[str, pd.Series]) -> pd.DataFrame:
        return pd.DataFrame({SYMBOL: 1.0}, index=bars[SYMBOL].index)


class MovingAverageBTC:
    name = "ma_btc"
    symbols = (SYMBOL,)
    freq = "1D"
    sized = True
    pays_funding = True  # a timed position, held as a perp like the strategies

    def __init__(self, fast: int = 50, slow: int = 200) -> None:
        if not 0 < fast < slow:
            raise ValueError("need 0 < fast < slow")
        self.params = {"fast": fast, "slow": slow}

    def signals(self, bars: dict[str, pd.DataFrame], funding: dict[str, pd.Series]) -> pd.DataFrame:
        close = bars[SYMBOL]["close"]
        fast = close.rolling(self.params["fast"]).mean()
        slow = close.rolling(self.params["slow"]).mean()
        sig = (fast > slow).astype(float).where(slow.notna(), np.nan)  # NaN until `slow` bars exist
        return sig.to_frame(SYMBOL)


register(BuyHoldBTC.name, BuyHoldBTC)
register(MovingAverageBTC.name, MovingAverageBTC)
