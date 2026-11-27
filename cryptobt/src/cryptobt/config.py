"""Global constants for the backtest harness. All timestamps are UTC."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class Period:
    """A named date range. `end=None` means "latest data"; otherwise `end` is the
    inclusive last day (00:00 UTC of that day, covering the whole day)."""

    name: str
    start: pd.Timestamp
    end: pd.Timestamp | None

    @property
    def end_exclusive(self) -> pd.Timestamp | None:
        """First instant after the period (end day + 1 day); None if open-ended."""
        return None if self.end is None else self.end + pd.Timedelta(days=1)


def _ts(s: str) -> pd.Timestamp:
    return pd.Timestamp(s, tz="UTC")


SYMBOLS: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT")

DEV = Period("development", _ts("2021-01-01"), _ts("2023-12-31"))
VALIDATION = Period("validation", _ts("2024-01-01"), _ts("2024-12-31"))
HOLDOUT = Period("holdout", _ts("2025-01-01"), None)

REGIMES: tuple[Period, ...] = (
    Period("Bull", _ts("2021-01-01"), _ts("2021-11-30")),
    Period("Bear", _ts("2021-12-01"), _ts("2022-12-31")),
    Period("Recovery/chop", _ts("2023-01-01"), _ts("2024-12-31")),
)

# Risk parameters
TARGET_VOL = 0.15
GROSS_CAP = 2.0
DAILY_LOSS_LIMIT = 0.03
MAX_DRAWDOWN_LIMIT = 0.20

# Costs (basis points). The freeze step refuses to run while PLACEHOLDER_FEES is True.
# Coinbase Financial Markets perpetual-style futures, as researched 2026-11-26: commission
# 0.02% of notional with a $0.15 minimum per contract per side, plus a $0.10 exchange fee
# per contract per side (assumed itemized; the conservative reading). The maker scenario
# assumes zero commission rate but keeps the minimum and exchange fee.
PLACEHOLDER_FEES = False
COMMISSION_BPS = 2.0
MAKER_COMMISSION_BPS = 0.0
COMMISSION_MIN_USD = 0.15
EXCHANGE_FEE_USD = 0.10

# symbol -> (nano contract size in coins, reference price in USD). Sizes from Coinbase's
# contract specifications page; reference prices are the Binance daily closes of
# 2026-10-31, the latest cached data. Fees are fixed bps from these, i.e. the cost of
# trading live today, not the historical cost when prices were different.
COINBASE_CONTRACTS: dict[str, tuple[float, float]] = {
    "BTCUSDT": (0.01, 77522.6),
    "ETHUSDT": (0.1, 2254.54),
    "SOLUSDT": (5.0, 95.44),
    "XRPUSDT": (500.0, 1.2514),
}

# Price tick per contract (per contract specs; verify before live).
COINBASE_TICKS: dict[str, float] = {
    "BTCUSDT": 5.0, "ETHUSDT": 0.5, "SOLUSDT": 0.01, "XRPUSDT": 0.0001,
}

# Stage 3 replay (simulated Coinbase exchange + bot loop)
VENUE_LEVERAGE_CAP = 10.0
REPLAY_CAPITAL = 500.0
CAPITAL_GRID = (500, 1000, 2000, 3000, 5000, 7500, 10000, 20000, 50000, 100000)
REFERENCE_CAPITAL = 1_000_000.0
TRACK_MIN_CORR = 0.95
TRACK_MAX_ANN_DIFF = 0.03


def fee_bps_per_contract(notional_usd: float, commission_bps: float,
                         min_usd: float, exchange_usd: float) -> float:
    """Cost of one contract, one side, in bps of its notional."""
    if not notional_usd > 0:
        raise ValueError(f"contract notional must be positive, got {notional_usd}")
    fee = max(notional_usd * commission_bps / 1e4, min_usd) + exchange_usd
    return fee / notional_usd * 1e4


def _per_coin_bps(commission_bps: float) -> dict[str, float]:
    return {s: fee_bps_per_contract(size * px, commission_bps, COMMISSION_MIN_USD, EXCHANGE_FEE_USD)
            for s, (size, px) in COINBASE_CONTRACTS.items()}


TAKER_FEE_BPS: dict[str, float] = _per_coin_bps(COMMISSION_BPS)
MAKER_FEE_BPS: dict[str, float] = _per_coin_bps(MAKER_COMMISSION_BPS)
SLIPPAGE_BPS = 3.0
COST_STRESS_MULTIPLIER = 2.0

# Bars in a 24/7 365-day year
BARS_PER_YEAR: dict[str, float] = {
    "15min": 365 * 96,
    "1h": 365 * 24,
    "1D": 365,
}

# Paper trading
PAPER_CAPITAL = 5000.0
PAPER_PRODUCTS = {"BTCUSDT": "BIP-20DEC30-CDE", "ETHUSDT": "ETP-20DEC30-CDE"}
DASHBOARD_PORT = 8791
STALE_BARS = 2
STALE_ALERT_MINUTES = 60
OPEN_RETRY_SECONDS = 60
# A bar's open is never filled at once it is more than this old (runner and feed share it)
LATE_OPEN_SECONDS = 120
# At an hourly funding settlement, how long to re-poll until Coinbase reports it (it rolls a few
# seconds after the hour), so it is charged on the book held at the settlement. Kept well
# inside LATE_OPEN_SECONDS - OPEN_RETRY_SECONDS.
FUNDING_ROLL_SECONDS = 30
COMMAND_POLL_SECONDS = 5
REPLAY_GAP_ALERT = 0.02
