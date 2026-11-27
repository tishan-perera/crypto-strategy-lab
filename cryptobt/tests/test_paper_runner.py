"""PaperRunner: the wall-clock runner, driven with a fake clock, fake client and a temp store."""
import json
import os

import pandas as pd
import pytest

from cryptobt.bot.loop import replay
from cryptobt.config import COMMAND_POLL_SECONDS, PAPER_CAPITAL, STALE_ALERT_MINUTES
from cryptobt.paper.feed import LiveFeed
from cryptobt.paper.runner import KEEP_DOWNTIME, PaperRunner
from cryptobt.paper.store import PaperStore
from tests.test_paper_feed import PRODUCTS, SYMS, FakeClient, FakeClock, day, no_funding, scaled_bars

BAR = pd.Timedelta(minutes=15)
SEC = pd.Timedelta(seconds=1)
T0 = day(95) + pd.Timedelta(hours=10, minutes=7)  # first start: paper period begins 10:15
P0 = day(95) + pd.Timedelta(hours=10, minutes=15)


def hm(d: int, h: int, m: int = 0) -> pd.Timestamp:
    return day(d) + pd.Timedelta(hours=h, minutes=m)


@pytest.fixture(scope="module")
def bars():
    return scaled_bars(101)


def freeze_file(tmp_path) -> "os.PathLike":
    p = tmp_path / "freeze.json"
    if not p.exists():
        p.write_text(json.dumps({"manifest": {"s1_hp_trend": {
            "params": {"lamb": 100000.0, "window": 60}}}}))
    return p


class VerifyingClient(FakeClient):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.verified: list[dict] = []

    def verify_products(self, expected):
        self.verified.append(dict(expected))
        return dict(expected)


class FinalOutageClient(FakeClient):
    """From ``outage_from`` on, a bar's open is served while it is in progress but its final
    candle never arrives (so opens are known but the latest closed candle ages)."""

    outage_from = None

    def candles(self, pid, granularity, start, end):
        df = super().candles(pid, granularity, start, end)
        if granularity == "FIFTEEN_MINUTE" and self.outage_from is not None:
            now = self.clock.ts()
            gone = (df.index >= self.outage_from) & (df.index + BAR <= now)
            df = df[~gone]
        return df


class HourlyFundingClient(FakeClient):
    """Coinbase's real funding shape: the rate and the LAST hourly settlement time, which
    rolls forward on each hour boundary."""

    rate = 2e-4

    def funding(self, pid):
        self.funding_calls.append(pid)
        return self.rate, self.clock.ts().floor("1h"), 3600.0


def make_runner(tmp_path, bars, clock, store_dir="paper", client_cls=FakeClient, sleep=None,
                keep_awake=False, spawn=None, start=True):
    client = client_cls(bars, clock)
    store = PaperStore(tmp_path / store_dir)
    feed = LiveFeed(client, PRODUCTS, store=store, clock=clock, sleep=clock.sleep)
    kw = {} if spawn is None else {"spawn": spawn}
    runner = PaperRunner(store, feed, clock=clock, sleep=sleep or clock.sleep,
                         keep_awake=keep_awake, freeze_path=freeze_file(tmp_path), **kw)
    if start:
        runner.start()
    return runner, client, store


def run_until(runner, clock, end):
    """Visit every boundary after the clock's time, up to and including ``end``."""
    t = clock.ts().floor(BAR) + BAR
    while t <= end:
        clock.set(max(t + SEC, clock.ts()))
        assert runner.run_once() is None
        t += BAR


def fills_at(runner, t):
    return [f for f in runner.exchange.fills if f.ts == t]


def kinds(store):
    return [e["kind"] for e in store.events()]


def test_paper_matches_replay_without_downtime(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    end = hm(99, 1)  # crosses the 00:00 rebalances of days 98 and 99, which trade
    run_until(runner, clock, end)  # bar `end` is opened; the last closed bar is end - 15m
    assert not fills_at(runner, end)
    stored = {s: store.bars(s) for s in SYMS}
    steps = pd.date_range(P0, end, freq="15min", tz="UTC", inclusive="left")
    for s in SYMS:
        assert list(stored[s].index) == list(steps)
    res = replay(runner.loop.strategy, stored, no_funding(SYMS), PAPER_CAPITAL, P0, end,
                 targets=runner.loop.recorded_targets)
    paper = runner.exchange.fills
    assert paper == res.fills
    stamps = {f.ts for f in paper}
    assert len(stamps) >= 2 and len({t.normalize() for t in stamps}) >= 2
    assert runner.loop.equity_close == res.equity.iloc[-1]
    assert runner.exchange.positions() == res.contracts.iloc[-1].to_dict()
    assert sorted(runner.loop.recorded_targets) == [day(d) for d in range(95, 100)]
    assert kinds(store).count("target") == 5  # one event per new daily target
    assert kinds(store).count("fill") == len(runner.exchange.fills)
    assert "downtime" not in kinds(store)


def test_first_start_enters_at_next_bar(tmp_path, bars):
    clock = FakeClock(T0)
    spawned = []
    runner, client, store = make_runner(tmp_path, bars, clock, client_cls=VerifyingClient,
                                        keep_awake=True, spawn=lambda argv: spawned.append(argv))
    assert spawned == [["caffeinate", "-i", "-w", str(os.getpid())]]
    assert client.verified == [PRODUCTS]
    st = store.load_state()
    assert pd.Timestamp(st["paper_start"]) == P0
    assert runner.exchange.cash == PAPER_CAPITAL
    assert list(runner.exchange.positions()) == SYMS
    assert kinds(store) == ["start"]
    # still before the first boundary: nothing happens, and the past 10:00 open is never used
    clock.set(T0 + pd.Timedelta(minutes=5))
    assert runner.run_once() is None
    assert runner.exchange.fills == []
    run_until(runner, clock, P0)
    assert runner.exchange.fills and all(f.ts == P0 for f in runner.exchange.fills)
    assert any(runner.exchange.positions().values())
    assert sorted(runner.loop.recorded_targets) == [day(95)]
    assert "target" in kinds(store) and "fill" in kinds(store)
    runner.start()  # idempotent: caffeinate is spawned once
    assert len(spawned) == 1


def test_restart_mid_bar_no_double_fill(tmp_path, bars):
    end = hm(98, 1)  # contains the 10:15 entry and the day-98 00:00 rebalance
    ctrl_clock = FakeClock(T0)
    ctrl, _, _ = make_runner(tmp_path, bars, ctrl_clock, store_dir="ctrl")
    run_until(ctrl, ctrl_clock, end)

    clock = FakeClock(T0)
    a, _, store = make_runner(tmp_path, bars, clock, store_dir="a")
    run_until(a, clock, P0)
    n_first = len(fills_at(a, P0))
    assert n_first > 0
    # crash mid-bar 10:15, restart at 10:20 with a fresh feed and client
    clock.set(P0 + pd.Timedelta(minutes=5))
    b, _, _ = make_runner(tmp_path, bars, clock, store_dir="a")
    assert b.run_once() is None
    assert len(fills_at(b, P0)) == n_first  # no second fill at the 10:15 open
    run_until(b, clock, end)
    assert b.exchange.fills == ctrl.exchange.fills
    assert len({f.ts for f in ctrl.exchange.fills}) >= 2
    assert b.exchange.positions() == ctrl.exchange.positions()
    assert b.loop.equity_close == ctrl.loop.equity_close
    assert "downtime" not in kinds(store)
    stored = store.bars("BTCUSDT")
    assert P0 in stored.index  # the bar open at the crash was closed with its final candle


def test_funding_not_double_charged_across_restart(tmp_path, bars):
    end = hm(96, 2)
    ctrl_clock = FakeClock(T0)
    ctrl, _, _ = make_runner(tmp_path, bars, ctrl_clock, store_dir="ctrl",
                             client_cls=HourlyFundingClient)
    run_until(ctrl, ctrl_clock, end)
    assert ctrl.exchange.funding_paid != 0
    charged = sorted(ctrl.state["funding_rates"])
    assert hm(95, 10).isoformat() not in charged  # 10:00 settled before paper day 1
    assert charged[0] == hm(95, 11).isoformat() and len(charged) == 16  # 11:00 .. 02:00

    clock = FakeClock(T0)
    a, _, store = make_runner(tmp_path, bars, clock, store_dir="a",
                              client_cls=HourlyFundingClient)
    run_until(a, clock, hm(95, 12))  # 12:00 settlement charged at the 12:00 open
    paid = a.exchange.funding_paid
    assert store.load_state()["funding_state"]["last_charged"]["ETHUSDT"] == hm(95, 12).isoformat()
    # crash just after the charge; restart at 12:05 with a fresh feed and client
    clock.set(hm(95, 12, 5))
    b, _, _ = make_runner(tmp_path, bars, clock, store_dir="a", client_cls=HourlyFundingClient)
    assert b.feed.last_charged == {s: hm(95, 12) for s in SYMS}
    assert b.exchange.funding_paid == paid
    run_until(b, clock, hm(95, 12, 45))  # 12:15-12:45 still read 12:00: nothing more
    assert b.exchange.funding_paid == paid
    # crash just before the 13:00 settlement: the restart must still charge it once
    clock.set(hm(95, 12, 50))
    c, _, _ = make_runner(tmp_path, bars, clock, store_dir="a", client_cls=HourlyFundingClient)
    run_until(c, clock, end)
    assert sorted(c.state["funding_rates"]) == charged
    assert c.exchange.funding_paid == ctrl.exchange.funding_paid
    assert c.exchange.fills == ctrl.exchange.fills
    assert c.loop.equity_close == ctrl.loop.equity_close
    assert "downtime" not in kinds(store)


def test_skipped_funding_logged_as_check(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock, client_cls=HourlyFundingClient)
    run_until(runner, clock, hm(95, 11))
    clock.set(hm(95, 14) + SEC)  # asleep through the 12:00 and 13:00 settlements
    assert runner.run_once() is None
    checks = [e for e in store.events() if e["kind"] == "check" and "funding_skipped" in e]
    assert sorted((e["symbol"], e["funding_skipped"]) for e in checks) == [
        ("BTCUSDT", 2), ("ETHUSDT", 2)]
    assert runner.state["funding_rates"][hm(95, 14).isoformat()] == {
        s: HourlyFundingClient.rate for s in SYMS}  # the latest settlement, once
    assert hm(95, 13).isoformat() not in runner.state["funding_rates"]


def test_restart_after_gap_logs_downtime(tmp_path, bars):
    clock = FakeClock(T0)
    a, _, store = make_runner(tmp_path, bars, clock)
    run_until(a, clock, P0)
    clock.set(hm(95, 13, 0) + SEC)
    b, _, _ = make_runner(tmp_path, bars, clock)
    calls = []
    orig = b.loop.on_bar_open
    b.loop.on_bar_open = lambda t: (calls.append(t), orig(t))
    assert b.run_once() is None
    assert calls == [hm(95, 13)]
    down = [e for e in store.events() if e["kind"] == "downtime"]
    assert len(down) == 1
    assert pd.Timestamp(down[0]["from"]) == hm(95, 10, 30)
    assert pd.Timestamp(down[0]["to"]) == hm(95, 13)
    assert down[0]["missed"] == 10
    st = store.load_state()
    assert pd.Timestamp(st["last_closed"]) == P0  # the bar open at the crash was closed
    assert pd.Timestamp(st["last_opened"]) == hm(95, 13)


def test_sleep_gap_logged_not_replayed(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    calls = []
    orig = runner.loop.on_bar_open
    runner.loop.on_bar_open = lambda t: (calls.append(t), orig(t))
    run_until(runner, clock, hm(95, 10, 30))
    clock.set(hm(95, 13) + SEC)  # the Mac slept from 10:31 to 13:00
    assert runner.run_once() is None
    assert calls == [P0, hm(95, 10, 30), hm(95, 13)]
    assert not [f for f in runner.exchange.fills if hm(95, 10, 30) < f.ts < hm(95, 13)]
    stored = store.bars("BTCUSDT").index
    # the gap's bars are backfilled for the comparison's replay only: the loop never saw them
    assert [t for t in stored if hm(95, 10, 30) < t < hm(95, 13)] == list(
        pd.date_range(hm(95, 10, 45), hm(95, 13), freq="15min", inclusive="left"))
    assert hm(95, 10, 30) in stored  # closed late, with its stored final candle
    down = [e for e in store.events() if e["kind"] == "downtime"]
    assert len(down) == 1 and down[0]["missed"] == 9
    assert pd.Timestamp(down[0]["from"]) == hm(95, 10, 45)
    assert "stale" not in kinds(store)  # the feed was re-primed on wake
    snap = store.read_snapshot()
    assert snap["stats"]["uptime_pct"] == pytest.approx(100 * 3 / 12)
    assert any(n["kind"] == "downtime" for n in snap["needs_you"])
    # the full gap record rides on the snapshot for the dashboard's downtime bands
    assert snap["downtime_periods"] == [{"from": down[0]["from"], "to": down[0]["to"]}]


def test_downtime_periods_capped(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(95, 10, 30))
    assert store.read_snapshot()["downtime_periods"] == []
    gap = {"from": hm(95, 1).isoformat(), "to": hm(95, 2).isoformat(), "missed": 3}
    runner.state["downtime"] = [dict(gap) for _ in range(KEEP_DOWNTIME)]
    snap = runner.build_snapshot()
    assert len(snap["downtime_periods"]) == KEEP_DOWNTIME == 200
    assert snap["downtime_periods"][0] == {"from": gap["from"], "to": gap["to"]}


def test_late_wake_waits_for_next_boundary(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(95, 10, 30))
    clock.set(hm(95, 13, 7))  # 13:00's open is 7 minutes old: never fill at it
    assert runner.run_once() is None
    assert not fills_at(runner, hm(95, 13))
    st = store.load_state()
    assert pd.Timestamp(st["last_closed"]) == hm(95, 10, 30)
    assert pd.Timestamp(st["last_opened"]) == hm(95, 10, 30)
    run_until(runner, clock, hm(95, 13, 15))
    down = [e for e in store.events() if e["kind"] == "downtime"]
    assert len(down) == 1 and down[0]["missed"] == 10
    assert pd.Timestamp(down[0]["to"]) == hm(95, 13, 15)
    assert pd.Timestamp(store.load_state()["last_opened"]) == hm(95, 13, 15)


def test_sleep_across_midnight_unlocks_and_rebalances(tmp_path, bars):
    clock = FakeClock(hm(95, 22, 7))
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(95, 22, 15))
    assert any(runner.exchange.positions().values())
    runner.loop.locked = True  # as if the 3% limit hit: the next open flattens
    runner.loop.pending = set()
    run_until(runner, clock, hm(95, 22, 30))
    assert not any(runner.exchange.positions().values())
    clock.set(hm(96, 3) + SEC)  # slept through 00:00 UTC
    assert runner.run_once() is None
    assert not runner.loop.locked
    assert day(96) in runner.loop.recorded_targets
    assert fills_at(runner, hm(96, 3))
    assert any(runner.exchange.positions().values())
    assert "downtime" in kinds(store)


def test_commands_applied_in_order(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, P0)
    assert any(runner.exchange.positions().values())
    clock.set(P0 + pd.Timedelta(minutes=5))
    store.enqueue_command("flatten")
    store.enqueue_command("resume")
    assert runner.run_once() is None
    assert store.pending_commands() == []
    cmds = [e["cmd"] for e in store.events() if e["kind"] == "command"]
    assert cmds == ["flatten", "resume"]
    assert runner.loop.flatten_requested and not runner.loop.paused
    st = store.load_state()
    assert st["resume_after_flatten"] is True
    assert len(st["applied_command_ids"]) == 2
    run_until(runner, clock, hm(95, 10, 30))  # flatten at this open, then the deferred resume
    assert fills_at(runner, hm(95, 10, 30))
    assert not any(runner.exchange.positions().values())
    assert not runner.loop.flatten_requested and not runner.loop.paused
    assert store.load_state()["resume_after_flatten"] is False
    run_until(runner, clock, hm(95, 10, 45))  # resumed: re-enters today's target
    assert fills_at(runner, hm(95, 10, 45))
    assert any(runner.exchange.positions().values())


def test_command_already_applied_is_acked_not_reapplied(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    cid = store.enqueue_command("pause")
    runner.state["applied_command_ids"].append(cid)  # applied before a crash, never acked
    assert runner.run_once() is None
    assert not runner.loop.paused
    assert store.pending_commands() == []
    assert "command" not in kinds(store)


def test_stop_saves_and_exits_zero(tmp_path, bars):
    clock = FakeClock(T0)
    sleeps = []
    store_holder = {}

    def sleep(s):
        sleeps.append(s)
        clock.sleep(s)
        if clock.ts() >= hm(95, 10, 40) and not store_holder.get("sent"):
            store_holder["sent"] = store_holder["store"].enqueue_command("stop")

    runner, _, store = make_runner(tmp_path, bars, clock, sleep=sleep, start=False)
    store_holder["store"] = store
    assert runner.run_forever() == 0
    assert sleeps and max(sleeps) <= COMMAND_POLL_SECONDS
    st = store.load_state()
    assert pd.Timestamp(st["last_opened"]) == hm(95, 10, 30)
    assert pd.Timestamp(st["last_closed"]) == P0
    assert store_holder["sent"] in st["applied_command_ids"]
    assert kinds(store)[-1] == "stop"
    assert st["stopped"] is True
    snap = store.read_snapshot()
    assert snap["status"] == "stopped"
    assert any(n["kind"] == "stopped" for n in snap["needs_you"])
    assert store.pending_commands() == []
    # durable: a restart (launchd or otherwise) stays stopped and writes nothing
    n_events = len(store.events())
    again, _, _ = make_runner(tmp_path, bars, clock, start=False)
    assert again.start() == 0
    assert again.run_forever() == 0 and again.run_once() == 0
    assert len(store.events()) == n_events
    assert store.load_state()["stopped"] is True
    # a deliberate start by hand clears it
    manual, _, _ = make_runner(tmp_path, bars, clock, start=False)
    assert manual.start(clear_stop=True) is None
    assert store.load_state()["stopped"] is False
    assert kinds(store)[-1] == "start"
    assert store.read_snapshot()["status"] == "running"


def test_paused_survives_restart(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, P0)
    clock.set(P0 + pd.Timedelta(minutes=3))
    store.enqueue_command("pause")
    assert runner.run_once() is None
    assert runner.loop.paused
    n = len(runner.exchange.fills)
    clock.set(P0 + pd.Timedelta(minutes=8))
    again, _, _ = make_runner(tmp_path, bars, clock)
    assert again.loop.paused
    assert store.read_snapshot()["status"] == "paused"
    run_until(again, clock, hm(96, 1))  # across a new day's target
    assert day(96) in again.loop.recorded_targets
    assert len(again.exchange.fills) == n
    assert store.read_snapshot()["paused"] is True


def test_stale_data_places_no_orders_and_alerts_after_hour(tmp_path, bars):
    D = 97  # in this synthetic data the 00:00 rebalance of day 98 trades
    # control: without the outage the bot rebalances at 00:00
    cclock = FakeClock(hm(D, 22, 7))
    ctrl, _, _ = make_runner(tmp_path, bars, cclock, store_dir="ctrl")
    run_until(ctrl, cclock, hm(D + 1, 0))
    assert fills_at(ctrl, hm(D + 1, 0))

    clock = FakeClock(hm(D, 22, 7))
    runner, client, store = make_runner(tmp_path, bars, clock, client_cls=FinalOutageClient)
    run_until(runner, clock, hm(D, 23))
    client.outage_from = hm(D, 23)  # final candles stop arriving from the 23:00 bar
    run_until(runner, clock, hm(D, 23, 30))
    assert "stale" not in kinds(store)  # latest closed candle 2 bars old: not yet stale
    run_until(runner, clock, hm(D + 1, 0, 30))
    stale = [e for e in store.events() if e["kind"] == "stale"]
    assert len(stale) == 1
    assert not [f for f in runner.exchange.fills if f.ts >= hm(D, 23, 45)]
    assert day(D + 1) in runner.loop.recorded_targets  # day change still happened
    assert not runner.loop.paused  # the temporary pause was restored
    names = [n["kind"] for n in store.read_snapshot()["needs_you"]]
    assert "stale" not in names  # stale since 23:45: 45 minutes
    run_until(runner, clock, hm(D + 1, 0, 45))
    names = [n["kind"] for n in store.read_snapshot()["needs_you"]]
    assert "stale" in names  # STALE_ALERT_MINUTES of continuous staleness
    text = [n["text"] for n in store.read_snapshot()["needs_you"] if n["kind"] == "stale"][0]
    assert "flatten still executes" in text
    assert STALE_ALERT_MINUTES == 60
    client.outage_from = None  # data back: the pending rebalance goes through
    run_until(runner, clock, hm(D + 1, 1, 15))
    assert [f for f in runner.exchange.fills if f.ts >= hm(D + 1, 1)]
    assert "stale" not in [n["kind"] for n in store.read_snapshot()["needs_you"]]
    assert len([e for e in store.events() if e["kind"] == "stale"]) == 1


def test_snapshot_has_required_fields(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(95, 10, 30))
    snap = store.read_snapshot()
    json.dumps(snap, allow_nan=False)
    for k in ("status", "paused", "last_check", "next_check", "next_rebalance", "paper_start",
              "day_n", "equity", "start_capital", "today_return", "loss_limit", "positions",
              "exposure", "target_exposure", "stats", "events", "needs_you",
              "funding_available", "equity_series"):
        assert k in snap, k
    assert snap["downtime_periods"] == []
    for k in ("return", "max_drawdown", "fees_paid", "funding_paid", "loss_limit_days",
              "uptime_pct"):
        assert k in snap["stats"], k
    assert snap["status"] == "running" and snap["paused"] is False
    assert pd.Timestamp(snap["paper_start"]) == P0
    assert pd.Timestamp(snap["next_check"]) == hm(95, 10, 45)
    assert pd.Timestamp(snap["next_rebalance"]) == day(96)
    assert snap["day_n"] == 1
    assert snap["start_capital"] == PAPER_CAPITAL and snap["loss_limit"] == 0.03
    assert set(snap["positions"]) == set(SYMS)
    assert snap["equity"] == pytest.approx(runner.exchange.equity())
    assert snap["exposure"] > 0 and snap["target_exposure"] > 0
    assert snap["stats"]["uptime_pct"] == 100
    assert snap["stats"]["fees_paid"] > 0
    assert snap["needs_you"] == []
    assert len(snap["equity_series"]) == 1 and snap["equity_series"][0]["date"] == "2021-04-06"
    assert snap["events"] and len(snap["events"]) <= 50
    assert set(snap["funding_available"]) == set(SYMS)
    # after every command too
    clock.set(hm(95, 10, 33))
    store.enqueue_command("pause")
    runner.run_once()
    assert store.read_snapshot()["status"] == "paused"


def test_restart_keeps_missed_open_stale(tmp_path, bars):
    clock = FakeClock(T0)
    a, client, store = make_runner(tmp_path, bars, clock)
    run_until(a, clock, hm(95, 10, 30))
    t = hm(95, 10, 45)
    client.drop = {(PRODUCTS["ETHUSDT"], t)}  # ETH's open never arrives at 10:45
    run_until(a, clock, t)
    assert a.feed.bar(t)["ETHUSDT"]["stale"]
    clock.set(t + pd.Timedelta(minutes=5))  # crash; the final candle does arrive later
    b, _, _ = make_runner(tmp_path, bars, clock)
    run_until(b, clock, hm(95, 11))
    row = store.bars("ETHUSDT").loc[t]
    assert bool(row["stale"])  # stored as the loop saw it, so a replay skips it too
    assert not bool(store.bars("BTCUSDT").loc[t, "stale"])


def test_loss_limit_logged_and_flagged(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, P0)
    runner.loop._day_start = runner.exchange.equity() * 1.10  # today's return now below -3%
    run_until(runner, clock, hm(95, 10, 30))
    assert runner.loop.locked
    ev = [e for e in store.events() if e["kind"] == "loss_limit"]
    assert len(ev) == 1 and pd.Timestamp(ev[0]["day"]) == day(95)
    snap = store.read_snapshot()
    assert "loss_limit" in [n["kind"] for n in snap["needs_you"]]
    assert snap["stats"]["loss_limit_days"] == 1
    assert not any(runner.exchange.positions().values())  # flattened at the 10:30 open
    run_until(runner, clock, hm(95, 11))
    assert len([e for e in store.events() if e["kind"] == "loss_limit"]) == 1


def test_events_logged_only_after_state_saved(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    real_save = store.save_state

    def crash(d):
        raise OSError("disk gone")

    store.save_state = crash  # the save after the 10:15 open half fails
    clock.set(P0 + SEC)
    with pytest.raises(OSError):
        runner.run_once()
    assert "fill" not in kinds(store) and "target" not in kinds(store)
    store.save_state = real_save
    cid = store.enqueue_command("pause")
    store.save_state = crash
    with pytest.raises(OSError):
        runner._apply_commands()
    assert "command" not in kinds(store)
    assert [c["id"] for c in store.pending_commands()] == [cid]  # not acked either


def test_close_that_blocks_makes_the_open_late(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, P0)
    orig = runner.feed.close_bar

    def slow_close(t):  # an outage: retries take 3 minutes
        clock.sleep(180)
        orig(t)

    runner.feed.close_bar = slow_close
    clock.set(hm(95, 10, 30) + SEC)
    assert runner.run_once() is None
    st = store.load_state()
    assert pd.Timestamp(st["last_closed"]) == P0
    assert pd.Timestamp(st["last_opened"]) == P0  # 10:30's open was 3 minutes old: not used
    assert not fills_at(runner, hm(95, 10, 30))
    assert pd.Timestamp(store.read_snapshot()["next_check"]) == hm(95, 10, 45)


# --- final-review fixes: late opens, no-target day, failed close, backfill failure ---------

class SlowOpenClient(FakeClient):
    """Bar ``hide_bar``'s candle is not served before the fake clock reaches ``hide_until``."""

    hide_bar = hide_until = None

    def candles(self, pid, granularity, start, end):
        df = super().candles(pid, granularity, start, end)
        if (granularity == "FIFTEEN_MINUTE" and self.hide_until is not None
                and self.clock.ts() < self.hide_until):
            df = df[df.index != self.hide_bar]
        return df


def test_late_arriving_open_not_filled(tmp_path, bars):
    clock = FakeClock(T0)
    jumped = []

    def sleep(s):  # the Mac sleeps for two hours during wait_open's first poll pause
        if not jumped and clock.ts() >= P0:
            jumped.append(1)
            clock.now += 2 * 3600
        else:
            clock.sleep(s)

    runner, client, store = make_runner(tmp_path, bars, clock, client_cls=SlowOpenClient,
                                        sleep=sleep)
    runner.feed._sleep = sleep
    client.hide_bar, client.hide_until = P0, P0 + 3 * SEC  # the first poll misses the candle
    clock.set(P0 + SEC)
    assert runner.run_once() is None
    assert jumped  # the candle exists by now, but its open is two hours old
    assert not fills_at(runner, P0), "filled at an open two hours in the past"
    assert runner.exchange.fills == []
    assert all(bool(r["stale"]) and pd.isna(r["open"]) for r in runner.feed.bar(P0).values())
    assert "stale" in kinds(store)
    # the next boundary closes P0: the stored row is stale, so a replay skips it too
    run_until(runner, clock, clock.ts().floor(BAR) + BAR)
    for s in SYMS:
        assert bool(store.bars(s).loc[P0, "stale"])
    assert "downtime" in kinds(store)


def test_open_accepted_within_deadline(tmp_path, bars):
    clock = FakeClock(T0)
    runner, client, store = make_runner(tmp_path, bars, clock, client_cls=SlowOpenClient)
    client.hide_bar, client.hide_until = P0, P0 + 100 * SEC  # arrives 100 s after the open
    clock.set(P0 + 70 * SEC)  # a slow start, still inside LATE_OPEN_SECONDS
    assert runner.run_once() is None
    assert fills_at(runner, P0)
    assert all(not r["stale"] for r in runner.feed.bar(P0).values())
    assert not [e for e in store.events() if e.get("late_open")]


def test_runner_rechecks_lateness_after_wait_open(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    orig = runner.feed.wait_open

    def slow_wait(t):  # the feed accepts the open, then something blocks for 5 minutes
        orig(t)
        clock.sleep(300)

    runner.feed.wait_open = slow_wait
    clock.set(P0 + SEC)
    assert runner.run_once() is None
    assert not fills_at(runner, P0)
    late = [e for e in store.events() if e["kind"] == "check" and e.get("late_open")]
    assert len(late) == 1 and pd.Timestamp(late[0]["bar"]) == P0
    runner.feed.wait_open = orig
    run_until(runner, clock, hm(95, 10, 45))
    for s in SYMS:
        assert bool(store.bars(s).loc[P0, "stale"])


def test_blocking_prep_runs_before_open_poll(tmp_path, bars):
    clock = FakeClock(hm(95, 23, 52))
    runner, client, _ = make_runner(tmp_path, bars, clock)
    order = []
    orig_candles, orig_funding = client.candles, client.funding
    client.candles = lambda pid, g, s, e: (order.append(("candles", g, s)),
                                           orig_candles(pid, g, s, e))[1]
    client.funding = lambda pid: (order.append(("funding",)), orig_funding(pid))[1]
    b = day(96)
    clock.set(b + SEC)
    assert runner.run_once() is None
    first_poll = order.index(("candles", "FIFTEEN_MINUTE", b))
    assert any(o[:2] == ("candles", "ONE_DAY") for o in order[:first_poll])  # daily refresh
    assert ("funding",) in order[:first_poll]
    assert all(o[0] == "candles" and o[1] == "FIFTEEN_MINUTE" for o in order[first_poll:])


class MissingDayClient(FakeClient):
    """Coinbase never serves the daily candle of ``missing_day``."""

    missing_day = None

    def candles(self, pid, granularity, start, end):
        df = super().candles(pid, granularity, start, end)
        if granularity == "ONE_DAY" and self.missing_day is not None:
            df = df[df.index != self.missing_day]
        return df


def test_no_target_day_logged_and_explained(tmp_path, bars):
    clock = FakeClock(hm(96, 22, 7))
    runner, client, store = make_runner(tmp_path, bars, clock, client_cls=MissingDayClient)
    run_until(runner, clock, hm(96, 23, 45))
    client.missing_day = day(96)  # day 97's target needs day 96's candle
    runner.feed._rows = {s: {} for s in SYMS}  # and no 15-minute fallback either
    run_until(runner, clock, hm(97, 0, 15))
    assert day(97) not in runner.loop.recorded_targets
    d = day(97).strftime("%Y-%m-%d")
    checks = [e for e in store.events() if e["kind"] == "check" and "no_target_day" in e]
    assert [e["no_target_day"] for e in checks] == [d]  # once, at the day's first open
    assert d in runner.state["explained_days"]


def test_failed_close_on_traded_bar_keeps_parity(tmp_path, bars):
    clock = FakeClock(T0)
    runner, client, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, P0)
    assert fills_at(runner, P0)  # P0 traded
    client.fail_candles = 8  # every close_bar fetch for P0 fails (2 symbols x 4 tries)
    end = hm(96, 1)
    run_until(runner, clock, end)
    for s in SYMS:
        row = store.bars(s).loc[P0]
        assert not bool(row["stale"])  # the open was live: the loop could trade
        assert row["volume"] == 0.0
        assert row["close"] == bars[s].loc[P0 - 2 * BAR, "close"]  # forward-filled
    stored = {s: store.bars(s) for s in SYMS}
    res = replay(runner.loop.strategy, stored, no_funding(SYMS), PAPER_CAPITAL, P0, end,
                 targets=runner.loop.recorded_targets)
    assert runner.exchange.fills == res.fills
    assert runner.loop.equity_close == res.equity.iloc[-1]
    assert "downtime" not in kinds(store)


class MidnightDailyOutage(FakeClient):
    """Coinbase fails every ONE_DAY request in the first ``minutes`` of ``fail_day``, then
    recovers (a short outage right at the 00:00 UTC rebalance)."""

    fail_day = None
    minutes = 5

    def candles(self, pid, granularity, start, end):
        now = self.clock.ts()
        if granularity == "ONE_DAY":
            self.daily_calls = getattr(self, "daily_calls", 0) + 1
        if (granularity == "ONE_DAY" and self.fail_day is not None
                and self.fail_day <= now < self.fail_day + pd.Timedelta(minutes=self.minutes)):
            from cryptobt.paper.coinbase import MarketDataError
            raise MarketDataError("transient outage")
        return super().candles(pid, granularity, start, end)


def test_midnight_outage_takes_target_at_next_bar(tmp_path, bars):
    # started mid-afternoon, so yesterday's 96 bars are not all in memory for a fallback
    clock = FakeClock(hm(96, 14, 7))
    runner, client, store = make_runner(tmp_path, bars, clock, client_cls=MidnightDailyOutage)
    client.fail_day = day(97)
    run_until(runner, clock, hm(97, 0, 30))
    assert day(97) in runner.loop.recorded_targets  # taken at 00:15, once Coinbase is back
    d = day(97).strftime("%Y-%m-%d")
    checks = [e for e in store.events() if e["kind"] == "check" and "no_target_day" in e]
    assert [e["no_target_day"] for e in checks] == [d]  # the 00:00 miss is still logged
    assert d in runner.state["explained_days"]  # and the late rebalance is explained
    targets = [e for e in store.events() if e["kind"] == "target"]
    assert targets[-1]["day"] == day(97).isoformat()
    want = runner.loop.recorded_targets[day(97)]
    assert any(w != 0 for w in want.values())
    assert not runner.loop.pending  # the 00:15 open placed (or kept) every coin's order


def test_daily_retry_is_one_request_per_bar(tmp_path, bars):
    clock = FakeClock(hm(96, 14, 7))
    runner, client, store = make_runner(tmp_path, bars, clock, client_cls=MidnightDailyOutage)
    client.fail_day = day(97)
    client.minutes = 24 * 60  # Coinbase never serves day 96's candle on day 97
    run_until(runner, clock, hm(97, 0, 0))
    n0 = client.daily_calls
    run_until(runner, clock, hm(97, 1, 0))  # four more bars
    n1 = client.daily_calls
    assert n1 - n0 == 4 * len(SYMS)  # one daily request per symbol per bar, never more
    assert day(97) not in runner.loop.recorded_targets


# --- independent target check -------------------------------------------------------------

def test_target_check_matches_after_an_hour(tmp_path, bars):
    clock = FakeClock(hm(96, 22, 7))
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(97, 0, 45))
    assert runner.state.get("target_check") is None or \
        runner.state["target_check"]["day"] != day(97).isoformat()  # not before 01:00
    run_until(runner, clock, hm(97, 1, 15))
    tc = runner.state["target_check"]
    assert tc["day"] == day(97).isoformat() and tc["ok"] is True
    assert tc["max_abs_diff"] < 1e-9
    assert not [n for n in store.read_snapshot()["needs_you"] if n["kind"] == "target_mismatch"]
    checks = [e for e in store.events() if e["kind"] == "check" and "target_check" in e
              and e["day"] == day(97).isoformat()]
    assert len(checks) == 1  # once per target day


def test_target_check_flags_a_wrong_target(tmp_path, bars):
    clock = FakeClock(hm(96, 22, 7))
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(97, 0, 15))
    rec = runner.loop.recorded_targets[day(97)]
    runner.loop.recorded_targets[day(97)] = {s: -w if w else 0.5 for s, w in rec.items()}
    run_until(runner, clock, hm(97, 1, 15))
    tc = runner.state["target_check"]
    assert tc["ok"] is False and (tc["sign_flip"] or tc["max_abs_diff"] > 0.01)
    kinds_ = [n["kind"] for n in store.read_snapshot()["needs_you"]]
    assert "target_mismatch" in kinds_


def test_target_check_failure_never_stops_the_bot(tmp_path, bars):
    clock = FakeClock(hm(96, 22, 7))
    runner, client, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, hm(97, 0, 45))
    real = client.candles

    def daily_down(pid, g, start, end):
        if g == "ONE_DAY":
            from cryptobt.paper.coinbase import MarketDataError
            raise MarketDataError("down")
        return real(pid, g, start, end)
    client.candles = daily_down
    run_until(runner, clock, hm(97, 1, 30))  # no exception; the check retries each bar
    errs = [e for e in store.events() if e["kind"] == "check" and "target check failed" in str(e.get("error", ""))]
    assert errs
    client.candles = real
    run_until(runner, clock, hm(97, 1, 45))
    assert runner.state["target_check"]["ok"] is True


def test_runner_records_running_commit(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock, start=False)
    runner._code_commit = lambda: "f" * 40
    runner.start()
    assert store.read_snapshot()["code_commit"] == "f" * 40
    assert store.events()[-1]["code_commit"] == "f" * 40


def test_snapshot_positions_detail(tmp_path, bars):
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock)
    run_until(runner, clock, P0 + BAR)
    rows = {r["symbol"]: r for r in store.read_snapshot()["positions_detail"]}
    assert set(rows) == set(SYMS)
    ex = runner.exchange.to_state()
    for s, r in rows.items():
        assert r["contracts"] == ex["positions"][s]
        if r["contracts"]:
            assert r["entry"] == ex["entries"][s] and r["mark"] == ex["marks"][s]
            from cryptobt.bot.contracts import spec_for
            assert abs(r["unrealized_usd"] - r["contracts"] * spec_for(s).size
                       * (r["mark"] - r["entry"])) < 1e-9
        assert abs(round(r["ideal_contracts"]) - r["contracts"]) <= 1  # rounding, then the cap
