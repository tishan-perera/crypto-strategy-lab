import pytest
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


def test_coinbase_fee_inputs():
    assert c.PLACEHOLDER_FEES is False
    assert c.SLIPPAGE_BPS == 3.0
    assert (c.COMMISSION_BPS, c.MAKER_COMMISSION_BPS) == (2.0, 0.0)
    assert (c.COMMISSION_MIN_USD, c.EXCHANGE_FEE_USD) == (0.15, 0.10)
    assert {s: spec[0] for s, spec in c.COINBASE_CONTRACTS.items()} == {
        "BTCUSDT": 0.01, "ETHUSDT": 0.1, "SOLUSDT": 5.0, "XRPUSDT": 500.0}
    assert set(c.COINBASE_CONTRACTS) == set(c.SYMBOLS)


def test_fee_bps_per_contract_minimum_and_rate():
    # $775 notional: 2 bps = $0.155 beats the $0.15 minimum, plus $0.10 exchange fee
    assert c.fee_bps_per_contract(775.0, 2.0, 0.15, 0.10) == pytest.approx(0.255 / 775.0 * 1e4)
    # $225 notional: the $0.15 minimum applies
    assert c.fee_bps_per_contract(225.0, 2.0, 0.15, 0.10) == pytest.approx(0.25 / 225.0 * 1e4)
    with pytest.raises(ValueError):
        c.fee_bps_per_contract(0.0, 2.0, 0.15, 0.10)


def test_per_coin_fees_from_reference_prices():
    assert set(c.TAKER_FEE_BPS) == set(c.SYMBOLS) == set(c.MAKER_FEE_BPS)
    assert c.TAKER_FEE_BPS["BTCUSDT"] == pytest.approx(3.29, abs=0.01)
    assert c.TAKER_FEE_BPS["ETHUSDT"] == pytest.approx(11.09, abs=0.01)
    assert c.TAKER_FEE_BPS["SOLUSDT"] == pytest.approx(5.24, abs=0.01)
    assert c.TAKER_FEE_BPS["XRPUSDT"] == pytest.approx(4.00, abs=0.01)
    for s in c.SYMBOLS:
        assert c.MAKER_FEE_BPS[s] <= c.TAKER_FEE_BPS[s]


def test_bars_per_year():
    assert c.BARS_PER_YEAR == {"15min": 365 * 96, "1h": 365 * 24, "1D": 365}


def test_bot_replay_constants():
    assert c.COINBASE_TICKS == {"BTCUSDT": 5.0, "ETHUSDT": 0.5, "SOLUSDT": 0.01, "XRPUSDT": 0.0001}
    assert set(c.COINBASE_TICKS) == set(c.SYMBOLS)
    assert c.VENUE_LEVERAGE_CAP == 10.0
    assert c.REPLAY_CAPITAL == 500.0
    assert c.CAPITAL_GRID == (500, 1000, 2000, 3000, 5000, 7500, 10000, 20000, 50000, 100000)
    assert c.REFERENCE_CAPITAL == 1_000_000.0
    assert c.TRACK_MIN_CORR == 0.95
    assert c.TRACK_MAX_ANN_DIFF == 0.03


def test_paper_constants():
    assert c.PAPER_CAPITAL == 5000.0
    assert c.PAPER_PRODUCTS == {"BTCUSDT": "BIP-20DEC30-CDE", "ETHUSDT": "ETP-20DEC30-CDE"}
    assert c.DASHBOARD_PORT == 8791
    assert c.STALE_BARS == 2
    assert c.STALE_ALERT_MINUTES == 60
    assert c.OPEN_RETRY_SECONDS == 60
    assert c.COMMAND_POLL_SECONDS == 5
    assert c.REPLAY_GAP_ALERT == 0.02
