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
    # Coinbase funding once, inside the 08:00 bar of day 96 (the bot is short ETH then):
    # the replay must charge it too
    client.funding_value = {PRODUCTS["ETHUSDT"]: (1e-3, hm(96, 8, 5))}
    run_until(runner, clock, hm(98, 0, 15))  # closes the 23:45 bars of days 95, 96 and 97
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
LAST = day(98) - BAR  # four full days, 95-98 exclusive of 98 -> days 95, 96, 97
TARGETS = {day(d): {"BTCUSDT": 0.6, "ETHUSDT": -0.4} for d in range(95, 98)}


def _record(tmp_path, bars, offsets: dict[str, float]):
    """A store with the paper period's bars and a state whose daily equity is the replay's
    plus ``offsets`` (date -> dollars)."""
    store = PaperStore(tmp_path / "paper")
    for s in SYMS:
        df = bars[s]
        store.append_bars(s, df[(df.index >= START) & (df.index <= LAST)])
    window = {s: df[(df.index >= START) & (df.index <= LAST)] for s, df in bars.items()}
    res = replay(None, window, no_funding(SYMS), PAPER_CAPITAL, START, LAST + BAR,
                 targets=TARGETS)
    daily = res.equity.groupby(res.equity.index.normalize()).last()
    series = {d.strftime("%Y-%m-%d"): float(v) + offsets.get(d.strftime("%Y-%m-%d"), 0.0)
              for d, v in daily.items()}
    state = {
        "paper_start": START.isoformat(),
        "last_closed": LAST.isoformat(),
        "symbols": SYMS,
        "start_capital": PAPER_CAPITAL,
        "equity_series": series,
        "loop": {"recorded_targets": {d.isoformat(): w for d, w in TARGETS.items()}},
    }
    return store, state


BIG = 1.5 * REPLAY_GAP_ALERT * PAPER_CAPITAL  # $150 on $5,000: above the 2% threshold


def test_downtime_explains_gap_no_alert(tmp_path, bars):
    store, state = _record(tmp_path, bars, {"2021-04-07": BIG, "2021-04-08": BIG})
    store.append_event("downtime", **{"from": hm(96, 13).isoformat(),
                                      "to": hm(96, 15).isoformat(), "missed": 7})
    out = compare_paper(store, state, None, PAPER_CAPITAL)
    assert out["gap_usd"] == pytest.approx(BIG)
    assert out["gap_pct"] == pytest.approx(BIG / PAPER_CAPITAL)
    assert abs(out["gap_pct"]) > REPLAY_GAP_ALERT
    assert out["days_with_downtime_or_manual"] == 1
    assert out["alert"] is False and out["alert_since"] is None


def test_unexplained_gap_alerts(tmp_path, bars):
    store, state = _record(tmp_path, bars, {"2021-04-07": BIG, "2021-04-08": BIG})
    out = compare_paper(store, state, None, PAPER_CAPITAL)
    assert out["days"] == 3
    assert out["gap_usd"] == pytest.approx(BIG)
    assert out["alert"] is True
    assert out["alert_since"] == "2021-04-07"
    assert out["days_with_downtime_or_manual"] == 0
    # a downtime before the breach began does not explain it
    store.append_event("downtime", **{"from": hm(95, 13).isoformat(),
                                      "to": hm(95, 14).isoformat(), "missed": 3})
    out = compare_paper(store, state, None, PAPER_CAPITAL)
    assert out["alert"] is True and out["days_with_downtime_or_manual"] == 1
    # a manual command on the breach's last day does
    store.append_event("command", id="abc", cmd="flatten", at=hm(97, 9).isoformat())
    out = compare_paper(store, state, None, PAPER_CAPITAL)
    assert out["alert"] is False and out["days_with_downtime_or_manual"] == 2
    # a gap under the threshold never alerts
    small = 0.5 * REPLAY_GAP_ALERT * PAPER_CAPITAL
    store2, state2 = _record(tmp_path / "small", bars, {"2021-04-08": small})
    out = compare_paper(store2, state2, None, PAPER_CAPITAL)
    assert out["alert"] is False and out["alert_since"] is None


def test_missing_stored_bar_is_stale_in_replay(tmp_path, bars):
    store, state = _record(tmp_path, bars, {})
    # drop one stored bar: the comparison must still run, treating it as stale
    path = store._bars_path("BTCUSDT")
    df = store.bars("BTCUSDT")
    df = df.drop(hm(96, 10))
    path.unlink()
    store.append_bars("BTCUSDT", df)
    out = compare_paper(store, state, None, PAPER_CAPITAL)
    assert out["days"] == 3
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

    forced = {**cmp, "gap_usd": -123.456, "gap_pct": -0.0247, "alert": True,
              "alert_since": "2021-04-06"}
    calls = []
    monkeypatch.setattr(runner_mod, "compare_paper",
                        lambda *a, **k: (calls.append(a), forced)[1])
    run_until(runner, clock, hm(96, 23, 45))
    assert calls == []  # only at the last bar of a UTC day
    run_until(runner, clock, hm(97, 0))
    assert len(calls) == 1
    snap = store.read_snapshot()
    assert snap["comparison"]["alert"] is True
    item = [n for n in snap["needs_you"] if n["kind"] == "replay_gap"]
    assert item == [{"kind": "replay_gap",
                     "text": "Paper and replay disagree by $123.46 with no downtime or "
                             "manual action to explain it. This may be a bug."}]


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
    checks = [e for e in store.events() if e["kind"] == "check"]
    assert len(checks) == 1 and "replay exploded" in checks[0]["error"]
    assert store.read_snapshot()["comparison"] == before
    assert pd.Timestamp(store.load_state()["last_opened"]) == hm(97, 0, 15)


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
