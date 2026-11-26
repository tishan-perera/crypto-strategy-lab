import numpy as np
import pandas as pd

from cryptobt.config import SYMBOLS
from cryptobt.strategies.baselines import BuyHoldBTC, MovingAverageBTC
from synthetic import make_bars, make_funding


def test_buyhold_weight_one():
    bars = make_bars(SYMBOLS, "1D", 50, seed=1)
    s = BuyHoldBTC()
    assert s.freq == "1D" and s.sized is False
    sig = s.signals(bars, make_funding(SYMBOLS, bars["BTCUSDT"].index, seed=1))
    assert list(sig.columns) == list(s.symbols)
    assert sig.index.equals(bars["BTCUSDT"].index)
    assert (sig["BTCUSDT"] == 1.0).all()
    assert sig.drop(columns="BTCUSDT").eq(0.0).all().all() if sig.shape[1] > 1 else True


def test_ma_signal_cross():
    idx = pd.date_range("2021-01-01", periods=12, freq="1D", tz="UTC")
    # falls for 6 days then rises: fast(2) crosses above slow(4) only after the turn
    close = np.array([10, 9, 8, 7, 6, 5, 6, 8, 10, 12, 14, 16], dtype=float)
    df = pd.DataFrame({"open": close, "high": close, "low": close, "close": close,
                       "volume": 1.0, "stale": False}, index=idx)
    s = MovingAverageBTC(fast=2, slow=4)
    assert s.sized is True and s.freq == "1D"
    sig = s.signals({"BTCUSDT": df}, {})["BTCUSDT"]
    assert sig.iloc[:3].isna().all()          # fewer than `slow` bars of history
    assert sig.iloc[3:6].eq(0.0).all()        # downtrend: fast < slow
    assert sig.iloc[-1] == 1.0                # uptrend: fast > slow
    assert set(sig.dropna().unique()) <= {0.0, 1.0}
