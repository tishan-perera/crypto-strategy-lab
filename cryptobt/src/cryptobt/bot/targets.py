"""Live daily target weights: the strategy's own signal and sizing code on trailing data only."""
from __future__ import annotations

import pandas as pd

from cryptobt.pipeline import size_weights
from cryptobt.strategies.base import Strategy

TRAILING_DAYS = 400


def trailing_days_needed(strategy: Strategy) -> int:
    """Signal window + 30-day vol lookback + 1 for the trend ``diff``."""
    return int(strategy.params.get("window", 0)) + 31


def daily_target(
    strategy: Strategy,
    daily_bars: dict[str, pd.DataFrame],
    funding: dict[str, pd.Series],
) -> dict[str, float]:
    """Target weights for the last complete daily bar, from the last TRAILING_DAYS bars only."""
    need = trailing_days_needed(strategy)
    if TRAILING_DAYS < need:
        raise ValueError(f"TRAILING_DAYS={TRAILING_DAYS} is below the {need} days {strategy.name} needs")
    zeros = {s: 0.0 for s in strategy.symbols}
    if not daily_bars or any(s not in daily_bars or daily_bars[s].empty for s in strategy.symbols):
        return zeros
    bars = {s: df.iloc[-TRAILING_DAYS:] for s, df in daily_bars.items()}
    day_end = bars[strategy.symbols[0]].index[-1] + pd.Timedelta(days=1)
    fund = {s: r[r.index <= day_end] for s, r in funding.items()}
    sig = strategy.signals(bars, fund).reindex(columns=list(strategy.symbols))
    row = size_weights(strategy, sig, bars).iloc[-1]
    return {s: (0.0 if pd.isna(row[s]) else float(row[s])) for s in strategy.symbols}
