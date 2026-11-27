"""The always-on paper runner: the reviewed ``BotLoop`` on live Coinbase bars, by wall clock.

No market-data calls happen here: prices come through the injected ``LiveFeed``, files through
``PaperStore``, and time through the injected ``clock`` and ``sleep``.

At each 15-minute UTC boundary b the runner closes the bar it opened before (``close_bar`` then
``on_bar_close``), then opens b (``wait_open`` then ``on_bar_open``), saving state and writing
the dashboard snapshot after each half. Between boundaries it polls the command inbox.

Honesty rules:
  - Missed bars (Mac asleep, process down) are logged as ``downtime`` and never replayed: the
    loop is not called for them. A bar opened before the gap is closed with its final candle.
  - A bar whose open is more than ``LATE_OPEN_SECONDS`` old is never filled at. At the cycle
    start the runner then waits for the next boundary and counts the bar as missed. The
    blocking prep (daily refresh, funding) runs before the open is polled, ``wait_open``
    rejects a candle that arrives past the deadline, and the runner re-checks after
    ``wait_open``: a late open leaves the bar stale (no orders, stored stale).
  - With stale data (latest closed candle more than ``STALE_BARS`` old) the open half runs
    with the loop temporarily paused: no orders, except a loss-limit or requested flatten.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pandas as pd

from cryptobt.bot.contracts import spec_for
from cryptobt.bot.exchange import SimulatedExchange
from cryptobt.bot.loop import BotLoop
from cryptobt.config import (
    COMMAND_POLL_SECONDS,
    DAILY_LOSS_LIMIT,
    LATE_OPEN_SECONDS,
    PAPER_CAPITAL,
    PAPER_PRODUCTS,
    STALE_ALERT_MINUTES,
    STALE_BARS,
)
from cryptobt.paper.coinbase import MarketDataError
from cryptobt.paper import protocol as paper_protocol
from cryptobt.paper.compare import compare_paper
from cryptobt.paper import target_check

BAR = pd.Timedelta(minutes=15)
DAY = pd.Timedelta(days=1)
STRATEGY = "s1_hp_trend"
KEEP_COMMAND_IDS = 100
KEEP_DOWNTIME = 200
SNAPSHOT_EVENTS = 50
DEFAULT_FREEZE = Path(__file__).resolve().parents[3] / "state" / "freeze.json"
STATE_VERSION = 1


def _ts(x) -> pd.Timestamp:
    if isinstance(x, pd.Timestamp):
        return x.tz_convert("UTC") if x.tzinfo is not None else x.tz_localize("UTC")
    return pd.Timestamp(float(x), unit="s", tz="UTC")


def _iso(t: pd.Timestamp | None) -> str | None:
    return None if t is None else t.isoformat()


def _parse(s: str | None) -> pd.Timestamp | None:
    return None if s is None else _ts(pd.Timestamp(s))


def _num(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def frozen_params(freeze_path: Path) -> dict:
    """``manifest[s1_hp_trend][params]`` from the freeze file."""
    manifest = json.loads(Path(freeze_path).read_text(encoding="utf-8"))["manifest"]
    return dict(manifest[STRATEGY]["params"])


class PaperRunner:
    def __init__(self, store, feed, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, keep_awake: bool = True, *,
                 freeze_path: Path = DEFAULT_FREEZE, strategy=None,
                 spawn: Callable = subprocess.Popen, protocol_path: Path | None = None,
                 code_commit: Callable[[], str | None] | None = None):
        self.store = store
        self.feed = feed
        self._clock = clock
        self._sleep = sleep
        self.keep_awake = keep_awake
        self.freeze_path = Path(freeze_path)
        self._strategy = strategy
        self._spawn = spawn
        self.protocol_path = protocol_path  # None: no paper-test protocol configured
        self._code_commit = code_commit or (lambda: None)
        self._started = False
        self._spawned = False
        self._pending_events: list[tuple[str, dict]] = []
        self._opened_here: set[pd.Timestamp] = set()  # bars whose open half ran in this process
        self.loop: BotLoop | None = None
        self.exchange: SimulatedExchange | None = None
        self.state: dict = {}

    # --- lifecycle -------------------------------------------------------

    def _now(self) -> pd.Timestamp:
        return _ts(self._clock())

    def _build_strategy(self):
        if self._strategy is not None:
            return self._strategy
        from cryptobt.pipeline import _build  # heavy import, only when the runner starts
        return _build(STRATEGY, frozen_params(self.freeze_path))

    def start(self, clear_stop: bool = False) -> int | None:
        """Load or initialise state, verify products, prime the feed, log ``start`` and keep
        the Mac awake. Calling it again does nothing.

        A ``stop`` is durable: if the saved state says stopped, this returns 0 at once and
        writes nothing, unless ``clear_stop`` (a deliberate start by hand, e.g. ``paper run``)."""
        if self._started:
            return None
        symbols = list(self.feed.symbols)
        if symbols != list(PAPER_PRODUCTS):
            raise ValueError(f"feed symbols {symbols} differ from PAPER_PRODUCTS "
                             f"{list(PAPER_PRODUCTS)}")
        saved = self.store.load_state()
        if saved is not None and saved.get("stopped") and not clear_stop:
            return 0
        now = self._now()
        verify = getattr(self.feed.client, "verify_products", None)
        if callable(verify):
            verify(dict(self.feed.products))
        strategy = self._build_strategy()
        first = saved is None
        if first:
            self.exchange = SimulatedExchange(PAPER_CAPITAL, symbols)
            self.loop = BotLoop(strategy, self.feed, self.exchange)
            paper_start = now.ceil(BAR)  # never fill at an open already in the past
            self.state = {
                "version": STATE_VERSION,
                "paper_start": _iso(paper_start),
                "start_capital": PAPER_CAPITAL,
                "symbols": symbols,
                "products": dict(self.feed.products),
                "last_opened": None,
                "last_closed": None,
                "open_row": None,
                "processed_bars": 0,
                "applied_command_ids": [],
                "resume_after_flatten": False,
                "downtime": [],
                "stale_since": None,
                "fills_logged": 0,
                "last_target_logged": None,
                "loss_limit_logged": 0,
                "peak_equity": PAPER_CAPITAL,
                "max_drawdown": 0.0,
                "equity_series": {},
                "last_check": None,
                "stopped": False,
            }
        else:
            self.exchange = SimulatedExchange.from_state(saved["exchange"], symbols=symbols)
            self.loop = BotLoop(strategy, self.feed, self.exchange)
            self.loop.restore(saved["loop"])
            self.state = {k: v for k, v in saved.items()
                          if k not in ("loop", "exchange", "funding_state")}
            self.state["stopped"] = False
            # settlements already charged stay charged across a restart
            self.feed.restore_funding_state(saved.get("funding_state"))
        self.state.setdefault("funding_rates", {})  # bar -> {symbol: rate} charged there
        self.state.setdefault("comparison", None)  # latest compare_paper result
        self.state.setdefault("explained_days", [])  # days with downtime or manual action
        self.state.setdefault("compare_pending", False)  # a UTC day closed, not yet compared
        self.state.setdefault("target_check", None)  # latest independent target check
        self.state["code_commit"] = self._code_commit()  # the code this process runs
        self.feed.prime(now)
        self._event("start", first=first, paper_start=self.state["paper_start"],
                    symbols=symbols, code_commit=self.state["code_commit"])
        if self.keep_awake and not self._spawned:
            self._spawned = True
            try:
                self._spawn(["caffeinate", "-i", "-w", str(os.getpid())])
            except OSError:
                pass  # not on a Mac: run without the keep-awake assertion
        self._started = True
        self._save()
        return None

    def run_forever(self) -> int:
        """Run until a ``stop`` command (or a durable stop at start); returns 0."""
        rc = self.start()
        if rc is not None:
            return rc
        while True:
            rc = self.run_once()
            if rc is not None:
                return rc
            now = self._clock()
            to_boundary = (_ts(now).floor(BAR) + BAR).timestamp() - now
            self._sleep(max(0.0, min(float(COMMAND_POLL_SECONDS), to_boundary)))

    def run_once(self, now=None) -> int | None:
        """One iteration: apply commands, then run the cycle for the current boundary if it
        is due. Returns 0 after a ``stop`` command, else None."""
        rc = self.start()
        if rc is not None:
            return rc
        if self._apply_commands():
            return 0
        now = self._now() if now is None else _ts(now)
        self._cycle(now)
        return None

    # --- state -----------------------------------------------------------

    def _event(self, kind: str, **fields) -> None:
        """Queue an event; ``_save`` logs it only after the state that makes it true is kept,
        so a crash never leaves (or, on restart, duplicates) an event for unsaved state."""
        self._pending_events.append((kind, fields))

    def _save(self) -> None:
        self.store.save_state({**self.state, "loop": self.loop.to_state(),
                               "exchange": self.exchange.to_state(),
                               "funding_state": self.feed.funding_state()})
        events, self._pending_events = self._pending_events, []
        for kind, fields in events:
            self.store.append_event(kind, **fields)
        self.store.write_snapshot(self.build_snapshot())

    def _paper_start(self) -> pd.Timestamp:
        return _parse(self.state["paper_start"])

    def _last_processed(self) -> pd.Timestamp:
        lo = _parse(self.state["last_opened"])
        return lo if lo is not None else self._paper_start() - BAR

    # --- commands --------------------------------------------------------

    def _apply_commands(self) -> bool:
        """Apply inbox commands exactly once, in order. True once a ``stop`` was applied."""
        for c in self.store.pending_commands():
            cid, cmd = str(c["id"]), c["cmd"]
            applied = self.state["applied_command_ids"]
            if cid in applied:
                self.store.ack_command(cid)
                continue
            fields = {}
            if cmd == "pause":
                self.loop.paused = True
                self.state["resume_after_flatten"] = False
            elif cmd == "resume":
                if self.loop.flatten_requested:
                    self.state["resume_after_flatten"] = True  # resume once flattened
                    fields["deferred"] = True
                else:
                    self.loop.resume()
            elif cmd == "flatten":
                self.loop.request_flatten()
            elif cmd == "stop":
                self.state["stopped"] = True  # durable: a restart stays stopped
            self._event("command", id=cid, cmd=cmd, at=_iso(self._now()), **fields)
            self._explain(self._now())
            if cmd == "stop":
                self._event("stop", last_opened=self.state["last_opened"])
            applied.append(cid)
            del applied[:-KEEP_COMMAND_IDS]
            self._save()  # state, then its events, then the snapshot
            self.store.ack_command(cid)
            if self.state["stopped"]:
                return True
        return False

    # --- the 15-minute cycle ---------------------------------------------

    def _cycle(self, now: pd.Timestamp) -> None:
        b = now.floor(BAR)
        last = self._last_processed()
        if b <= last:
            return  # this boundary's open half already ran (or the paper period hasn't begun)
        lo, lc = _parse(self.state["last_opened"]), _parse(self.state["last_closed"])
        if lo is not None and lo != lc:
            self._close(lo)
            now = max(now, self._now())  # close_bar can block (retries in an outage)
        if (now - b).total_seconds() > LATE_OPEN_SECONDS:
            self._run_pending_compare()
            self._check_target(now)
            return  # b's open is in the past: wait for the next boundary
        gap = None
        if b - last > BAR:
            missed = int((b - last) // BAR) - 1
            gap = {"from": _iso(last + BAR), "to": _iso(b), "missed": missed}
            d = (last + BAR).normalize()
            while d < b:  # every day the missed bars [from, to) touch
                self._explain(d)
                d += DAY
            self._event("downtime", **gap)
            self.state["downtime"].append(gap)
            del self.state["downtime"][:-KEEP_DOWNTIME]
            try:
                self.feed.prime(now)  # fresh candles, so the wake bar is not seen as stale
            except MarketDataError:
                pass  # still offline: the stale check below keeps orders off
        self._open(b, now)
        self._run_pending_compare()  # after the open, so the replay never delays a rebalance
        if gap is not None:
            self._backfill(last + BAR, b)
        self._check_target(max(now, self._now()))

    def _check_target(self, now: pd.Timestamp) -> None:
        """Once per target day, an hour after it was set: recompute it from a fresh Coinbase
        fetch and compare (see ``target_check``). A failure is logged and retried next bar;
        it never stops the bot. Runs after the open half, so it never delays orders."""
        days = sorted(self.loop.recorded_targets)
        if not days:
            return
        d = days[-1]
        done = self.state.get("target_check")
        if (done and done.get("day") == _iso(d)) or now < d + target_check.CHECK_DELAY:
            return
        try:
            fresh = target_check.recompute(self.loop.strategy, self.feed.client,
                                           self.feed.products, d)
        except Exception as e:  # never crash the bot over the check
            self._event("check", day=_iso(d),
                        error=f"target check failed: {type(e).__name__}: {e}")
            self._save()
            return
        res = target_check.compare(self.loop.recorded_targets[d], fresh)
        self.state["target_check"] = {"day": _iso(d), **res}
        self._event("check", day=_iso(d), target_check="ok" if res["ok"] else "mismatch",
                    max_abs_diff=res["max_abs_diff"], sign_flip=res["sign_flip"])
        self._save()

    def _explain(self, t: pd.Timestamp) -> None:
        """Mark t's UTC day as explained: the paper record may legitimately differ from the
        replay (downtime, a manual pause or flatten, a command, a stale-data pause)."""
        d = t.strftime("%Y-%m-%d")
        days = self.state["explained_days"]
        if d not in days:
            days.append(d)
            days.sort()

    def _backfill(self, start: pd.Timestamp, end: pd.Timestamp) -> None:
        """Store the bars missed in a downtime gap, for the comparison's replay only. A gap
        whose closed bars are all missing afterwards (``backfill`` stores nothing on a
        ``MarketDataError``) is logged as a ``check`` with ``backfill_failed``."""
        rng = {"from": _iso(start), "to": _iso(end)}
        try:
            n = self.feed.backfill(start, end)
        except Exception as e:  # never let the comparison's data stop the bot
            self._event("check", backfill_failed=True, **rng,
                        error=f"backfill failed: {type(e).__name__}: {e}")
            self._save()
            return
        if not n and end > start and not self._gap_stored(start, end):
            self._event("check", backfill_failed=True, **rng,
                        error="backfill stored no bars for the gap")
            self._save()

    def _gap_stored(self, start: pd.Timestamp, end: pd.Timestamp) -> bool:
        """True if the store already holds every symbol's bars across [start, end)."""
        want = pd.date_range(start, end, freq=BAR, inclusive="left")
        for s in self.feed.symbols:
            idx = self.store.bars(s).index
            if not want.isin(idx).all():
                return False
        return True

    def _close(self, t: pd.Timestamp) -> None:
        if t not in self._opened_here:
            row = self.state.get("open_row")
            if row is not None and _parse(row["t"]) == t:
                self.feed.restore_open(t, row["rows"])
        self.feed.close_bar(t)
        self.loop.on_bar_close(t)
        self.state["last_closed"] = _iso(t)
        self.state["last_check"] = _iso(self._now())
        eq = self.loop.equity_close
        if math.isfinite(eq):
            peak = max(float(self.state["peak_equity"]), eq)
            self.state["peak_equity"] = peak
            self.state["max_drawdown"] = max(float(self.state["max_drawdown"]), 1 - eq / peak)
            self.state["equity_series"][t.strftime("%Y-%m-%d")] = eq
        if t + BAR == t.normalize() + DAY:  # the last bar of a UTC day: compare after the
            self.state["compare_pending"] = True  # next open (see _run_pending_compare)
        days = self.loop.loss_limit_days
        for d in days[int(self.state["loss_limit_logged"]):]:
            self._event("loss_limit", day=_iso(d), bar=_iso(t), equity=_num(eq))
        self.state["loss_limit_logged"] = len(days)
        self._save()

    def _run_pending_compare(self) -> None:
        """Run the comparison owed since a UTC day's last bar closed. Called after the open
        half (or once the open is skipped as late), so the replay never delays the 00:00
        rebalance; it still covers the completed day (it replays up to ``last_closed``)."""
        if self.state.get("compare_pending"):
            self._compare()
            self.state["compare_pending"] = False
            self._save()

    def _compare(self) -> None:
        """Refresh ``state["comparison"]``; a failure is logged and keeps the previous one."""
        try:
            self.state["comparison"] = compare_paper(
                self.store, {**self.state, "loop": self.loop.to_state()}, self.loop.strategy,
                float(self.state["start_capital"]))
        except Exception as e:  # never crash the bot over the comparison
            self._event("check", error=f"comparison failed: {type(e).__name__}: {e}")

    def _open(self, b: pd.Timestamp, now: pd.Timestamp) -> None:
        loop = self.loop
        skipped_before = dict(self.feed.funding_skipped)
        lo = _parse(self.state["last_opened"])
        new_day = lo is None or lo.normalize() != b.normalize()
        # blocking prep first (daily refresh at a new day, funding for b), so the open half
        # makes no network call between the open becoming known and its orders
        self.feed.set_time(b)
        self.feed.funding_due(b)
        self.feed.wait_open(b)
        now = max(now, self._now())
        if (now - b).total_seconds() > LATE_OPEN_SECONDS:  # defence in depth
            self.feed.miss_open(b)  # no fill at an open from the past; stored stale
            self._event("check", bar=_iso(b), late_open=True,
                        waited_seconds=int((now - b).total_seconds()))
        age = self.feed.latest_closed_age_bars(max(now, b))
        stale = age > STALE_BARS
        if stale or loop.paused or loop.flatten_requested:
            self._explain(b)  # this open does not trade as the replay does
        if stale:
            if self.state["stale_since"] is None:
                self.state["stale_since"] = _iso(b)
                self._event("stale", bar=_iso(b), age_bars=int(age))
            was_paused, was_flattening = loop.paused, loop.flatten_requested
            loop.paused = True  # this open only: no orders but a lock or requested flatten
        else:
            self.state["stale_since"] = None
        try:
            loop.on_bar_open(b)
        finally:
            if stale and not (was_flattening and not loop.flatten_requested):
                loop.paused = was_paused  # (a flatten that completed leaves the loop paused)
        self._opened_here.add(b)
        if new_day and b.normalize() not in loop.recorded_targets:
            # the daily history lacked the day before: no new target, the old one is kept
            self._event("check", bar=_iso(b), no_target_day=b.strftime("%Y-%m-%d"))
            self._explain(b)
        # exactly what on_bar_open charged (cached per bar), so the replay charges it too
        rates = {s: r for s, r in self.feed.funding_due(b).items() if r}
        if rates:
            self.state["funding_rates"][_iso(b)] = rates
        for s, n in self.feed.funding_skipped.items():
            if n > skipped_before.get(s, 0):  # settlements missed while down, not replayed
                self._event("check", bar=_iso(b), symbol=s,
                            funding_skipped=int(n - skipped_before.get(s, 0)))
        bar = self.feed.bar(b)
        self.state["open_row"] = {"t": _iso(b), "rows": {
            s: {"open": _num(r["open"]), "stale": bool(r["stale"])} for s, r in bar.items()}}
        self.state["last_opened"] = _iso(b)
        self.state["processed_bars"] = int(self.state["processed_bars"]) + 1
        self.state["last_check"] = _iso(self._now())
        if self.state["resume_after_flatten"] and not loop.flatten_requested:
            self.state["resume_after_flatten"] = False
            loop.resume()
            self._event("command", cmd="resume", applied_after_flatten=True, bar=_iso(b))
        self._log_open_events()
        self._save()

    def _log_open_events(self) -> None:
        fills = self.exchange.fills
        for f in fills[int(self.state["fills_logged"]):]:
            self._event("fill", bar=_iso(f.ts), symbol=f.symbol,
                                    contracts=f.contracts, price=f.price, fee=f.fee)
        self.state["fills_logged"] = len(fills)
        last = _parse(self.state["last_target_logged"])
        for d, w in sorted(self.loop.recorded_targets.items()):
            if last is None or d > last:
                self._event("target", day=_iso(d),
                                        weights={s: _num(x) for s, x in w.items()})
                self.state["last_target_logged"] = _iso(d)

    # --- dashboard snapshot ----------------------------------------------

    def build_snapshot(self) -> dict:
        """Everything the Paper trading view reads, JSON-safe. One place to extend."""
        now = self._now()
        st, loop, ex = self.state, self.loop, self.exchange
        start = self._paper_start()
        capital = float(st["start_capital"])
        equity = ex.equity()
        ex_state = ex.to_state()
        marks = ex_state["marks"]
        pos = ex.positions()
        by_symbol = {}
        for s, n in pos.items():
            px = marks.get(s)
            by_symbol[s] = (n * spec_for(s).size * px / equity
                            if n and px is not None and equity > 0 else 0.0)
        day_start = _num(loop.to_state()["day_start"])
        bars_since = int((now.floor(BAR) - start) // BAR) + 1 if now >= start else 0
        processed = int(st["processed_bars"])
        status = "stopped" if st.get("stopped") else ("paused" if loop.paused else "running")
        stale_since = _parse(st["stale_since"])
        snap = {
            "status": status,
            "paused": bool(loop.paused),
            "last_check": st["last_check"],
            "next_check": _iso(max(start, now.floor(BAR) + BAR)),
            "next_rebalance": _iso(now.normalize() + DAY),
            "paper_start": _iso(start),
            "day_n": max(1, (now.normalize() - start.normalize()).days + 1),
            "equity": _num(equity),
            "start_capital": capital,
            "today_return": _num(equity / day_start - 1) if day_start else None,
            "loss_limit": DAILY_LOSS_LIMIT,
            "positions": pos,
            "exposure": sum(abs(x) for x in by_symbol.values()),
            "exposure_by_symbol": by_symbol,
            "target": {s: _num(w) for s, w in loop.target.items()},
            "target_exposure": sum(abs(w) for w in loop.target.values() if _num(w) is not None),
            "data_stale": stale_since is not None,
            "stats": {
                "return": _num(equity / capital - 1),
                "max_drawdown": _num(st["max_drawdown"]),
                "fees_paid": _num(ex.fees_paid),
                "funding_paid": _num(ex.funding_paid),
                "loss_limit_days": len(loop.loss_limit_days),
                "uptime_pct": (min(100.0, 100.0 * processed / bars_since)
                               if bars_since > 0 else None),
                "processed_bars": processed,
            },
            "events": self.store.events(SNAPSHOT_EVENTS),
            "needs_you": self._needs_you(now, status, stale_since),
            "funding_available": {s: bool(self.feed.funding_available.get(s, False))
                                  for s in self.feed.symbols},
            "equity_series": [{"date": d, "equity": _num(v)}
                              for d, v in sorted(st["equity_series"].items())],
            "comparison": st.get("comparison"),
            # every stored gap (capped at KEEP_DOWNTIME), for the chart's downtime bands
            "downtime_periods": [{"from": g.get("from"), "to": g.get("to")}
                                 for g in st.get("downtime", []) if isinstance(g, dict)],
        }
        snap["code_commit"] = st.get("code_commit")
        snap["positions_detail"] = self._positions_detail(equity, ex_state, loop)
        snap["protocol"] = None
        if self.protocol_path is not None:
            proto, problem = paper_protocol.load(self.protocol_path)
            if proto is not None:
                snap["protocol"] = paper_protocol.evaluate(proto, start, now, snap)
                problem = snap["protocol"]["problem"]
                if snap["protocol"]["complete"]:
                    snap["needs_you"].append({
                        "kind": "paper_test_complete",
                        "text": "The paper test has reached its fixed end. Review the result "
                                "on the Paper test card. The bot keeps running until you "
                                "stop it."})
            if problem:
                snap["needs_you"].append({"kind": "paper_test_protocol", "text": problem})
        return snap

    def _positions_detail(self, equity: float, ex_state: dict, loop) -> list[dict]:
        """Per coin: target weight, contracts before rounding, held, entry, mark, unrealised
        profit and the last funding rate charged."""
        rates = self.state.get("funding_rates") or {}
        last_rate = {}
        for t in sorted(rates):
            for s, r in (rates[t] or {}).items():
                last_rate[s] = r
        out = []
        for s, n in ex_state["positions"].items():
            size = spec_for(s).size
            mark = _num(ex_state["marks"].get(s))
            entry = _num(ex_state["entries"].get(s))
            w = _num(loop.target.get(s))
            ideal = (w * equity / (size * mark)
                     if w is not None and mark and math.isfinite(equity) else None)
            out.append({
                "symbol": s, "target_weight": w, "ideal_contracts": _num(ideal),
                "contracts": int(n), "entry": entry if n else None, "mark": mark,
                "unrealized_usd": (_num(n * size * (mark - entry))
                                   if n and mark is not None and entry is not None else 0.0),
                "last_funding_rate": _num(last_rate.get(s)),
            })
        return out

    def _needs_you(self, now: pd.Timestamp, status: str,
                   stale_since: pd.Timestamp | None) -> list[dict]:
        out = []
        if status == "stopped":
            out.append({"kind": "stopped",
                        "text": "Bot stopped. Restart it with: python -m cryptobt paper start"})
        recent = [g for g in self.state["downtime"] if now - _parse(g["to"]) <= DAY]
        if recent:
            n = sum(int(g["missed"]) for g in recent)
            last = recent[-1]
            out.append({"kind": "downtime",
                        "text": f"Missed {n} checks in the last 24 h (latest gap "
                                f"{_parse(last['from']):%H:%M} to {_parse(last['to']):%H:%M} UTC)."})
        if stale_since is not None and now - stale_since >= pd.Timedelta(
                minutes=STALE_ALERT_MINUTES):
            mins = int((now - stale_since).total_seconds() // 60)
            out.append({"kind": "stale",
                        "text": f"Data stale for {mins} minutes: no new Coinbase candles, so "
                                "no new trades are placed. A loss-limit flatten or a "
                                "requested flatten still executes."})
        cmp = self.state.get("comparison")
        if cmp and cmp.get("alert"):
            drift = abs(_num(cmp.get("drift_usd")) or 0.0)
            out.append({"kind": "replay_gap",
                        "text": f"Paper and replay have drifted apart by ${drift:,.2f} since "
                                "the last downtime or manual action. This may be a bug."})
        tc = self.state.get("target_check")
        if tc and not tc.get("ok"):
            diff = _num(tc.get("max_abs_diff"))
            out.append({"kind": "target_mismatch",
                        "text": f"The bot's target for {str(tc.get('day'))[:10]} differs from a "
                                "fresh recomputation on Coinbase's final daily candles"
                                + (" (a long/short flip)" if tc.get("sign_flip") else
                                   f" (by up to {diff:.3f} of equity)" if diff is not None else "")
                                + ". This may be a data or code bug."})
        days = self.loop.loss_limit_days
        if days and days[-1] == now.normalize():
            out.append({"kind": "loss_limit",
                        "text": f"Daily {DAILY_LOSS_LIMIT:.0%} loss limit hit today. The book "
                                "stays flat until the next 00:00 UTC target."})
        return out
