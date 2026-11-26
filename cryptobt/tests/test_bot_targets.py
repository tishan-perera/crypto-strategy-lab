import pytest

from cryptobt.bot.targets import TRAILING_DAYS, daily_target, trailing_days_needed
from cryptobt.pipeline import size_weights
from cryptobt.strategies.hp_trend import HPTrend
from tests.synthetic import make_bars

SYMS = ["BTCUSDT", "ETHUSDT"]


def test_live_target_equals_harness_weights():
    s = HPTrend(lamb=1e5, window=60)
    bars = make_bars(SYMS, "1D", 600)
    harness = size_weights(s, s.signals(bars, {}), bars)
    for d in range(200, 600):
        trunc = {k: v.iloc[: d + 1] for k, v in bars.items()}
        live = daily_target(s, trunc, {})
        for sym in SYMS:
            assert live[sym] == pytest.approx(harness[sym].iloc[d], abs=1e-12)


def test_target_zero_before_warmup():
    s = HPTrend(lamb=1e5, window=60)
    # The first trend needs `window` closes and its diff one more, so < window + 1 bars is all zeros.
    # (window + 31 is the safe trailing length, not the first non-zero day: see the report.)
    bars = make_bars(SYMS, "1D", s.params["window"])
    assert daily_target(s, bars, {}) == {"BTCUSDT": 0.0, "ETHUSDT": 0.0}
    assert daily_target(s, make_bars(SYMS, "1D", 30), {}) == {"BTCUSDT": 0.0, "ETHUSDT": 0.0}


def test_empty_bars_give_zeros():
    s = HPTrend(lamb=1e5, window=60)
    assert daily_target(s, {}, {}) == {"BTCUSDT": 0.0, "ETHUSDT": 0.0}


def test_trailing_too_short_raises():
    s = HPTrend(window=380)
    assert trailing_days_needed(s) == 411 > TRAILING_DAYS
    with pytest.raises(ValueError):
        daily_target(s, make_bars(SYMS, "1D", 50), {})
