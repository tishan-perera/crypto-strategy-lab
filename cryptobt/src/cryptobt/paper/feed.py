"""Live Coinbase bars behind the interface ``BotLoop`` uses on ``ReplayFeed``.

No I/O happens here: every market-data call goes through the injected ``client``
(``CoinbasePublic`` in production, a fake in tests), and time comes from the injected
``clock`` and ``sleep``.

Per bar t the runner calls ``wait_open(t)`` (the open becomes known), the loop's open half,
``close_bar(t)`` (the final candle), then the loop's close half. ``bar(t)`` therefore holds
only ``open`` and ``stale`` between the two halves, so the open half cannot see the close.
"""
from __future__ import annotations

import math
import time
from collections.abc import Callable

import pandas as pd

from cryptobt.bot.feed import FutureDataRequested
from cryptobt.config import FUNDING_ROLL_SECONDS, LATE_OPEN_SECONDS, OPEN_RETRY_SECONDS
from cryptobt.data.load import _resample
from cryptobt.paper.coinbase import MarketDataError

BAR = pd.Timedelta(minutes=15)
DAY = pd.Timedelta(days=1)
PRIME_DAYS = 400  # daily candles loaded at prime; covers bot.targets.TRAILING_DAYS
REFRESH_DAYS = 3  # daily candles re-fetched at the first bar of each UTC day
KEEP = 3 * DAY  # 15-minute rows kept in memory; the store holds the history
POLL_SECONDS = 5
CLOSE_RETRIES = 3
NO_BARS_AGE = 10**9  # latest_closed_age_bars before any candle has been received

_COLS = ["open", "high", "low", "close", "volume"]
_ROW = _COLS + ["stale"]


def _utc(x) -> pd.Timestamp:
    if isinstance(x, pd.Timestamp):
        if x.tzinfo is None:
            raise ValueError(f"timestamp must be timezone-aware: {x}")
        return x.tz_convert("UTC")
    return pd.Timestamp(float(x), unit="s", tz="UTC")


def _finite(x) -> bool:
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _empty_daily() -> pd.DataFrame:
    df = pd.DataFrame({c: pd.Series(dtype="float64") for c in _COLS})
    df["stale"] = pd.Series(dtype=bool)
    df.index = pd.DatetimeIndex([], tz="UTC")
    return df


def _as_daily(df: pd.DataFrame) -> pd.DataFrame:
    out = df[_COLS].astype("float64").copy()
    out["stale"] = False
    return out


def _final_row(candle: pd.Series | None, known_open: float, prev_close: float,
               missed_open: bool) -> dict:
    """A bar's final row. Missing or zero-volume candle -> close forward-filled from
    ``prev_close``, open kept if known. A real candle for a bar whose open was missed at
    ``wait_open`` keeps Coinbase's OHLCV but stays stale, so a replay of the stored bars skips
    it exactly as the paper bot did.

    The stored ``stale`` flag is what the open half saw, because that is all a replay reads it
    for: a missing final candle (fetch failed or not served) on a bar whose open was known and
    live keeps ``stale=False``, so a replay trades it as the paper bot did. Without a known
    open (missed, or a backfilled or primed bar), a missing candle is stale. A zero-volume
    final candle is stale."""
    live = candle is not None and _finite(candle["volume"]) and float(candle["volume"]) > 0
    if live:
        row = {c: float(candle[c]) for c in _COLS}
        if _finite(known_open):
            row["open"] = float(known_open)
        row["stale"] = bool(missed_open)
        return row
    close = float(prev_close) if _finite(prev_close) else (
        float(candle["close"]) if candle is not None else math.nan)
    if _finite(known_open):
        open_ = float(known_open)
    elif candle is not None and _finite(candle["open"]):
        open_ = float(candle["open"])
    else:
        open_ = close
    pair = [x for x in (open_, close) if _finite(x)]
    return {"open": open_,
            "high": max(pair) if pair else math.nan,
            "low": min(pair) if pair else math.nan,
            "close": close,
            "volume": float(candle["volume"]) if candle is not None
            and _finite(candle["volume"]) else 0.0,
            "stale": not (candle is None and _finite(known_open) and not missed_open)}


class LiveFeed:
    def __init__(self, client, products: dict[str, str], store=None,
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep):
        self.client = client
        self.products = dict(products)
        self.symbols = tuple(self.products)
        self.store = store
        self._clock = clock
        self._sleep = sleep
        self._daily: dict[str, pd.DataFrame] = {s: _empty_daily() for s in self.symbols}
        self._daily_day: pd.Timestamp | None = None
        self._daily_tried: pd.Timestamp | None = None  # bar of the latest daily fetch
        # bar start -> {"open", "stale"} once opened, the full row once closed
        self._rows: dict[str, dict[pd.Timestamp, dict]] = {s: {} for s in self.symbols}
        self._opened: set[pd.Timestamp] = set()
        self._closed: set[pd.Timestamp] = set()
        # bar start -> {symbol: rate charged at that bar}, decided once at the bar's poll
        self._funding: dict[pd.Timestamp, dict[str, float]] = {}
        self.funding_available: dict[str, bool] = {}
        # Coinbase's last settlement time already charged (or seen at a fresh start)
        self.last_charged: dict[str, pd.Timestamp | None] = {s: None for s in self.symbols}
        # settlements passed over after downtime (only the latest one is charged)
        self.funding_skipped: dict[str, int] = {s: 0 for s in self.symbols}
        self._received: dict[str, pd.Timestamp] = {}  # latest bar with a real final candle
        self._now: pd.Timestamp | None = None

    # --- time ---

    def _current(self) -> pd.Timestamp:
        return self._now if self._now is not None else _utc(self._clock())

    def _check(self, t: pd.Timestamp, what: str) -> None:
        now = self._current()
        if t > now:
            raise FutureDataRequested(f"{what} requested for {t} but now is {now}")

    def set_time(self, t) -> None:
        """Move the feed to bar t. At a new UTC day the daily candles are refreshed. While
        any symbol still lacks the day before t (the 00:00 fetch failed, or Coinbase had not
        served it yet), the refresh is retried once per bar, so a short outage at midnight
        delays the day's target by a bar instead of losing it for the whole day."""
        t = _utc(t)
        self._now = t
        if t.normalize() != self._daily_day:
            self._refresh_daily(t, strict=False)
            self._daily_day = t.normalize()
            self._daily_tried = t
        elif t != self._daily_tried and self._lacks_day_before(t):
            self._daily_tried = t  # at most one retry per bar, before its open is polled
            self._refresh_daily(t, strict=False)

    def _lacks_day_before(self, t: pd.Timestamp) -> bool:
        want = t.normalize() - DAY
        return any(df.empty or df.index[-1] < want for df in self._daily.values())

    # --- daily candles ---

    def _refresh_daily(self, now: pd.Timestamp, strict: bool) -> None:
        """Fetch daily candles and upsert the complete ones (day D once D + 1 day <= now).

        Coinbase's own daily candle wins over a resample of 15-minute bars. When the fetch
        fails (and ``strict`` is False) a missing day is rebuilt from the 15-minute rows in
        memory, but only if all 96 of them are closed.
        """
        today = now.normalize()
        for s, pid in self.products.items():
            cur = self._daily[s]
            if cur.empty:
                start = today - (PRIME_DAYS + 1) * DAY
            else:
                start = min(today - REFRESH_DAYS * DAY, cur.index[-1] + DAY)
            try:
                got = self.client.candles(pid, "ONE_DAY", start, now)
                got = _as_daily(got[got.index + DAY <= now])
            except MarketDataError:
                if strict:
                    raise
                got = self._daily_from_rows(s, start, today)
            if got.empty:
                continue
            keep = cur[~cur.index.isin(got.index)]
            self._daily[s] = got if keep.empty else pd.concat([keep, got]).sort_index()

    def _daily_from_rows(self, s: str, start: pd.Timestamp, today: pd.Timestamp) -> pd.DataFrame:
        rows = self._rows[s]
        have = set(self._daily[s].index)
        parts = []
        d = start
        while d < today:
            grid = pd.date_range(d, d + DAY, freq=BAR, inclusive="left")
            if d not in have and all(t in self._closed and t in rows for t in grid):
                parts.append(pd.DataFrame([rows[t] for t in grid], index=grid)[_ROW])
            d += DAY
        if not parts:
            return _empty_daily()
        return _resample(pd.concat(parts), "1D")

    def daily_history(self) -> dict[str, pd.DataFrame]:
        now = self._current()
        return {s: df[df.index + DAY <= now] for s, df in self._daily.items()}

    def daily_funding(self) -> dict[str, pd.Series]:
        # HP trend ignores funding; per-bar funding is in funding_due.
        return {s: pd.Series(dtype="float64", index=pd.DatetimeIndex([], tz="UTC"))
                for s in self.symbols}

    # --- 15-minute bars ---

    def prime(self, now) -> None:
        """Load at least PRIME_DAYS complete daily candles and the last day of closed
        15-minute bars (today's, plus enough of yesterday's that a start just after midnight
        still has a recent closed bar). Market-data errors propagate."""
        now = _utc(now)
        self._refresh_daily(now, strict=True)
        self._daily_day = now.normalize()
        end = now.floor(BAR)
        start = end - DAY
        grid = pd.date_range(start, end, freq=BAR, inclusive="left")
        for s, pid in self.products.items():
            got = self.client.candles(pid, "FIFTEEN_MINUTE", start, now)
            for t in grid:
                if t + BAR > now:
                    continue
                candle = got.loc[t] if t in got.index else None
                self._store_final(s, t, candle, math.nan, persist=False)
        self._closed.update(t for t in grid if t + BAR <= now)
        self._prune(end)

    def wait_open(self, t) -> None:
        """Poll until bar t's candle (and so its open) exists, for at most
        OPEN_RETRY_SECONDS. A symbol whose open never arrives gets open=NaN, stale=True.

        Funding for t is decided first, so all blocking work is done before the open is
        accepted. An open is accepted only while ``clock() - t <= LATE_OPEN_SECONDS``, checked
        before each poll and after each fetch returns: a candle that only arrives later (slow
        client retries, the Mac asleep mid-poll) leaves that symbol's open NaN and stale, so
        nothing fills at an open from the past and the stored row is stale too."""
        t = _utc(t)
        self._fetch_funding(t)
        if t not in self._closed:
            opens: dict[str, float] = {}
            pending = list(self.symbols)
            deadline = self._clock() + OPEN_RETRY_SECONDS
            late = False
            while not late:
                for s in list(pending):
                    if self.open_is_late(t):
                        late = True
                        break
                    try:
                        got = self.client.candles(self.products[s], "FIFTEEN_MINUTE", t, t + BAR)
                    except MarketDataError:
                        continue
                    if self.open_is_late(t):  # the fetch itself took too long
                        late = True
                        break
                    if t in got.index and _finite(got.at[t, "open"]):
                        opens[s] = float(got.at[t, "open"])
                        pending.remove(s)
                if late or not pending or self._clock() >= deadline:
                    break
                self._sleep(POLL_SECONDS)
            for s in self.symbols:
                o = opens.get(s, math.nan)
                self._rows[s][t] = {"open": o, "stale": not _finite(o)}
            self._opened.add(t)

    def open_is_late(self, t) -> bool:
        """True once bar t's open is more than LATE_OPEN_SECONDS old by the injected clock."""
        return self._clock() - _utc(t).timestamp() > LATE_OPEN_SECONDS

    def miss_open(self, t) -> None:
        """Mark bar t's open as missed for every symbol (open NaN, stale), as if it never
        arrived; the runner's own lateness check after ``wait_open``. A closed bar is left."""
        t = _utc(t)
        if t in self._closed:
            return
        for s in self.symbols:
            self._rows[s][t] = {"open": math.nan, "stale": True}
        self._opened.add(t)

    def restore_open(self, t, rows: dict[str, dict]) -> None:
        """After a restart: re-install bar t's open half (``open`` and ``stale`` per symbol, as
        ``bar(t)`` gave them before the restart) so ``close_bar(t)`` keeps the open the loop
        filled at, and keeps a missed open stale in the stored row."""
        t = _utc(t)
        for s in self.symbols:
            r = rows.get(s) or {}
            o = r.get("open")
            o = float(o) if _finite(o) else math.nan
            self._rows[s][t] = {"open": o, "stale": bool(r.get("stale", not _finite(o)))}
        self._closed.discard(t)
        self._opened.add(t)

    def close_bar(self, t) -> None:
        """Fetch bar t's final candle (retrying a MarketDataError CLOSE_RETRIES times),
        store the full row and append it to the store."""
        t = _utc(t)
        for s, pid in self.products.items():
            got = None
            for attempt in range(1 + CLOSE_RETRIES):
                if attempt:
                    self._sleep(POLL_SECONDS)
                try:
                    got = self.client.candles(pid, "FIFTEEN_MINUTE", t, t + BAR)
                    break
                except MarketDataError:
                    got = None
            candle = got.loc[t] if got is not None and t in got.index else None
            opened = self._rows[s].get(t, {})
            known = opened.get("open", math.nan)
            # the loop saw this bar stale at its open: the stored row must say so too
            missed = "close" not in opened and bool(opened.get("stale", False))
            self._store_final(s, t, candle, known, persist=True, missed_open=missed)
        self._opened.add(t)
        self._closed.add(t)
        self._prune(t + BAR)

    def _store_final(self, s: str, t: pd.Timestamp, candle: pd.Series | None,
                     known_open: float, persist: bool, missed_open: bool = False) -> None:
        """Store bar t's final row (see ``_final_row``) in memory and, if ``persist``, in the
        store."""
        if candle is not None:
            self._received[s] = max(t, self._received.get(s, t))
        live = candle is not None and _finite(candle["volume"]) and float(candle["volume"]) > 0
        prev = math.nan if live else self._prev_close(s, t)
        row = _final_row(candle, known_open, prev, missed_open)
        self._rows[s][t] = row
        if persist and self.store is not None:
            self.store.append_bars(s, pd.DataFrame([row], index=pd.DatetimeIndex([t]))[_ROW])

    def backfill(self, start, end) -> int:
        """Store the closed 15-minute candles in [start, end) that the store lacks (bars
        missed while the Mac slept), with ``close_bar``'s zero-volume rule, so a replay of the
        stored bars can trade straight through downtime. Never opens a bar and never changes
        what the loop sees. Returns the rows stored; a ``MarketDataError`` stores nothing and
        returns 0."""
        start, end = _utc(start), _utc(end)
        now = _utc(self._clock())
        if self.store is None or end <= start:
            return 0
        got = {}
        try:
            for s, pid in self.products.items():
                got[s] = self.client.candles(pid, "FIFTEEN_MINUTE", start, end)
        except MarketDataError:
            return 0
        n = 0
        for s, df in got.items():
            have = self.store.bars(s)
            before = have[have.index < start]["close"].dropna()
            prev = float(before.iloc[-1]) if len(before) else math.nan
            rows, idx = [], []
            for t in df.index.sort_values():
                if not (start <= t < end) or t + BAR > now:
                    continue  # outside the range, or still in progress
                if t in have.index:  # never overwrite a row the loop saw
                    c = have.at[t, "close"]
                    prev = float(c) if _finite(c) else prev
                    continue
                row = _final_row(df.loc[t], math.nan, prev, False)
                prev = row["close"] if _finite(row["close"]) else prev
                rows.append(row)
                idx.append(t)
            if rows:
                self.store.append_bars(s, pd.DataFrame(rows, index=pd.DatetimeIndex(idx))[_ROW])
                n += len(rows)
        return n

    def _prev_close(self, s: str, t: pd.Timestamp) -> float:
        rows = self._rows[s]
        for k in sorted((k for k in rows if k < t), reverse=True):
            c = rows[k].get("close")
            if _finite(c):
                return float(c)
        daily = self._daily[s]
        daily = daily[daily.index + DAY <= t]
        return float(daily["close"].iloc[-1]) if len(daily) else math.nan

    def _prune(self, end: pd.Timestamp) -> None:
        cutoff = end - KEEP
        for rows in self._rows.values():
            for k in [k for k in rows if k < cutoff]:
                del rows[k]
        self._opened = {k for k in self._opened if k >= cutoff}
        self._closed = {k for k in self._closed if k >= cutoff}
        for k in [k for k in self._funding if k < cutoff]:
            del self._funding[k]

    def bar(self, t) -> dict[str, pd.Series]:
        """The full row once bar t is closed; only ``open`` and ``stale`` once it is opened;
        KeyError before that."""
        t = _utc(t)
        self._check(t, "bar")
        if t in self._closed:
            return {s: pd.Series({c: self._rows[s][t][c] for c in _ROW}, name=t)
                    for s in self.symbols}
        if t in self._opened:
            return {s: pd.Series({c: self._rows[s][t][c] for c in ("open", "stale")}, name=t)
                    for s in self.symbols}
        raise KeyError(t)

    def latest_closed_age_bars(self, now) -> int:
        """Whole 15-minute bars between the end of the latest bar with a received final
        candle and ``now``, for the symbol whose data is oldest."""
        now = _utc(now)
        if any(s not in self._received for s in self.symbols):
            return NO_BARS_AGE
        end = min(self._received[s] for s in self.symbols) + BAR
        return max(0, int((now - end) // BAR))

    # --- funding ---

    def _fetch_funding(self, t: pd.Timestamp) -> None:
        """Poll Coinbase once for bar t and decide what bar t charges.

        ``client.funding`` reports the LAST settlement time (hourly; it rolls forward within
        seconds of each hour). A symbol is charged the reported rate when that time is newer
        than ``last_charged`` and at or before t; ``last_charged`` then moves to it. So each
        settlement is charged once, at the first bar open that sees it. After downtime only
        the latest settlement is charged and the others are counted in ``funding_skipped``.
        The first report after a fresh start only initialises ``last_charged``: a position
        never pays for a settlement from before it existed."""
        if t in self._funding:
            return
        due: dict[str, float] = {}
        deadline = self._clock() + FUNDING_ROLL_SECONDS  # shared: the wait is per bar
        for s, pid in self.products.items():
            due[s] = 0.0
            try:
                res = self.client.funding(pid)
            except MarketDataError:
                continue  # transient: no funding this bar, availability unchanged
            self.funding_available[s] = res is not None
            if res is None:
                continue
            rate, when = float(res[0]), _utc(res[1])
            interval = res[2] if len(res) > 2 else None
            last = self.last_charged.get(s)
            if last is not None and interval:
                rate, when = self._await_roll(pid, t, rate, when, float(interval), deadline)
            if last is None:
                self.last_charged[s] = when
            elif last < when <= t:
                if interval:
                    missed = int(round((when - last).total_seconds() / float(interval))) - 1
                    self.funding_skipped[s] = self.funding_skipped.get(s, 0) + max(0, missed)
                self.last_charged[s] = when
                due[s] = rate
        self._funding[t] = due

    def _await_roll(self, pid: str, t: pd.Timestamp, rate: float, when: pd.Timestamp,
                    interval: float, deadline: float) -> tuple[float, pd.Timestamp]:
        """A settlement was due at or before t (``when + interval <= t``) but Coinbase still
        reports the previous one: re-poll every POLL_SECONDS until ``deadline`` (FUNDING_ROLL_SECONDS after
        the bar's first funding poll, shared by all symbols),
        so the settlement is charged at t, on the book held when it settled. Gives up early
        on an error; then it is charged at the next bar, as before."""
        step = pd.Timedelta(seconds=interval)
        while when + step <= t and self._clock() + POLL_SECONDS <= deadline:
            self._sleep(POLL_SECONDS)
            try:
                res = self.client.funding(pid)
            except MarketDataError:
                break
            if res is None:
                break
            rate, when = float(res[0]), _utc(res[1])
        return rate, when

    def funding_due(self, t) -> dict[str, float]:
        """The funding rate bar t charges per symbol (see ``_fetch_funding``), else 0.
        ``client.funding`` is called at most once per bar and repeat calls return the same."""
        t = _utc(t)
        self._check(t, "funding")
        self._fetch_funding(t)
        return dict(self._funding[t])

    def funding_state(self) -> dict:
        """JSON-safe funding bookkeeping for the runner's saved state."""
        return {"last_charged": {s: None if v is None else v.isoformat()
                                 for s, v in self.last_charged.items()},
                "skipped": {s: int(n) for s, n in self.funding_skipped.items()}}

    def restore_funding_state(self, d: dict | None) -> None:
        """Inverse of ``funding_state``; missing entries mean a fresh start (None, 0)."""
        d = d or {}
        last = d.get("last_charged") or {}
        skipped = d.get("skipped") or {}
        self.last_charged = {s: None if last.get(s) is None else _utc(pd.Timestamp(last[s]))
                             for s in self.symbols}
        self.funding_skipped = {s: int(skipped.get(s, 0)) for s in self.symbols}
