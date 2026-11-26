"""Sequential bar-by-bar backtest engine with next-open fills.

Timing: ``target_weights`` row t is decided at the close of bar t and filled at the
open of bar t+1, so the position held during bar t is the row t-1 target (bar 0 holds
nothing). Holding from open t to open t+1 earns ``open[t+1] / open[t] - 1``.

All per-bar figures (returns, turnover, costs, funding) are fractions of equity at the
start of the bar. Costs and funding are positive when paid.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

from cryptobt.config import DAILY_LOSS_LIMIT
from cryptobt.data.load import align_funding


@dataclass(frozen=True)
class CostModel:
    """Taker fee is one bps figure for every coin, or a per-coin mapping."""

    taker_bps: float | Mapping[str, float]
    slippage_bps: float
    multiplier: float = 1.0

    @property
    def rate(self) -> float:
        """Cost per unit of traded notional (fraction of equity); flat fees only."""
        if isinstance(self.taker_bps, Mapping):
            raise TypeError("per-coin fees: use rates(symbols)")
        return (self.taker_bps + self.slippage_bps) * self.multiplier / 1e4

    def rates(self, symbols: Sequence[str]) -> np.ndarray:
        """Cost per unit of traded notional for each symbol, in order."""
        if not isinstance(self.taker_bps, Mapping):
            return np.full(len(symbols), self.rate)
        missing = [s for s in symbols if s not in self.taker_bps]
        if missing:
            raise ValueError(f"no taker fee for symbols: {missing}")
        fees = np.array([float(self.taker_bps[s]) for s in symbols])
        return (fees + self.slippage_bps) * self.multiplier / 1e4


@dataclass
class BacktestResult:
    returns: pd.Series  # per-bar net return
    equity: pd.Series  # (1 + returns).cumprod(), implicit start 1.0
    weights: pd.DataFrame  # weights actually held during each bar
    turnover: pd.Series  # sum |trade| at the bar's open
    costs: pd.Series  # trading costs paid
    funding: pd.Series  # funding paid (negative = received)
    freq: str


def _utc_day_ids(index: pd.DatetimeIndex) -> np.ndarray:
    idx = index.tz_localize("UTC") if index.tz is None else index.tz_convert("UTC")
    return idx.normalize().asi8


def run_backtest(
    target_weights: pd.DataFrame,
    bars: dict[str, pd.DataFrame],
    funding: dict[str, pd.Series],
    costs: CostModel,
    freq: str,
    daily_loss_limit: float = DAILY_LOSS_LIMIT,
) -> BacktestResult:
    """Run the engine over ``target_weights`` (index = bar open times, columns = symbols).

    Rules per bar t, in priority order: desired = target[t-1] (NaN -> 0); a stale coin
    keeps its held weight; a coin with a NaN open is forced to 0; if the UTC day is
    locked by the daily loss limit, everything goes to 0. Trading cost is
    sum over coins of |desired - held| * that coin's rate. A long pays funding when the rate is positive.
    When the day's compounded return reaches -daily_loss_limit, the book is flattened
    from the next bar (that flatten cost is charged then) until the next UTC midnight.
    """
    index = target_weights.index
    symbols = list(target_weights.columns)
    missing = [s for s in symbols if s not in bars]
    if missing:
        raise ValueError(f"no bars for symbols: {missing}")
    for s in symbols:
        if not bars[s].index.equals(index):
            raise ValueError(f"bars index for {s} does not match target_weights index")

    n, k = len(index), len(symbols)
    tw = np.nan_to_num(target_weights.to_numpy(dtype=float), nan=0.0, posinf=0.0, neginf=0.0)
    opens = np.column_stack([bars[s]["open"].to_numpy(dtype=float) for s in symbols]) if k else np.empty((n, 0))
    stale = np.column_stack([bars[s]["stale"].to_numpy(dtype=bool) for s in symbols]) if k else np.empty((n, 0), bool)
    empty = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
    fund = (np.column_stack([align_funding(funding.get(s, empty), index).to_numpy(dtype=float) for s in symbols])
            if k else np.empty((n, 0)))
    fund = np.nan_to_num(fund, nan=0.0)

    no_price = ~np.isfinite(opens)
    r_open = np.zeros((n, k))
    if n > 1:
        with np.errstate(divide="ignore", invalid="ignore"):
            r_open[:-1] = opens[1:] / opens[:-1] - 1.0
    r_open[~np.isfinite(r_open)] = 0.0
    r_open[no_price] = 0.0

    day = _utc_day_ids(index)
    rate = costs.rates(symbols)

    held_out = np.zeros((n, k))
    ret_out = np.zeros(n)
    turn_out = np.zeros(n)
    cost_out = np.zeros(n)
    fund_out = np.zeros(n)

    held = np.zeros(k)
    zeros = np.zeros(k)
    day_ret = 0.0
    locked = False
    for t in range(1, n):  # bar 0 holds nothing
        if day[t] != day[t - 1]:
            day_ret = 0.0
            locked = False
        if locked:
            desired = zeros
        else:
            desired = np.where(stale[t], held, tw[t - 1])
            desired = np.where(no_price[t], 0.0, desired)
        turnover = np.abs(desired - held).sum()
        cost = (np.abs(desired - held) * rate).sum()
        held = desired
        paid_funding = (held * fund[t]).sum()
        pnl = (held * r_open[t]).sum() - cost - paid_funding

        held_out[t] = held
        ret_out[t] = pnl
        turn_out[t] = turnover
        cost_out[t] = cost
        fund_out[t] = paid_funding

        day_ret = (1.0 + day_ret) * (1.0 + pnl) - 1.0
        if day_ret <= -daily_loss_limit:
            locked = True

    returns = pd.Series(ret_out, index=index, name="returns")
    return BacktestResult(
        returns=returns,
        equity=(1.0 + returns).cumprod().rename("equity"),
        weights=pd.DataFrame(held_out, index=index, columns=symbols),
        turnover=pd.Series(turn_out, index=index, name="turnover"),
        costs=pd.Series(cost_out, index=index, name="costs"),
        funding=pd.Series(fund_out, index=index, name="funding"),
        freq=freq,
    )
