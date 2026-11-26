"""Every registered strategy must not use data from after the decision bar.

Prices after bar T are multiplied by 1.5, and so is funding stamped at or after T's close;
signals at index <= T must not change. Each strategy task registers its strategy, so this
test picks it up automatically (built with ``TEST_KWARGS`` e.g. ``fast=True`` for ML).
"""
import numpy as np
import pandas as pd
import pytest

import cryptobt.strategies  # noqa: F401  (fills the registry)
from cryptobt.config import SYMBOLS
from cryptobt.strategies.base import REGISTRY, TEST_KWARGS
from synthetic import make_bars, make_funding

DAYS = {"1D": 800, "1h": 800, "15min": 120}  # 15min shortened for runtime
BARS_PER_DAY = {"1D": 1, "1h": 24, "15min": 96}
PRICE_COLS = ["open", "high", "low", "close"]


def _build(name):
    return REGISTRY[name](**TEST_KWARGS.get(name, {}))


@pytest.mark.parametrize("name", sorted(REGISTRY))
def test_no_lookahead(name):
    strat = _build(name)
    n = DAYS[strat.freq] * BARS_PER_DAY[strat.freq]
    bars = make_bars(SYMBOLS, strat.freq, n, seed=7)
    index = bars[SYMBOLS[0]].index
    funding = make_funding(SYMBOLS, index, seed=7)

    t = index[int(n * 0.75)]
    t_close = t + pd.Timedelta(strat.freq)  # funding stamped before T's close is legitimately known
    bars2 = {}
    for s, df in bars.items():
        df = df.copy()
        df.loc[df.index > t, PRICE_COLS] *= 1.5
        bars2[s] = df
    funding2 = {s: f.where(f.index < t_close, f * 1.5) for s, f in funding.items()}

    sig = strat.signals(bars, funding)
    sig2 = strat.signals(bars2, funding2)

    # output contract
    assert list(sig.columns) == list(strat.symbols)
    assert sig.index.equals(index)
    vals = sig.to_numpy(dtype=float)
    assert np.all(np.isnan(vals) | ((vals >= -1) & (vals <= 1)))

    # no look-ahead
    pd.testing.assert_frame_equal(sig.loc[:t], sig2.loc[:t])
