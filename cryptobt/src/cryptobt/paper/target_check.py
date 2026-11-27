"""An independent check of the bot's daily target.

The replay comparison re-runs the bot's own recorded targets on its own stored bars, so it can't
see a wrong target. This module re-fetches the daily candles from Coinbase afresh, an hour after
the target was set (when the previous day's candle is final), recomputes the weights the research
way (``strategy.signals`` over the whole fetched history, then ``pipeline.size_weights``) and
compares them with what the bot recorded. It catches partial or missing daily candles in the live
feed and trailing-window bugs in ``bot.targets.daily_target``.
"""
from __future__ import annotations

import math

import pandas as pd

from cryptobt.paper.feed import PRIME_DAYS, _as_daily

DAY = pd.Timedelta(days=1)
CHECK_DELAY = pd.Timedelta(hours=1)  # wait for the previous day's candle to be final
WEIGHT_TOLERANCE = 0.01  # alert above 1 point of equity, or on any sign difference


def recompute(strategy, client, products: dict[str, str], day: pd.Timestamp) -> dict[str, float]:
    """The target for ``day`` (acting on the daily bars up to day - 1) from a fresh fetch."""
    from cryptobt.pipeline import size_weights  # heavy import

    start = day - (PRIME_DAYS + 1) * DAY
    bars = {}
    for s in strategy.symbols:
        got = client.candles(products[s], "ONE_DAY", start, day)
        bars[s] = _as_daily(got[got.index + DAY <= day])
    if any(df.empty for df in bars.values()):
        raise ValueError("Coinbase returned no daily candles for the check")
    empty = {s: pd.Series(dtype="float64", index=pd.DatetimeIndex([], tz="UTC"))
             for s in strategy.symbols}
    sig = strategy.signals(bars, empty).reindex(columns=list(strategy.symbols))
    row = size_weights(strategy, sig, bars).iloc[-1]
    return {s: (0.0 if pd.isna(row[s]) else float(row[s])) for s in strategy.symbols}


def compare(recorded: dict[str, float], fresh: dict[str, float],
            tol: float = WEIGHT_TOLERANCE) -> dict:
    """{ok, max_abs_diff, sign_flip, recorded, fresh}."""
    diffs, flip = [], False
    for s in sorted(set(recorded) | set(fresh)):
        a, b = float(recorded.get(s, 0.0)), float(fresh.get(s, 0.0))
        if not (math.isfinite(a) and math.isfinite(b)):
            diffs.append(math.inf)
            continue
        diffs.append(abs(a - b))
        if (a > 0 and b < 0) or (a < 0 and b > 0):
            flip = True
    worst = max(diffs) if diffs else 0.0
    return {"ok": bool(not flip and worst <= tol),
            "max_abs_diff": worst if math.isfinite(worst) else None,
            "sign_flip": flip, "recorded": dict(recorded), "fresh": dict(fresh)}
