"""Paper vs replay comparison, the runner's daily comparison and the downtime backfill."""
import json
import math

import pandas as pd
import pytest

import cryptobt.paper.runner as runner_mod
from cryptobt.bot.loop import replay
from cryptobt.config import PAPER_CAPITAL, REPLAY_GAP_ALERT
from cryptobt.paper.compare import compare_paper
from cryptobt.paper.coinbase import MarketDataError
from cryptobt.paper.feed import LiveFeed
from cryptobt.paper.store import PaperStore
from tests.test_paper_feed import PRODUCTS, SYMS, FakeClient, FakeClock, day, no_funding, scaled_bars
from tests.test_paper_runner import SEC, T0, hm, kinds, make_runner, run_until

BAR = pd.Timedelta(minutes=15)


@pytest.fixture(scope="module")
def bars():
    return scaled_bars(101)


# --- compare_paper on the runner's own record --------------------------------------------

def test_identical_when_no_downtime(tmp_path, bars):
    clock = FakeClock(T0)
    runner, client, store = make_runner(tmp_path, bars, clock)
    # Coinbase reports its last settlement; one new settlement at 08:00 on day 96 (the bot
    # is short ETH then), first seen at the 08:15 poll: the replay must charge it too
    eth = PRODUCTS["ETHUSDT"]
    client.funding_value = {eth: (1e-3, hm(95, 10), 3600.0)}
    run_until(runner, clock, hm(96, 8))
    assert runner.exchange.funding_paid == 0
    client.funding_value = {eth: (1e-3, hm(96, 8), 3600.0)}
    run_until(runner, clock, hm(98, 0, 15))  # closes the 23:45 bars of days 95, 96 and 97
    assert runner.state["funding_rates"] == {hm(96, 8, 15).isoformat(): {"ETHUSDT": 1e-3}}
    assert runner.exchange.funding_paid != 0
    assert "downtime" not in kinds(store)
    out = compare_paper(store, store.load_state(), runner.loop.strategy, PAPER_CAPITAL)
    json.dumps(out, allow_nan=False)
    assert out["days"] == 4  # days 95-97 and the first bar of day 98
    assert abs(out["gap_usd"]) <= 1e-9
    assert abs(out["gap_pct"]) <= 1e-9
    assert out["corr"] == pytest.approx(1.0, abs=1e-9)
    assert out["alert"] is False and out["alert_since"] is None
    assert out["days_with_downtime_or_manual"] == 0
    assert [p["date"] for p in out["paper_equity"]] == [r["date"] for r in out["replay_equity"]]
    for p, r in zip(out["paper_equity"], out["replay_equity"]):
        assert p["equity"] == pytest.approx(r["equity"], abs=1e-9)
    # the runner ran it at each 23:45 close; the latest one covers days 95-97
    cmp = runner.state["comparison"]
    assert cmp["days"] == 3 and abs(cmp["gap_usd"]) <= 1e-9


# --- the alert rule on a hand-built record ------------------------------------------------

START = day(95)
BASE_W = {"BTCUSDT": 0.6, "ETHUSDT": -0.4}
D = {k: day(k).strftime("%Y-%m-%d") for k in range(95, 101)}  # 95 -> "2021-04-06", ...


def _record(tmp_path, bars, offsets: dict[str, float], explained=(), last_day: int = 100,
            paper_targets: dict | None = None):
    """A store with the paper period's bars (days 95..last_day) and a state whose daily
    equity is a replay's plus ``offsets`` (date -> dollars). The recorded targets are BASE_W
    every day; ``paper_targets`` (day -> weights) makes the paper trade something else, as a
    bug would."""
    last = day(last_day + 1) - BAR
    targets = {day(d): dict(BASE_W) for d in range(95, last_day + 1)}
    store = PaperStore(tmp_path / "paper")
    window = {s: df[(df.index >= START) & (df.index <= last)] for s, df in bars.items()}
    for s in SYMS:
        store.append_bars(s, window[s])
    res = replay(None, window, no_funding(SYMS), PAPER_CAPITAL, START, last + BAR,
                 targets={**targets, **(paper_targets or {})})
    daily = res.equity.groupby(res.equity.index.normalize()).last()
    series = {d.strftime("%Y-%m-%d"): float(v) + offsets.get(d.strftime("%Y-%m-%d"), 0.0)
              for d, v in daily.items()}
    state = {
        "paper_start": START.isoformat(),
        "last_closed": last.isoformat(),
        "symbols": SYMS,
        "start_capital": PAPER_CAPITAL,
        "equity_series": series,
        "explained_days": sorted(explained),
        "loop": {"recorded_targets": {d.isoformat(): w for d, w in targets.items()}},
    }
    return store, state


LIMIT = REPLAY_GAP_ALERT * PAPER_CAPITAL  # $100 on $5,000
BIG = 1.5 * LIMIT


def _from(k: int, usd: float) -> dict[str, float]:
    """A constant offset from day k to day 100."""
    return {D[d]: usd for d in range(k, 101)}


def test_downtime_explains_gap_no_alert(tmp_path, bars):
    # downtime on day 96 opens a $150 gap that persists: the drift since then is 0
    store, state = _record(tmp_path, bars, _from(96, BIG), explained=[D[96]])
    out = compare_paper(store, state, None, PAPER_CAPITAL)
    assert out["gap_usd"] == pytest.approx(BIG)  # the absolute gap, for the chart
    assert out["gap_pct"] == pytest.approx(BIG / PAPER_CAPITAL)
    assert out["drift_usd"] == pytest.approx(0.0, abs=1e-6)
    assert out["days_with_downtime_or_manual"] == 1
    assert out["alert"] is False and out["alert_since"] is None
    # on the explained day itself (and the day after) there is never an alert
    store, state = _record(tmp_path / "b", bars, {D[100]: BIG}, explained=[D[99]])
    out = compare_paper(store, state, None, PAPER_CAPITAL)
    assert out["alert"] is False


def test_unexplained_gap_alerts(tmp_path, bars):
    store, state = _record(tmp_path, bars, _from(97, BIG))
    out = compare_paper(store, state, None, PAPER_CAPITAL)
    assert out["days"] == 6
    assert out["gap_usd"] == pytest.approx(BIG)
    assert out["drift_usd"] == pytest.approx(BIG)  # no explained day: base is 0
    assert out["alert"] is True
    assert out["alert_since"] == D[97]
    assert out["days_with_downtime_or_manual"] == 0
    # a drift under the threshold never alerts
    store2, state2 = _record(tmp_path / "small", bars, _from(97, 0.5 * LIMIT))
    out = compare_paper(store2, state2, None, PAPER_CAPITAL)
    assert out["alert"] is False and out["alert_since"] is None
    # explained days outside the compared range are not counted
    state["explained_days"] = ["2021-01-01", D[95]]
    out = compare_paper(store, state, None, PAPER_CAPITAL)
    assert out["days_with_downtime_or_manual"] == 1
    assert out["alert"] is True and out["alert_since"] == D[97]


def test_old_downtime_offset_no_false_alert(tmp_path, bars):
    # downtime on day 97 opens a ~2.1% gap, which then wobbles 1.9% <-> 2.1% with no events
    wobble = {D[97]: 105.0, D[98]: 95.0, D[99]: 105.0, D[100]: 95.0}
    store, state = _record(tmp_path, bars, wobble, explained=[D[97]])
    out = compare_paper(store, state, None, PAPER_CAPITAL)
    assert out["drift_usd"] == pytest.approx(0.0, abs=1e-6)  # base: day 98's close (+1 day)
    assert out["alert"] is False
    state["equity_series"][D[100]] += 10.0  # gap 2.1% again on an unexplained day
    out = compare_paper(store, state, None, PAPER_CAPITAL)
    assert out["gap_pct"] > REPLAY_GAP_ALERT
    assert out["drift_usd"] == pytest.approx(10.0)
    assert out["alert"] is False and out["alert_since"] is None


def test_bug_after_downtime_detected(tmp_path, bars):
    # downtime on day 97 (~2.1% gap), then from day 99 the paper trades a target that was
    # never recorded: the replay diverges
    flip = {day(99): {"BTCUSDT": -1.0, "ETHUSDT": 1.0}}
    store, state = _record(tmp_path, bars, _from(97, 105.0), explained=[D[97]], last_day=99,
                           paper_targets=flip)
    out = compare_paper(store, state, None, PAPER_CAPITAL)
    assert abs(out["drift_usd"]) > LIMIT
    assert out["drift_usd"] == pytest.approx(out["gap_usd"] - 105.0)
    assert out["alert"] is True and out["alert_since"] == D[99]
    assert out["days_with_downtime_or_manual"] == 1


def test_missing_stored_bar_is_stale_in_replay(tmp_path, bars):
    store, state = _record(tmp_path, bars, {})
    # drop one stored bar: the comparison must still run, treating it as stale
    path = store._bars_path("BTCUSDT")
    df = store.bars("BTCUSDT")
    df = df.drop(hm(96, 10))
    path.unlink()
    store.append_bars("BTCUSDT", df)
    out = compare_paper(store, state, None, PAPER_CAPITAL)
    assert out["days"] == 6
    assert all(math.isfinite(r["equity"]) for r in out["replay_equity"])


# --- the runner: daily comparison and Needs you -------------------------------------------

def test_runner_snapshot_includes_comparison(tmp_path, bars, monkeypatch):
    clock = FakeClock(hm(95, 22, 7))
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(95, 23, 45))  # 23:45 opened, not closed yet
    assert store.read_snapshot()["comparison"] is None
    run_until(runner, clock, hm(96, 0))  # closes the 23:45 bar
    cmp = store.read_snapshot()["comparison"]
    assert cmp is not None and cmp["days"] == 1
    assert cmp["alert"] is False
    assert "replay_gap" not in [n["kind"] for n in store.read_snapshot()["needs_you"]]
    assert store.load_state()["comparison"] == cmp

    forced = {**cmp, "gap_usd": -123.456, "gap_pct": -0.0247, "drift_usd": -111.111,
              "alert": True, "alert_since": "2021-04-06"}
    calls = []
    monkeypatch.setattr(runner_mod, "compare_paper",
                        lambda *a, **k: (calls.append(a), forced)[1])
    run_until(runner, clock, hm(96, 23, 45))
    assert calls == []  # only once a UTC day's last bar has closed
    run_until(runner, clock, hm(97, 0))
    assert len(calls) == 1
    # run after the 00:00 open (the rebalance is not delayed), covering the completed day
    seen = calls[0][1]
    assert pd.Timestamp(seen["last_opened"]) == hm(97, 0)
    assert pd.Timestamp(seen["last_closed"]) == hm(96, 23, 45)
    assert day(97) in {pd.Timestamp(d) for d in seen["loop"]["recorded_targets"]}
    assert store.load_state()["compare_pending"] is False
    snap = store.read_snapshot()
    assert snap["comparison"]["alert"] is True
    item = [n for n in snap["needs_you"] if n["kind"] == "replay_gap"]
    assert item == [{"kind": "replay_gap",
                     "text": "Paper and replay have drifted apart by $111.11 since the last "
                             "downtime or manual action. This may be a bug."}]


def test_comparison_failure_does_not_crash_runner(tmp_path, bars, monkeypatch):
    clock = FakeClock(hm(95, 22, 7))
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(96, 0))
    before = store.read_snapshot()["comparison"]
    assert before is not None

    def boom(*a, **k):
        raise RuntimeError("replay exploded")

    monkeypatch.setattr(runner_mod, "compare_paper", boom)
    run_until(runner, clock, hm(97, 0, 15))  # passes the day-96 23:45 close
    checks = [e for e in store.events() if e["kind"] == "check" and "error" in e]
    assert len(checks) == 1 and "replay exploded" in checks[0]["error"]
    # the daily target checks still ran (and matched) despite the failed comparison
    assert all(e["target_check"] == "ok" for e in store.events()
               if e["kind"] == "check" and "target_check" in e)
    assert store.read_snapshot()["comparison"] == before
    assert pd.Timestamp(store.load_state()["last_opened"]) == hm(97, 0, 15)


def test_comparison_runs_after_open_not_inside_close(tmp_path, bars, monkeypatch):
    clock = FakeClock(hm(95, 22, 7))
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(95, 23, 45))
    order = []
    orig_open = runner.loop.on_bar_open
    runner.loop.on_bar_open = lambda t: (order.append(("open", t)), orig_open(t))[1]
    real = runner_mod.compare_paper
    monkeypatch.setattr(runner_mod, "compare_paper",
                        lambda *a, **k: (order.append(("compare",)), real(*a, **k))[1])
    run_until(runner, clock, hm(96, 0))
    assert order == [("open", hm(96, 0)), ("compare",)]
    assert runner.state["comparison"]["days"] == 1


def test_comparison_still_runs_when_midnight_open_is_late(tmp_path, bars):
    clock = FakeClock(hm(95, 22, 7))
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(95, 23, 45))
    orig = runner.feed.close_bar

    def slow_close(t):  # an outage at the 23:45 close: the 00:00 open is then skipped
        clock.sleep(180)
        orig(t)

    runner.feed.close_bar = slow_close
    clock.set(hm(96, 0) + SEC)
    assert runner.run_once() is None
    assert pd.Timestamp(store.load_state()["last_opened"]) == hm(95, 23, 45)
    assert runner.state["comparison"] is not None and runner.state["comparison"]["days"] == 1
    assert store.load_state()["compare_pending"] is False


# --- backfill of bars missed during downtime ----------------------------------------------

def test_backfill_stores_missing_bars_without_trading(tmp_path, bars):
    b = {s: df.copy() for s, df in bars.items()}
    zero = hm(95, 11)
    b["ETHUSDT"].loc[zero, "volume"] = 0.0  # no trades in this bar
    now = hm(95, 13) + SEC
    clock = FakeClock(now)
    client = FakeClient(b, clock)
    store = PaperStore(tmp_path / "paper")
    feed = LiveFeed(client, PRODUCTS, store=store, clock=clock, sleep=clock.sleep)
    feed.prime(now)
    gone = hm(95, 11, 30)
    client.drop = {(PRODUCTS["BTCUSDT"], gone)}  # Coinbase never returns this candle
    store.append_bars("ETHUSDT", b["ETHUSDT"].loc[[hm(95, 10, 30)]].assign(stale=True))
    age, received = feed.latest_closed_age_bars(now), dict(feed._received)
    rows = {s: dict(r) for s, r in feed._rows.items()}
    closed, opened = set(feed._closed), set(feed._opened)

    n = feed.backfill(hm(95, 10, 30), hm(95, 13))  # 10 bars, 10:30 to 12:45
    btc, eth = store.bars("BTCUSDT"), store.bars("ETHUSDT")
    grid = pd.date_range(hm(95, 10, 30), hm(95, 13), freq=BAR, inclusive="left")
    assert list(btc.index) == [t for t in grid if t != gone]
    assert list(eth.index) == list(grid)
    assert n == 9 + 9  # BTC misses one candle; ETH's 10:30 was already stored
    assert bool(eth.loc[hm(95, 10, 30), "stale"])  # an existing row is never overwritten
    assert bool(eth.loc[zero, "stale"])
    assert eth.loc[zero, "close"] == eth.loc[zero - BAR, "close"]  # forward-filled
    assert not btc["stale"].any()
    assert btc.loc[hm(95, 12), "close"] == pytest.approx(b["BTCUSDT"].loc[hm(95, 12), "close"])
    # nothing the loop sees changed
    assert feed.latest_closed_age_bars(now) == age and feed._received == received
    assert {s: dict(r) for s, r in feed._rows.items()} == rows
    assert feed._closed == closed and feed._opened == opened
    assert feed.backfill(hm(95, 10, 30), hm(95, 13)) == 0  # idempotent
    client.fail_candles = 10
    assert feed.backfill(hm(95, 8), hm(95, 9)) == 0
    assert not len(store.bars("BTCUSDT").loc[hm(95, 8):hm(95, 9)])


def test_runner_backfills_gap_without_trading_it(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(95, 10, 30))
    clock.set(hm(95, 13) + SEC)  # slept 10:31 to 13:00
    assert runner.run_once() is None
    stored = store.bars("BTCUSDT").index
    gap = pd.date_range(hm(95, 10, 45), hm(95, 13), freq=BAR, inclusive="left")
    assert all(t in stored for t in gap)
    assert not [f for f in runner.exchange.fills if hm(95, 10, 30) < f.ts < hm(95, 13)]
    assert int(store.load_state()["processed_bars"]) == 3
    # the replay trades straight through the gap, the paper bot didn't: the gap is explained
    run_until(runner, clock, hm(96, 0))
    cmp = runner.state["comparison"]
    assert cmp["days_with_downtime_or_manual"] == 1 and cmp["alert"] is False


def test_runner_logs_backfill_failure(tmp_path, bars):
    clock = FakeClock(T0)
    runner, client, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(95, 10, 30))
    orig = client.candles

    def flaky(pid, granularity, start, end):  # only the backfill's range fails
        if granularity == "FIFTEEN_MINUTE" and start == hm(95, 10, 45):
            raise MarketDataError("down")
        return orig(pid, granularity, start, end)

    client.candles = flaky
    clock.set(hm(95, 13) + SEC)  # slept 10:31 to 13:00
    assert runner.run_once() is None
    assert pd.Timestamp(store.load_state()["last_opened"]) == hm(95, 13)  # the bot went on
    checks = [e for e in store.events() if e["kind"] == "check" and e.get("backfill_failed")]
    assert len(checks) == 1
    assert pd.Timestamp(checks[0]["from"]) == hm(95, 10, 45)
    assert pd.Timestamp(checks[0]["to"]) == hm(95, 13)


def test_runner_no_backfill_check_when_backfill_succeeds(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(95, 10, 30))
    clock.set(hm(95, 13) + SEC)
    assert runner.run_once() is None
    assert not [e for e in store.events() if e.get("backfill_failed")]


# --- R17 on the runner's own record: pauses that persist ------------------------------------

def _flipping_targets(strategy, daily, funding):
    """Large targets that flip sign every day, so a book that stops rebalancing drifts far
    from the replay within days."""
    sgn = 1.0 if daily[SYMS[0]].index[-1].day % 2 else -1.0
    return {"BTCUSDT": 0.9 * sgn, "ETHUSDT": -0.9 * sgn}


class EthOutageClient(FakeClient):
    """From ``outage_from`` until ``outage_to``, ETH's final candles never arrive (its opens
    do), so the latest closed candle ages and the runner pauses every coin."""

    outage_from = outage_to = None

    def candles(self, pid, granularity, start, end):
        df = super().candles(pid, granularity, start, end)
        if (granularity == "FIFTEEN_MINUTE" and pid == PRODUCTS["ETHUSDT"]
                and self.outage_from is not None and self.clock.ts() < self.outage_to):
            gone = (df.index >= self.outage_from) & (df.index + BAR <= self.clock.ts())
            df = df[~gone]
        return df


def test_persisting_pause_no_false_alert(tmp_path, bars, monkeypatch):
    monkeypatch.setattr("cryptobt.bot.loop.daily_target", _flipping_targets)
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(95, 10, 30))
    clock.set(hm(95, 10, 35))
    store.enqueue_command("pause")  # day 1; never resumed
    assert runner.run_once() is None
    run_until(runner, clock, hm(99, 0))  # closes the 23:45 bar of day 98
    assert runner.loop.paused
    # no rebalance after the pause (a loss-limit flatten still may, as designed)
    assert not [f for f in runner.exchange.fills if f.ts >= day(96)]
    assert runner.state["explained_days"] == [D[k] for k in range(95, 99)] + [D[99]]
    cmp = runner.state["comparison"]
    assert abs(cmp["gap_pct"]) > REPLAY_GAP_ALERT  # the replay kept rebalancing
    assert cmp["drift_usd"] == pytest.approx(0.0, abs=1e-9)  # today is explained: base = today
    assert cmp["alert"] is False
    assert cmp["days_with_downtime_or_manual"] == 4
    assert "replay_gap" not in [x["kind"] for x in store.read_snapshot()["needs_you"]]


def test_stale_pause_no_false_alert(tmp_path, bars, monkeypatch):
    monkeypatch.setattr("cryptobt.bot.loop.daily_target", _flipping_targets)
    clock = FakeClock(hm(96, 20, 7))
    runner, client, store = make_runner(tmp_path, bars, clock, client_cls=EthOutageClient)
    run_until(runner, clock, hm(96, 23))
    # ETH's final candles stop for 17 hours, across the 00:00 rebalance (long enough that
    # the gap exceeds the alert threshold now that live-open bars are stored not stale)
    client.outage_from, client.outage_to = hm(96, 23), hm(97, 16)
    run_until(runner, clock, hm(97, 15, 45))
    assert "stale" in kinds(store)
    assert not [f for f in runner.exchange.fills if hm(96, 23, 45) <= f.ts <= hm(97, 15, 45)]
    assert not bool(store.bars("BTCUSDT").loc[hm(97, 0), "stale"])  # the replay trades BTC
    # ETH's open was live, only its final candle is missing: stored not stale (close
    # forward-filled), so the replay trades both coins; the stale pause explains the days
    eth = store.bars("ETHUSDT").loc[hm(97, 0)]
    assert not bool(eth["stale"]) and eth["volume"] == 0.0
    run_until(runner, clock, hm(98, 0))  # closes day 97's 23:45 bar
    assert D[96] in runner.state["explained_days"] and D[97] in runner.state["explained_days"]
    assert abs(runner.state["comparison"]["gap_pct"]) > REPLAY_GAP_ALERT  # replay traded BTC
    assert runner.state["comparison"]["alert"] is False
    run_until(runner, clock, hm(99, 0))  # day 98: explained only as the day after
    assert runner.state["comparison"]["alert"] is False
    run_until(runner, clock, hm(100, 0))  # day 99: unexplained, measured from day 98's gap
    cmp = runner.state["comparison"]
    assert cmp["alert"] is False
    assert abs(cmp["drift_usd"]) <= REPLAY_GAP_ALERT * PAPER_CAPITAL
    assert "replay_gap" not in [x["kind"] for x in store.read_snapshot()["needs_you"]]
