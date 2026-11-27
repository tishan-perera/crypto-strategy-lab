"""The 15-minute bot loop and `replay`: the code that would trade live, run on history.

Per bar t (``BotLoop.step`` = ``on_bar_open`` then ``on_bar_close``; steps 1-5 are the open
half, step 6 the close half):
  1. mark at bar t's open, then apply the funding due in bar t;
  2. on a new UTC day: reset the day's start equity, unlock, drop yesterday's leftovers, and
     if a new complete daily bar exists take today's target and mark every coin pending
     (if it does not yet, e.g. a live fetch failed, retry at each later bar that day);
  3. desired = all zeros if locked, else ``target_contracts(target, equity, opens)`` while
     coins are pending (contracts are otherwise held: one rebalance per day);
  4. skip a coin whose bar is stale or whose open is NaN (it stays pending);
  5. place the diff at bar t's open; an ``OrderRejected`` is counted and the coin stays pending;
  6. mark at bar t's close; if the day's return is <= -DAILY_LOSS_LIMIT, lock: the next bar
     flattens and the book stays flat until the next day's target.

``paused`` stops all orders except the lock flatten (day resets and targets still update;
pending coins wait for resume). ``request_flatten`` flattens at the next open, like the lock
path, then pauses. ``to_state``/``restore`` save and resume the loop as JSON-safe dicts.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from cryptobt.bot.contracts import spec_for, target_contracts
from cryptobt.bot.exchange import Exchange, Fill, OrderRejected, SimulatedExchange, _utc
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
        self.paused = False  # no orders except a loss-limit flatten; pending waits
        self.flatten_requested = False
        self.recorded_targets: Targets = {}  # day midnight -> the target set that day

    def _today_target(self) -> dict[str, float] | None:
        if self._targets is not None:
            got = self._targets.get(self._day)
            return None if got is None else dict(got)
        target, self._last_daily = _next_target(self.strategy, self.feed, self._last_daily)
        return target

    def _take_target(self, target: dict[str, float] | None) -> None:
        if target is None:
            return
        self.target = target
        self.pending = set(self.symbols)
        self._fresh = True
        self.intended_gross[self._day] = sum(abs(w) for w in target.values())
        self.recorded_targets[self._day] = dict(target)

    def request_flatten(self) -> None:
        """Flatten every coin at the next bar's open, then pause."""
        self.flatten_requested = True

    def resume(self) -> None:
        """Unpause. Unless locked by today's loss limit, re-arm today's target so the next
        open sizes to it from current equity; if locked, stay flat until the next day's."""
        self.paused = False
        if not self.locked and self._day is not None and self._day in self.recorded_targets:
            self.pending = set(self.symbols)
            self._fresh = True

    def step(self, t: pd.Timestamp) -> None:
        self.on_bar_open(t)
        self.on_bar_close(t)

    def on_bar_open(self, t: pd.Timestamp) -> None:
        """Steps 1-5 at bar t's open. Reads only ``open`` and ``stale`` of bar t (live, the
        close does not exist yet)."""
        feed, ex = self.feed, self.exchange
        feed.set_time(t)
        bar = feed.bar(t)
        opens = {s: float(r["open"]) for s, r in bar.items()}
        stale = {s: bool(r["stale"]) for s, r in bar.items()}
        ex.mark(opens)
        ex.apply_funding(feed.funding_due(t))
        equity = ex.equity()

        day_id = t.value // _DAY_NS
        if day_id != self._day_id:
            self._day_id, self._day = day_id, t.normalize()
            self._day_start = equity
            self.locked = False
            self.pending = set()
            self._take_target(self._today_target())
        elif (self._targets is None and not self.locked
              and self._day not in self.recorded_targets):
            # today's daily bar was missing at the day's first bar (live: a failed fetch);
            # take the target as soon as the feed has it. A replay's daily history is
            # complete at 00:00, so this never fires there.
            self._take_target(self._today_target())

        pos = ex.positions()
        rebalancing = False
        flattening = self.locked or self.flatten_requested
        if flattening:
            desired = dict.fromkeys(self.symbols, 0)
            act_on = [s for s in self.symbols if pos[s] != 0]
        elif self.paused:
            desired, act_on = {}, []  # pending waits for resume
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
            if stale[s] or not math.isfinite(px):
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

        if self.flatten_requested and all(n == 0 for n in ex.positions().values()):
            self.flatten_requested = False
            self.paused = True

        if rebalancing:
            held = ex.positions()
            px = {s: self._reb_px.get(s, opens[s]) for s in self.symbols if held[s]}
            gross = sum(abs(held[s]) * self._size[s] * p for s, p in px.items() if math.isfinite(p))
            self.actual_gross[self._day] = gross / self._reb_equity

    def on_bar_close(self, t: pd.Timestamp) -> None:
        """Step 6: mark at bar t's close, record ``equity_close``, check the loss limit."""
        ex = self.exchange
        bar = self.feed.bar(t)
        ex.mark({s: float(r["close"]) for s, r in bar.items()})
        self.equity_close = ex.equity()
        if not self.locked and self.equity_close / self._day_start - 1 <= -DAILY_LOSS_LIMIT:
            self.locked = True
            self.pending = set()
            self.loss_limit_days.append(self._day)

    # --- save / restore (JSON-safe: ISO timestamps, sorted lists, NaN as None) ---

    def to_state(self) -> dict:
        return {
            "symbols": list(self.symbols),
            "last_daily": _iso(self._last_daily),
            "day_id": self._day_id,
            "day": _iso(self._day),
            "day_start": _num(self._day_start),
            "locked": self.locked,
            "target": {c: _num(w) for c, w in self.target.items()},
            "pending": sorted(self.pending),
            "fresh": self._fresh,
            "paused": self.paused,
            "flatten_requested": self.flatten_requested,
            "reb_equity": _num(self._reb_equity),
            "reb_px": {s: _num(p) for s, p in self._reb_px.items()},
            "rejected_orders": self.rejected_orders,
            "untradable_days": self.untradable_days,
            "loss_limit_days": [_iso(d) for d in self.loss_limit_days],
            "intended_gross": {_iso(d): _num(v) for d, v in self.intended_gross.items()},
            "actual_gross": {_iso(d): _num(v) for d, v in self.actual_gross.items()},
            "recorded_targets": {_iso(d): {c: _num(x) for c, x in w.items()}
                                 for d, w in self.recorded_targets.items()},
            "equity_close": _num(self.equity_close),
        }

    def restore(self, state: dict) -> None:
        if list(state["symbols"]) != self.symbols:
            raise ValueError(f"saved symbols {state['symbols']} differ from feed symbols "
                             f"{self.symbols}")
        self._last_daily = _ts(state["last_daily"])
        self._day_id = state["day_id"]
        self._day = _ts(state["day"])
        self._day_start = _flt(state["day_start"])
        self.locked = bool(state["locked"])
        self.target = {s: _flt(w) for s, w in state["target"].items()}
        self.pending = set(state["pending"])
        self._fresh = bool(state["fresh"])
        self.paused = bool(state["paused"])
        self.flatten_requested = bool(state["flatten_requested"])
        self._reb_equity = _flt(state["reb_equity"])
        self._reb_px = {s: _flt(p) for s, p in state["reb_px"].items()}
        self.rejected_orders = int(state["rejected_orders"])
        self.untradable_days = int(state["untradable_days"])
        self.loss_limit_days = [_ts(d) for d in state["loss_limit_days"]]
        self.intended_gross = {_ts(d): _flt(v) for d, v in state["intended_gross"].items()}
        self.actual_gross = {_ts(d): _flt(v) for d, v in state["actual_gross"].items()}
        self.recorded_targets = {_ts(d): {s: _flt(w) for s, w in ws.items()}
                                 for d, ws in state["recorded_targets"].items()}
        self.equity_close = _flt(state["equity_close"])


def _iso(t: pd.Timestamp | None) -> str | None:
    return None if t is None else t.isoformat()


def _ts(iso: str | None) -> pd.Timestamp | None:
    return None if iso is None else _utc(iso)


def _num(x: float) -> float | None:
    return None if x is None or not math.isfinite(x) else float(x)


def _flt(x: float | None) -> float:
    return math.nan if x is None else float(x)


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
