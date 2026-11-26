import pandas as pd

from cryptobt import config as c


def ts(s):
    return pd.Timestamp(s, tz="UTC")


def test_symbols():
    assert c.SYMBOLS == ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT")


def test_periods_exact():
    assert (c.DEV.start, c.DEV.end) == (ts("2021-01-01"), ts("2023-12-31"))
    assert (c.VALIDATION.start, c.VALIDATION.end) == (ts("2024-01-01"), ts("2024-12-31"))
    assert c.HOLDOUT.start == ts("2025-01-01")
    assert c.HOLDOUT.end is None


def test_periods_ordered_and_disjoint():
    assert c.DEV.end < c.VALIDATION.start
    assert c.VALIDATION.end < c.HOLDOUT.start


def test_regimes_exact_contiguous_and_cover_dev_and_validation():
    r = c.REGIMES
    assert [p.name for p in r] == ["Bull", "Bear", "Recovery/chop"]
    assert (r[0].start, r[0].end) == (ts("2021-01-01"), ts("2021-11-30"))
    assert (r[1].start, r[1].end) == (ts("2021-12-01"), ts("2022-12-31"))
    assert (r[2].start, r[2].end) == (ts("2023-01-01"), ts("2024-12-31"))
    for a, b in zip(r, r[1:]):
        assert b.start - a.end == pd.Timedelta(days=1)
    assert r[0].start == c.DEV.start
    assert r[-1].end == c.VALIDATION.end


def test_risk_constants():
    assert c.TARGET_VOL == 0.15
    assert c.GROSS_CAP == 2.0
    assert c.DAILY_LOSS_LIMIT == 0.03
    assert c.MAX_DRAWDOWN_LIMIT == 0.20
    assert c.COST_STRESS_MULTIPLIER == 2.0


def test_fees_placeholder():
    assert c.PLACEHOLDER_FEES is True
    assert (c.TAKER_FEE_BPS, c.MAKER_FEE_BPS, c.SLIPPAGE_BPS) == (6.0, 2.0, 3.0)


def test_bars_per_year():
    assert c.BARS_PER_YEAR == {"15min": 365 * 96, "1h": 365 * 24, "1D": 365}
