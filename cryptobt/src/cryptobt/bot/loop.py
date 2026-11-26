"""The 15-minute bot loop and `replay`: the code that would trade live, run on history.

Per bar t (``BotLoop.step``):
  1. mark at bar t's open, then apply the funding due in bar t;
  2. on a new UTC day: reset the day's start equity, unlock, drop yesterday's leftovers, and
     if a new complete daily bar exists take today's target and mark every coin pending;
  3. desired = all zeros if locked, else ``target_contracts(target, equity, opens)`` while
     coins are pending (contracts are otherwise held: one rebalance per day);
  4. skip a coin whose bar is stale or whose open is NaN (it stays pending);
  5. place the diff at bar t's open; an ``OrderRejected`` is counted and the coin stays pending;
  6. mark at bar t's close; if the day's return is <= -DAILY_LOSS_LIMIT, lock: the next bar
     flattens and the book stays flat until the next day's target.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from cryptobt.bot.contracts import spec_for, target_contracts
from cryptobt.bot.exchange import Exchange, Fill, OrderRejected, SimulatedExchange
from cryptobt.bot.feed import ReplayFeed
from cryptobt.bot.targets import daily_target
from cryptobt.config import DAILY_LOSS_LIMIT, GROSS_CAP

_DAY_NS = 86_400 * 10**9

Targets = dict[pd.Timestamp, dict[str, float]]


@dataclass
class ReplayResult:
    equity: pd.Series  # close-mark equity at every 15-minute bar, dollars
    daily_returns: pd.Series  # UTC-day close-to-close; the first day against starting capital
    fills: list[Fill]
    fees_paid: float
    funding_paid: float
    contracts: pd.DataFrame  # contracts held after each bar's orders
    intended_gross: pd.Series  # per target day: sum |target weight|
    actual_gross: pd.Series  # per target day: sum |contracts x size x price at fill| / equity
    untradable_days: int  # non-zero target weight but 0 contracts in every coin
    loss_limit_days: int
    rejected_orders: int


def _next_target(strategy, feed: ReplayFeed, last_daily: pd.Timestamp | None):
    """(target, last_daily): the target if a daily bar newer than ``last_daily`` is complete."""
    daily = feed.daily_history()
    first = daily[feed.symbols[0]]
    if first.empty or (last_daily is not None and first.index[-1] <= last_daily):
        return None, last_daily
    return daily_target(strategy, daily, feed.daily_funding()), first.index[-1]


class BotLoop:
    def __init__(self, strategy, feed: ReplayFeed, exchange: Exchange,
                 targets: Targets | None = None):
        self.strategy = strategy
        self.feed = feed
        self.exchange = exchange
        self.symbols = list(feed.symbols)
        self._size = {s: spec_for(s).size for s in self.symbols}
        self._targets = targets
        self._last_daily: pd.Timestamp | None = None
        self._day_id: int | None = None
        self._day: pd.Timestamp | None = None
        self._day_start = math.nan
        self.locked = False
        self.target: dict[str, float] = {}
        self.pending: set[str] = set()
        self._fresh = False  # today's target has not been sized yet
        self._reb_equity = math.nan
        self._reb_px: dict[str, float] = {}
        self.rejected_orders = 0
        self.untradable_days = 0
        self.loss_limit_days: list[pd.Timestamp] = []
        self.intended_gross: dict[pd.Timestamp, float] = {}
        self.actual_gross: dict[pd.Timestamp, float] = {}
        self.equity_close = math.nan

    def _today_target(self) -> dict[str, float] | None:
        if self._targets is not None:
            got = self._targets.get(self._day)
            return None if got is None else dict(got)
        target, self._last_daily = _next_target(self.strategy, self.feed, self._last_daily)
        return target

    def step(self, t: pd.Timestamp) -> None:
        feed, ex = self.feed, self.exchange
        feed.set_time(t)
        bar = feed.bar(t)
        opens = {s: float(r["open"]) for s, r in bar.items()}
        ex.mark(opens)
        ex.apply_funding(feed.funding_due(t))
        equity = ex.equity()

        day_id = t.value // _DAY_NS
        if day_id != self._day_id:
            self._day_id, self._day = day_id, t.normalize()
            self._day_start = equity
            self.locked = False
            self.pending = set()
            target = self._today_target()
            if target is not None:
                self.target = target
                self.pending = set(self.symbols)
                self._fresh = True
                self.intended_gross[self._day] = sum(abs(w) for w in target.values())

        pos = ex.positions()
        rebalancing = False
        if self.locked:
            desired = dict.fromkeys(self.symbols, 0)
            act_on = [s for s in self.symbols if pos[s] != 0]
        elif self.pending:
            rebalancing = True
            desired = target_contracts(self.target, equity, opens, GROSS_CAP)
            if self._fresh:
                self._fresh = False
                self._reb_equity, self._reb_px = equity, {}
                if (any(w != 0 for w in self.target.values())
                        and all(desired.get(s, 0) == 0 for s in self.symbols)):
                    self.untradable_days += 1
            act_on = [s for s in self.symbols if s in self.pending]
        else:
            desired, act_on = {}, []

        for s in act_on:
            px = opens[s]
            if bool(bar[s]["stale"]) or not math.isfinite(px):
                continue  # stays pending; retried on the next bar
            diff = int(desired.get(s, 0)) - pos[s]
            if diff:
                try:
                    ex.place_market_order(t, s, diff, px)
                except OrderRejected:
                    self.rejected_orders += 1
                    continue
            if rebalancing:
                self.pending.discard(s)
                self._reb_px[s] = px

        if rebalancing:
            held = ex.positions()
            px = {s: self._reb_px.get(s, opens[s]) for s in self.symbols if held[s]}
            gross = sum(abs(held[s]) * self._size[s] * p for s, p in px.items() if math.isfinite(p))
            self.actual_gross[self._day] = gross / self._reb_equity

        ex.mark({s: float(r["close"]) for s, r in bar.items()})
        self.equity_close = ex.equity()
        if not self.locked and self.equity_close / self._day_start - 1 <= -DAILY_LOSS_LIMIT:
            self.locked = True
            self.pending = set()
            self.loss_limit_days.append(self._day)


def _period(index: pd.DatetimeIndex, start: pd.Timestamp,
            end_exclusive: pd.Timestamp | None) -> pd.DatetimeIndex:
    mask = index >= start
    if end_exclusive is not None:
        mask &= index < end_exclusive
    return index[mask]


def _day_series(d: dict[pd.Timestamp, float], name: str) -> pd.Series:
    return pd.Series(d, dtype=float, name=name).sort_index()


def replay(strategy, bars15: dict[str, pd.DataFrame], funding: dict[str, pd.Series],
           capital: float, start: pd.Timestamp, end_exclusive: pd.Timestamp | None,
           targets: Targets | None = None, exchange_factory=SimulatedExchange) -> ReplayResult:
    """Step the bot over the 15-minute bars in [start, end_exclusive).

    The feed holds all of ``bars15``, so daily history before ``start`` warms the strategy
    up. ``targets`` (day -> weights, keyed by the UTC midnight they are acted on, e.g. from
    ``record_targets``) replaces the strategy's own daily targets.
    """
    feed = ReplayFeed(bars15, funding)
    ex = exchange_factory(capital, feed.symbols)
    bot = BotLoop(strategy, feed, ex, targets=targets)
    steps = _period(feed.index, start, end_exclusive)
    eq = np.empty(len(steps))
    held = np.zeros((len(steps), len(bot.symbols)), dtype=np.int64)
    for i, t in enumerate(steps):
        bot.step(t)
        eq[i] = bot.equity_close
        pos = ex.positions()
        held[i] = [pos[s] for s in bot.symbols]

    equity = pd.Series(eq, index=steps, name="equity")
    day_close = equity.groupby(steps.normalize()).last()
    prev = day_close.shift(1)
    if len(prev):
        prev.iloc[0] = capital
    return ReplayResult(
        equity=equity,
        daily_returns=(day_close / prev - 1.0).rename("daily_returns"),
        fills=list(getattr(ex, "fills", [])),
        fees_paid=float(getattr(ex, "fees_paid", 0.0)),
        funding_paid=float(getattr(ex, "funding_paid", 0.0)),
        contracts=pd.DataFrame(held, index=steps, columns=bot.symbols),
        intended_gross=_day_series(bot.intended_gross, "intended_gross"),
        actual_gross=_day_series(bot.actual_gross, "actual_gross"),
        untradable_days=bot.untradable_days,
        loss_limit_days=len(bot.loss_limit_days),
        rejected_orders=bot.rejected_orders,
    )


def record_targets(strategy, bars15: dict[str, pd.DataFrame], funding: dict[str, pd.Series],
                   start: pd.Timestamp, end_exclusive: pd.Timestamp | None) -> Targets:
    """The daily targets ``replay`` would compute over [start, end_exclusive), keyed by the
    UTC midnight they are acted on. They do not depend on capital, so a sweep reuses them."""
    feed = ReplayFeed(bars15, funding)
    steps = _period(feed.index, start, end_exclusive)
    days = steps.normalize()
    first_of_day = np.ones(len(steps), dtype=bool)
    first_of_day[1:] = days[1:] != days[:-1]
    out: Targets = {}
    last_daily = None
    for t in steps[first_of_day]:
        feed.set_time(t)
        target, last_daily = _next_target(strategy, feed, last_daily)
        if target is not None:
            out[t.normalize()] = target
    return out
