"""LiveFeed: the live Coinbase feed behind the same interface BotLoop uses on ReplayFeed."""
import math

import numpy as np
import pandas as pd
import pytest

from cryptobt.bot.exchange import SimulatedExchange
from cryptobt.bot.feed import FutureDataRequested
from cryptobt.bot.loop import BotLoop, record_targets, replay
from cryptobt.config import (FUNDING_ROLL_SECONDS, LATE_OPEN_SECONDS, OPEN_RETRY_SECONDS,
                             PAPER_CAPITAL)
from cryptobt.paper.feed import POLL_SECONDS
from cryptobt.data.load import _resample
from cryptobt.paper.coinbase import MarketDataError
from cryptobt.paper.feed import LiveFeed
from cryptobt.strategies.hp_trend import HPTrend
from tests.synthetic import START, make_bars

SYMS = ["BTCUSDT", "ETHUSDT"]
PRODUCTS = {"BTCUSDT": "BIP-20DEC30-CDE", "ETHUSDT": "ETP-20DEC30-CDE"}
DAY = pd.Timedelta(days=1)
BAR = pd.Timedelta(minutes=15)
COLS = ["open", "high", "low", "close", "volume"]


def day(k: int) -> pd.Timestamp:
    return START + k * DAY


def no_funding(symbols) -> dict[str, pd.Series]:
    return {s: pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC")) for s in symbols}


def scaled_bars(n_days: int, seed: int = 0) -> dict[str, pd.DataFrame]:
    bars = make_bars(SYMS, "15min", 96 * n_days, seed=seed)
    for s, k in (("BTCUSDT", 800.0), ("ETHUSDT", 20.0)):
        for c in ("open", "high", "low", "close"):
            bars[s][c] = bars[s][c] * k
    return bars


class FakeClock:
    def __init__(self, t: pd.Timestamp):
        self.now = t.timestamp()
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.now += s

    def set(self, t: pd.Timestamp) -> None:
        self.now = t.timestamp()

    def ts(self) -> pd.Timestamp:
        return pd.Timestamp(self.now, unit="s", tz="UTC")


class FakeClient:
    """Serves synthetic bars as Coinbase would at the fake clock's time: closed candles in
    full, the in-progress 15-minute candle with only its open known, and the in-progress
    day as a partial daily candle. Rows are in [start, end)."""

    def __init__(self, bars: dict[str, pd.DataFrame], clock: FakeClock):
        self.bars = {PRODUCTS[s]: df for s, df in bars.items()}
        self.daily = {pid: _resample(df, "1D")[COLS] for pid, df in self.bars.items()}
        self.clock = clock
        self.drop: set[tuple[str, pd.Timestamp]] = set()  # candles Coinbase never returns
        self.fail_candles = 0  # raise MarketDataError on the next n candle calls
        self.funding_value: dict[str, object] = {}
        self.funding_calls: list[str] = []
        self.candle_calls: list[tuple] = []

    def candles(self, pid, granularity, start, end):
        assert start.tzinfo is not None and end.tzinfo is not None
        self.candle_calls.append((pid, granularity, start, end))
        if self.fail_candles:
            self.fail_candles -= 1
            raise MarketDataError("boom")
        now = self.clock.ts()
        if granularity == "FIFTEEN_MINUTE":
            df = self.bars[pid]
            df = df[(df.index >= start) & (df.index < end) & (df.index <= now)][COLS].copy()
            live = df.index + BAR > now
            if live.any():  # in progress: only the open is real so far
                o = df.loc[live, "open"]
                df.loc[live, "high"] = o
                df.loc[live, "low"] = o
                df.loc[live, "close"] = o
                df.loc[live, "volume"] = 1.0
            keep = [t not in {d for p, d in self.drop if p == pid} for t in df.index]
            return df[keep]
        assert granularity == "ONE_DAY"
        full = self.daily[pid]
        done = full[(full.index >= start) & (full.index < end) & (full.index + DAY <= now)]
        today = now.normalize()
        part = self.bars[pid]
        part = part[(part.index >= today) & (part.index < now)]
        if today >= start and today < end and len(part):
            done = pd.concat([done, _resample(part, "1D")[COLS]])
        return done

    def funding(self, pid):
        self.funding_calls.append(pid)
        return self.funding_value.get(pid)


class StubStore:
    def __init__(self):
        self.rows: dict[str, list[pd.DataFrame]] = {}

    def append_bars(self, symbol, df):
        self.rows.setdefault(symbol, []).append(df)

    def frame(self, symbol) -> pd.DataFrame:
        return pd.concat(self.rows[symbol])


def make_feed(bars, now, store=None, client_cls=None):
    clock = FakeClock(now)
    client = (client_cls or FakeClient)(bars, clock)
    feed = LiveFeed(client, PRODUCTS, store=store, clock=clock, sleep=clock.sleep)
    feed.prime(now)
    return feed, client, clock


def step_open(feed, clock, t):
    clock.set(t)
    feed.set_time(t)
    feed.wait_open(t)


def step_close(feed, clock, t):
    clock.set(t + BAR)
    feed.close_bar(t)


def test_symbols_follow_products():
    feed, _, _ = make_feed(scaled_bars(3), day(2))
    assert tuple(feed.symbols) == tuple(PRODUCTS)


def test_daily_history_complete_days_only():
    bars = scaled_bars(14)
    now = day(10) + pd.Timedelta(hours=5)
    feed, client, clock = make_feed(bars, now)
    feed.set_time(now)
    daily = feed.daily_history()
    for s in SYMS:
        d = daily[s]
        assert list(d.columns) == COLS + ["stale"]
        assert d.index[-1] == day(9) and len(d) == 10
        assert not d["stale"].any()
        expected = _resample(bars[s], "1D").iloc[:10]
        pd.testing.assert_frame_equal(d, expected, check_freq=False)
    # first set_time on a new day appends the newly completed day from Coinbase's own candle
    clock.set(day(11))
    feed.set_time(day(11))
    for s in SYMS:
        d = feed.daily_history()[s]
        assert d.index[-1] == day(10) and len(d) == 11
        pd.testing.assert_frame_equal(d, _resample(bars[s], "1D").iloc[:11], check_freq=False)
    assert all(isinstance(r, pd.Series) and r.empty for r in feed.daily_funding().values())


def test_prime_fetches_at_least_400_days():
    bars = scaled_bars(3)
    feed, client, _ = make_feed(bars, day(2) + pd.Timedelta(hours=1))
    daily = [c for c in client.candle_calls if c[1] == "ONE_DAY"]
    assert {c[0] for c in daily} == set(PRODUCTS.values())
    assert all(c[3] - c[2] >= 400 * DAY for c in daily)
    # today's closed 15-minute bars are known; the in-progress one is not
    t_last = day(2) + pd.Timedelta(minutes=45)
    feed.set_time(day(2) + pd.Timedelta(hours=1))
    b = feed.bar(t_last)
    assert b["BTCUSDT"]["close"] == bars["BTCUSDT"].loc[t_last, "close"]
    assert len([c for c in client.candle_calls if c[1] == "FIFTEEN_MINUTE"]) == len(PRODUCTS)
    with pytest.raises(KeyError):
        feed.bar(day(2) + pd.Timedelta(hours=1))


def test_open_known_before_close():
    bars = scaled_bars(3)
    t = day(2) + 8 * BAR
    store = StubStore()
    feed, _, clock = make_feed(bars, t, store=store)
    with pytest.raises(KeyError):  # not opened yet
        feed.bar(t)
    step_open(feed, clock, t)
    b = feed.bar(t)
    for s in SYMS:
        assert math.isfinite(b[s]["open"]) and b[s]["open"] == bars[s].loc[t, "open"]
        assert not b[s]["stale"]
        with pytest.raises(KeyError):
            b[s]["close"]
    with pytest.raises(FutureDataRequested):
        feed.bar(t + BAR)
    step_close(feed, clock, t)
    b = feed.bar(t)
    for s in SYMS:
        for c in COLS:
            assert b[s][c] == bars[s].loc[t, c]
        assert not b[s]["stale"]
        row = store.frame(s)
        assert list(row.index) == [t]
        assert list(row.columns) == COLS + ["stale"]
        assert row.loc[t, "close"] == bars[s].loc[t, "close"]


def test_open_missing_after_retry_is_stale():
    bars = scaled_bars(3)
    t = day(2) + 8 * BAR
    feed, client, clock = make_feed(bars, t)
    client.drop = {(pid, t) for pid in PRODUCTS.values()}
    step_open(feed, clock, t)
    waited = clock() - t.timestamp()
    assert OPEN_RETRY_SECONDS <= waited <= OPEN_RETRY_SECONDS + 5
    assert set(clock.sleeps) == {5}
    for s, r in feed.bar(t).items():
        assert math.isnan(r["open"]) and bool(r["stale"])


def test_open_retries_market_data_error():
    bars = scaled_bars(3)
    t = day(2) + 8 * BAR
    feed, client, clock = make_feed(bars, t)
    client.fail_candles = 2
    step_open(feed, clock, t)
    b = feed.bar(t)
    assert all(b[s]["open"] == bars[s].loc[t, "open"] and not b[s]["stale"] for s in SYMS)


def test_open_arriving_after_late_deadline_rejected():
    bars = scaled_bars(3)
    t = day(2) + 8 * BAR
    feed, client, clock = make_feed(bars, t)
    clock.set(t + pd.Timedelta(seconds=100))  # prep took 100 s; the candle exists already
    orig = client.candles

    def slow(pid, granularity, start, end):  # each candle call takes 30 s (client retries)
        got = orig(pid, granularity, start, end)
        clock.sleep(30)
        return got

    client.candles = slow
    feed.set_time(t)
    n = len(client.candle_calls)
    feed.wait_open(t)
    assert clock() - t.timestamp() > LATE_OPEN_SECONDS  # the first fetch returned too late
    for r in feed.bar(t).values():
        assert math.isnan(r["open"]) and bool(r["stale"])
    assert len(client.candle_calls) == n + 1  # ETH is never polled once BTC's fetch ran late


def test_open_not_polled_once_already_late():
    bars = scaled_bars(3)
    t = day(2) + 8 * BAR
    feed, client, clock = make_feed(bars, t)
    n = len(client.candle_calls)
    clock.set(t + pd.Timedelta(seconds=LATE_OPEN_SECONDS + 1))
    feed.wait_open(t)
    assert len(client.candle_calls) == n  # no poll at all
    assert all(bool(r["stale"]) for r in feed.bar(t).values())


def test_open_accepted_within_late_deadline():
    bars = scaled_bars(3)
    t = day(2) + 8 * BAR
    feed, client, clock = make_feed(bars, t)
    clock.set(t + pd.Timedelta(seconds=LATE_OPEN_SECONDS - 10))
    feed.wait_open(t)
    for s, r in feed.bar(t).items():
        assert r["open"] == bars[s].loc[t, "open"] and not r["stale"]


def test_zero_volume_bar_is_stale():
    bars = scaled_bars(3)
    t = day(2) + 8 * BAR
    bars["BTCUSDT"].loc[t, "volume"] = 0.0
    store = StubStore()
    feed, client, clock = make_feed(bars, t, store=store)
    step_open(feed, clock, t)
    step_close(feed, clock, t)
    b = feed.bar(t)
    prev = bars["BTCUSDT"].loc[t - BAR, "close"]
    assert bool(b["BTCUSDT"]["stale"]) and b["BTCUSDT"]["close"] == prev
    assert b["BTCUSDT"]["open"] == bars["BTCUSDT"].loc[t, "open"]
    assert not b["ETHUSDT"]["stale"]
    assert bool(store.frame("BTCUSDT").loc[t, "stale"])


def test_missing_final_candle_ffills_close_and_keeps_live_open():
    bars = scaled_bars(3)
    t = day(2) + 8 * BAR
    feed, client, clock = make_feed(bars, t)
    step_open(feed, clock, t)
    client.drop = {(PRODUCTS["ETHUSDT"], t)}
    step_close(feed, clock, t)
    r = feed.bar(t)["ETHUSDT"]
    # the open was known and live (the loop could trade): stored as the loop saw it
    assert not bool(r["stale"])
    assert r["close"] == bars["ETHUSDT"].loc[t - BAR, "close"]
    assert r["open"] == bars["ETHUSDT"].loc[t, "open"]  # kept from wait_open
    assert r["volume"] == 0.0


def test_missing_final_candle_with_missed_open_is_stale():
    bars = scaled_bars(3)
    t = day(2) + 8 * BAR
    feed, client, clock = make_feed(bars, t)
    client.drop = {(PRODUCTS["ETHUSDT"], t)}  # neither the open nor the final candle
    step_open(feed, clock, t)
    step_close(feed, clock, t)
    r = feed.bar(t)["ETHUSDT"]
    assert bool(r["stale"])
    assert r["close"] == bars["ETHUSDT"].loc[t - BAR, "close"]
    assert not bool(feed.bar(t)["BTCUSDT"]["stale"])


def test_close_retries_then_treats_as_missing():
    bars = scaled_bars(3)
    t = day(2) + 8 * BAR
    feed, client, clock = make_feed(bars, t)
    step_open(feed, clock, t)
    client.fail_candles = 3  # three failures, the fourth try succeeds
    step_close(feed, clock, t)
    assert not any(bool(r["stale"]) for r in feed.bar(t).values())
    t2 = t + BAR
    step_open(feed, clock, t2)
    client.fail_candles = 100
    step_close(feed, clock, t2)
    for s, r in feed.bar(t2).items():  # the open was live: not stale, close forward-filled
        assert not bool(r["stale"]) and r["close"] == bars[s].loc[t, "close"]
        assert r["open"] == bars[s].loc[t2, "open"]


HOUR = 3600.0


def step_bar(feed, clock, t):
    step_open(feed, clock, t)
    due = feed.funding_due(t)
    step_close(feed, clock, t)
    return due


def test_funding_charged_once_per_settlement():
    bars = scaled_bars(3)
    h8 = day(2) + pd.Timedelta(hours=8)
    feed, client, clock = make_feed(bars, h8 - BAR)
    btc, eth = PRODUCTS["BTCUSDT"], PRODUCTS["ETHUSDT"]
    client.funding_value = {btc: (3e-4, h8 - pd.Timedelta(hours=1), HOUR), eth: None}
    assert step_bar(feed, clock, h8 - BAR) == {"BTCUSDT": 0.0, "ETHUSDT": 0.0}  # initialises
    # the :00 poll can still read the previous settlement (Coinbase rolls within ~10 s)
    assert step_bar(feed, clock, h8) == {"BTCUSDT": 0.0, "ETHUSDT": 0.0}
    client.funding_value[btc] = (3e-4, h8, HOUR)
    step_open(feed, clock, h8 + BAR)
    assert feed.funding_due(h8 + BAR) == {"BTCUSDT": 3e-4, "ETHUSDT": 0.0}
    assert feed.funding_due(h8 + BAR) == {"BTCUSDT": 3e-4, "ETHUSDT": 0.0}  # cached
    # one poll per bar, plus the :00 bar's re-polls for FUNDING_ROLL_SECONDS while the
    # 08:00 settlement had not rolled (this fake never rolls it; then it waits a bar)
    assert client.funding_calls.count(btc) == 3 + FUNDING_ROLL_SECONDS // POLL_SECONDS
    assert feed.last_charged["BTCUSDT"] == h8
    step_close(feed, clock, h8 + BAR)
    for k in (2, 3):  # same settlement time: never charged again
        assert step_bar(feed, clock, h8 + k * BAR) == {"BTCUSDT": 0.0, "ETHUSDT": 0.0}
    # the 09:00 settlement read at the 09:00 open (time <= t) is charged at once
    client.funding_value[btc] = (-2e-4, h8 + 4 * BAR, HOUR)
    assert step_bar(feed, clock, h8 + 4 * BAR) == {"BTCUSDT": -2e-4, "ETHUSDT": 0.0}
    assert feed.funding_skipped == {"BTCUSDT": 0, "ETHUSDT": 0}
    assert feed.funding_available == {"BTCUSDT": True, "ETHUSDT": False}


class LaggedRollClient(FakeClient):
    """Coinbase reports the new hourly settlement ``lag`` seconds after the hour."""

    lag = 10.0
    rate = 3e-4

    def funding(self, pid):
        self.funding_calls.append(pid)
        t = self.clock.ts() - pd.Timedelta(seconds=self.lag)
        return self.rate, t.floor("1h"), HOUR


def test_funding_waits_for_the_hourly_roll():
    bars = scaled_bars(3)
    h8 = day(2) + pd.Timedelta(hours=8)
    feed, client, clock = make_feed(bars, h8 - BAR, client_cls=LaggedRollClient)
    step_bar(feed, clock, h8 - BAR)  # initialises at 07:00
    step_open(feed, clock, h8)  # polls at 08:00:00, 05, 10: rolled at 08:00:10
    assert not feed.open_is_late(h8)
    assert feed.funding_due(h8)["BTCUSDT"] == 3e-4  # charged at 08:00, on the old book
    assert feed.last_charged["BTCUSDT"] == h8
    step_close(feed, clock, h8)
    assert step_bar(feed, clock, h8 + BAR)["BTCUSDT"] == 0.0  # not charged again at 08:15


def test_funding_roll_wait_is_bounded():
    bars = scaled_bars(3)
    h8 = day(2) + pd.Timedelta(hours=8)
    feed, client, clock = make_feed(bars, h8 - BAR, client_cls=LaggedRollClient)
    client.lag = 600.0  # rolls 10 minutes late: give up after FUNDING_ROLL_SECONDS
    step_bar(feed, clock, h8 - BAR)
    step_open(feed, clock, h8)
    assert clock.now - h8.timestamp() <= FUNDING_ROLL_SECONDS  # gave up in time
    assert not feed.open_is_late(h8)  # the open was still taken
    assert feed.funding_due(h8)["BTCUSDT"] == 0.0
    step_close(feed, clock, h8)
    assert step_bar(feed, clock, h8 + BAR)["BTCUSDT"] == 3e-4  # then charged a bar late


def test_funding_time_after_bar_open_waits():
    bars = scaled_bars(3)
    h8 = day(2) + pd.Timedelta(hours=8)
    feed, client, clock = make_feed(bars, h8 - BAR)
    btc = PRODUCTS["BTCUSDT"]
    client.funding_value = {btc: (1e-4, h8 - pd.Timedelta(hours=1), HOUR)}
    step_bar(feed, clock, h8 - BAR)
    client.funding_value[btc] = (1e-4, h8 + pd.Timedelta(minutes=1), HOUR)  # after t: not yet
    assert step_bar(feed, clock, h8)["BTCUSDT"] == 0.0
    assert step_bar(feed, clock, h8 + BAR)["BTCUSDT"] == 1e-4


def test_first_poll_initialises_without_charging():
    bars = scaled_bars(3)
    h8 = day(2) + pd.Timedelta(hours=8)
    feed, client, clock = make_feed(bars, h8 + BAR)
    btc = PRODUCTS["BTCUSDT"]
    assert feed.last_charged == {"BTCUSDT": None, "ETHUSDT": None}
    client.funding_value = {btc: (5e-4, h8, HOUR)}
    assert step_bar(feed, clock, h8 + BAR)["BTCUSDT"] == 0.0  # settled before we existed
    assert feed.last_charged["BTCUSDT"] == h8
    assert feed.last_charged["ETHUSDT"] is None  # nothing reported: stays uninitialised
    assert step_bar(feed, clock, h8 + 2 * BAR)["BTCUSDT"] == 0.0
    assert feed.funding_skipped["BTCUSDT"] == 0


def test_missed_settlements_charge_latest_once_and_count_skipped():
    bars = scaled_bars(3)
    h8 = day(2) + pd.Timedelta(hours=8)
    feed, client, clock = make_feed(bars, h8 + BAR)
    btc = PRODUCTS["BTCUSDT"]
    client.funding_value = {btc: (5e-4, h8, HOUR)}
    step_bar(feed, clock, h8 + BAR)
    # down from 08:30 to 11:15: settlements at 09:00 and 10:00 are never replayed
    h11 = h8 + pd.Timedelta(hours=3)
    client.funding_value[btc] = (4e-4, h11, HOUR)
    assert step_bar(feed, clock, h11 + BAR)["BTCUSDT"] == 4e-4
    assert feed.funding_skipped == {"BTCUSDT": 2, "ETHUSDT": 0}
    assert step_bar(feed, clock, h11 + 2 * BAR)["BTCUSDT"] == 0.0
    assert feed.funding_skipped["BTCUSDT"] == 2


def test_funding_state_roundtrip():
    import json
    bars = scaled_bars(3)
    h8 = day(2) + pd.Timedelta(hours=8)
    feed, client, clock = make_feed(bars, h8 + BAR)
    btc = PRODUCTS["BTCUSDT"]
    client.funding_value = {btc: (5e-4, h8 - pd.Timedelta(hours=2), HOUR)}
    step_bar(feed, clock, h8 + BAR)
    client.funding_value[btc] = (5e-4, h8, HOUR)
    assert step_bar(feed, clock, h8 + 2 * BAR)["BTCUSDT"] == 5e-4  # skipped 07:00
    d = json.loads(json.dumps(feed.funding_state(), allow_nan=False))
    assert d["last_charged"]["BTCUSDT"] == h8.isoformat()
    assert d["last_charged"]["ETHUSDT"] is None
    feed2, client2, clock2 = make_feed(bars, h8 + 3 * BAR)
    feed2.restore_funding_state(d)
    assert feed2.last_charged == feed.last_charged
    assert feed2.funding_skipped == feed.funding_skipped == {"BTCUSDT": 1, "ETHUSDT": 0}
    client2.funding_value = {btc: (5e-4, h8, HOUR)}
    assert step_bar(feed2, clock2, h8 + 3 * BAR)["BTCUSDT"] == 0.0  # already charged
    feed2.restore_funding_state({})  # missing keys: a fresh start
    assert feed2.last_charged == {"BTCUSDT": None, "ETHUSDT": None}


def test_funding_unavailable_returns_zero_and_flags():
    bars = scaled_bars(3)
    t = day(2) + 8 * BAR
    feed, client, clock = make_feed(bars, t)
    client.funding_value = {PRODUCTS["BTCUSDT"]: None,
                            PRODUCTS["ETHUSDT"]: (1e-4, t - BAR, HOUR)}
    step_bar(feed, clock, t)
    client.funding_value[PRODUCTS["ETHUSDT"]] = (1e-4, t + BAR, HOUR)
    assert step_bar(feed, clock, t + BAR) == {"BTCUSDT": 0.0, "ETHUSDT": 1e-4}
    assert feed.funding_available == {"BTCUSDT": False, "ETHUSDT": True}


def test_latest_closed_age_bars():
    bars = scaled_bars(3)
    t = day(2) + 8 * BAR
    clock = FakeClock(day(1))
    client = FakeClient(bars, clock)
    feed = LiveFeed(client, PRODUCTS, clock=clock, sleep=clock.sleep)
    assert feed.latest_closed_age_bars(t) > 10**6  # nothing closed yet
    clock.set(t)
    feed.prime(t)  # bars up to t - BAR are closed: the latest ends at t
    assert feed.latest_closed_age_bars(t) == 0
    assert feed.latest_closed_age_bars(t + BAR - pd.Timedelta(seconds=1)) == 0
    assert feed.latest_closed_age_bars(t + 3 * BAR + pd.Timedelta(minutes=1)) == 3
    step_open(feed, clock, t)
    step_close(feed, clock, t)
    assert feed.latest_closed_age_bars(t + BAR) == 0


def test_memory_keeps_three_days():
    bars = scaled_bars(6)
    start = day(1)
    feed, _, clock = make_feed(bars, start)
    for t in pd.date_range(start, day(5), freq="15min", tz="UTC", inclusive="left"):
        step_open(feed, clock, t)
        step_close(feed, clock, t)
    oldest = min(min(rows) for rows in feed._rows.values())
    assert oldest >= day(5) - 3 * DAY - BAR
    with pytest.raises(KeyError):
        feed.bar(day(1))


def test_feed_drives_botloop():
    n_days, start, end = 101, day(95), day(100)
    bars = scaled_bars(n_days)
    store = StubStore()
    feed, client, clock = make_feed(bars, start, store=store)
    strategy = HPTrend(window=60)
    ex = SimulatedExchange(PAPER_CAPITAL, feed.symbols)
    loop = BotLoop(strategy, feed, ex)
    steps = pd.date_range(start, end, freq="15min", tz="UTC", inclusive="left")
    for t in steps:
        clock.set(t)
        feed.wait_open(t)
        loop.on_bar_open(t)
        clock.set(t + BAR)
        feed.close_bar(t)
        loop.on_bar_close(t)

    funding = no_funding(SYMS)
    res = replay(strategy, bars, funding, PAPER_CAPITAL, start, end,
                 targets=loop.recorded_targets)
    assert len(ex.fills) > 0
    assert ex.fills == res.fills
    assert sorted(loop.recorded_targets) == [day(k) for k in range(95, 100)]
    assert loop.recorded_targets == record_targets(strategy, bars, funding, start, end)
    for s in SYMS:
        stored = store.frame(s)
        pd.testing.assert_frame_equal(stored, bars[s].loc[steps], check_freq=False)
    assert not np.isnan(loop.equity_close)


def test_daily_falls_back_to_resampled_bars_when_fetch_fails():
    bars = scaled_bars(4)
    feed, client, clock = make_feed(bars, day(1))
    for t in pd.date_range(day(1), day(2), freq="15min", tz="UTC", inclusive="left"):
        step_open(feed, clock, t)
        step_close(feed, clock, t)
    clock.set(day(2))
    client.fail_candles = len(PRODUCTS)  # every daily refresh call fails
    feed.set_time(day(2))
    for s in SYMS:
        d = feed.daily_history()[s]
        assert d.index[-1] == day(1)
        pd.testing.assert_frame_equal(d.iloc[-1:], _resample(bars[s], "1D").iloc[1:2],
                                      check_freq=False)


def test_missed_open_stored_stale_keeps_parity():
    n_days, start, end = 101, day(95), day(99)
    bars = scaled_bars(n_days)
    store = StubStore()
    feed, client, clock = make_feed(bars, start, store=store)
    strategy = HPTrend(window=60)
    ex = SimulatedExchange(PAPER_CAPITAL, feed.symbols)
    loop = BotLoop(strategy, feed, ex)
    t_miss = day(98)  # a rebalance bar where ETH trades: a missed open delays it
    eth = PRODUCTS["ETHUSDT"]
    steps = pd.date_range(start, end, freq="15min", tz="UTC", inclusive="left")
    for t in steps:
        clock.set(t)
        client.drop = {(eth, t)} if t == t_miss else set()
        feed.wait_open(t)
        loop.on_bar_open(t)
        client.drop = set()  # the final candle does arrive
        clock.set(t + BAR)
        feed.close_bar(t)
        loop.on_bar_close(t)

    row = store.frame("ETHUSDT").loc[t_miss]
    assert bool(row["stale"])
    for c in COLS:
        assert row[c] == bars["ETHUSDT"].loc[t_miss, c]
    assert not store.frame("BTCUSDT").loc[t_miss, "stale"]

    stored = {s: df.copy() for s, df in bars.items()}
    for s in SYMS:
        stored[s].loc[steps] = store.frame(s)
    funding = no_funding(SYMS)
    res = replay(strategy, stored, funding, PAPER_CAPITAL, start, end,
                 targets=loop.recorded_targets)
    assert ex.fills == res.fills
    assert any(f.ts == t_miss + BAR and f.symbol == "ETHUSDT" for f in ex.fills)
    # the stale flag is what keeps parity: the raw bars would trade ETH at t_miss
    raw = replay(strategy, bars, funding, PAPER_CAPITAL, start, end,
                 targets=loop.recorded_targets)
    assert raw.fills != res.fills
