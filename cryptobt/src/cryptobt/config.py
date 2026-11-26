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
PLACEHOLDER_FEES = True
TAKER_FEE_BPS = 6.0  # replace with Coinbase US futures published schedule before freeze
MAKER_FEE_BPS = 2.0  # replace with Coinbase US futures published schedule before freeze
SLIPPAGE_BPS = 3.0  # replace with Coinbase US futures published schedule before freeze
COST_STRESS_MULTIPLIER = 2.0

# Bars in a 24/7 365-day year
BARS_PER_YEAR: dict[str, float] = {
    "15min": 365 * 96,
    "1h": 365 * 24,
    "1D": 365,
}
