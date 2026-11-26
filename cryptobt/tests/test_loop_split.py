"""The bot loop split into open and close halves, plus pause, flatten and save/restore."""
import json

import numpy as np
import pandas as pd
import pytest

from cryptobt.bot.exchange import SimulatedExchange
from cryptobt.bot.feed import ReplayFeed
from cryptobt.bot.loop import BotLoop, record_targets, replay
from cryptobt.strategies.hp_trend import HPTrend
from tests.synthetic import START, make_bars, make_funding

SYMS = ["BTCUSDT", "ETHUSDT"]
DAY = pd.Timedelta(days=1)
BAR = pd.Timedelta(minutes=15)


def day(k: int) -> pd.Timestamp:
    return START + k * DAY


def no_funding(symbols) -> dict[str, pd.Series]:
    return {s: pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC")) for s in symbols}


def flat_bars(prices: dict[str, float], days: int) -> dict[str, pd.DataFrame]:
    idx = pd.date_range(START, periods=96 * days, freq="15min", tz="UTC")
    out = {}
    for s, p in prices.items():
        px = np.full(len(idx), float(p))
        out[s] = pd.DataFrame({"open": px, "high": px, "low": px, "close": px.copy(),
                               "volume": np.ones(len(idx)), "stale": np.zeros(len(idx), bool)},
                              index=idx)
    return out


def scaled_bars(n_days: int, seed: int = 0) -> dict[str, pd.DataFrame]:
    bars = make_bars(SYMS, "15min", 96 * n_days, seed=seed)
    for s, k in (("BTCUSDT", 800.0), ("ETHUSDT", 20.0)):
        for c in ("open", "high", "low", "close"):
            bars[s][c] = bars[s][c] * k
    return bars


def make_bot(strategy, bars, funding, capital, targets=None):
    feed = ReplayFeed(bars, funding)
    ex = SimulatedExchange(capital, feed.symbols)
    return BotLoop(strategy, feed, ex, targets=targets), feed, ex


def run(bot, steps):
    eq = []
    for t in steps:
        bot.on_bar_open(t)
        bot.on_bar_close(t)
        eq.append(bot.equity_close)
    return eq


def fills(ex):
    return [(f.ts, f.symbol, f.contracts) for f in ex.fills]


def test_step_equals_open_then_close():
    s = HPTrend(window=60)
    bars = make_bars(SYMS, "15min", 96 * 300, seed=5)
    funding = make_funding(SYMS, bars[SYMS[0]].index, seed=5)
    res = replay(s, bars, funding, 1e5, start=day(100), end_exclusive=None)
    bot, feed, ex = make_bot(s, bars, funding, 1e5)
    steps = feed.index[feed.index >= day(100)]
    eq = run(bot, steps)
    assert len(res.fills) > 0
    assert ex.fills == res.fills
    np.testing.assert_array_equal(np.array(eq), res.equity.to_numpy())
    assert ex.fees_paid == res.fees_paid and ex.funding_paid == res.funding_paid


def test_pause_blocks_orders_but_not_lock_flatten():
    bars = flat_bars({"BTCUSDT": 100_000.0}, 4)
    df = bars["BTCUSDT"]
    drop = day(1) + pd.Timedelta(hours=10)  # the 10:00 bar closes 5% lower
    df.loc[drop, "close"] = 95_000.0
    for c in ("open", "high", "low", "close"):
        df.loc[df.index > drop, c] = 95_000.0
    targets = {day(k): {"BTCUSDT": 1.0} for k in range(4)}
    bot, feed, ex = make_bot(None, bars, no_funding(["BTCUSDT"]), 1_000.0, targets)
    idx = feed.index
    run(bot, idx[idx < day(1) + pd.Timedelta(hours=5)])
    assert ex.positions() == {"BTCUSDT": 1}
    bot.paused = True
    run(bot, idx[idx >= day(1) + pd.Timedelta(hours=5)])
    assert fills(ex) == [(day(0), "BTCUSDT", 1), (drop + BAR, "BTCUSDT", -1)]
    assert bot.loss_limit_days == [day(1)]
    assert ex.positions() == {"BTCUSDT": 0}
    # day resets and targets still update while paused; each day's target is recorded
    assert sorted(bot.recorded_targets) == [day(k) for k in range(4)]
    assert bot.target == {"BTCUSDT": 1.0} and bot.pending == {"BTCUSDT"}


def test_pause_defers_rebalance_until_resume():
    bars = flat_bars({"BTCUSDT": 50_000.0, "ETHUSDT": 2_000.0}, 3)
    targets = {day(0): {"BTCUSDT": 0.5, "ETHUSDT": 0.5},
               day(1): {"BTCUSDT": 1.0, "ETHUSDT": 0.0}}
    bot, feed, ex = make_bot(None, bars, no_funding(SYMS), 10_000.0, targets)
    idx = feed.index
    run(bot, idx[idx < day(1)])
    assert ex.positions() == {"BTCUSDT": 10, "ETHUSDT": 25}
    bot.paused = True
    resume = day(1) + pd.Timedelta(hours=6)
    run(bot, idx[(idx >= day(1)) & (idx < resume)])
    assert ex.positions() == {"BTCUSDT": 10, "ETHUSDT": 25}
    assert bot.pending == set(SYMS)
    assert day(1) not in bot.actual_gross
    bot.paused = False
    run(bot, idx[idx >= resume])
    assert fills(ex)[2:] == [(resume, "BTCUSDT", 10), (resume, "ETHUSDT", -25)]
    assert ex.positions() == {"BTCUSDT": 20, "ETHUSDT": 0}
    assert bot.actual_gross[day(1)] == pytest.approx(1.0, abs=0.01)
    assert bot.recorded_targets == targets


def test_request_flatten_closes_at_next_open_then_pauses():
    bars = flat_bars({"BTCUSDT": 50_000.0, "ETHUSDT": 2_000.0}, 3)
    targets = {day(k): {"BTCUSDT": 0.5, "ETHUSDT": 0.5} for k in range(3)}
    bot, feed, ex = make_bot(None, bars, no_funding(SYMS), 10_000.0, targets)
    idx = feed.index
    t_req = day(0) + pd.Timedelta(hours=5)
    run(bot, idx[idx < t_req])
    assert bot.paused is False
    bot.request_flatten()
    run(bot, idx[idx >= t_req])
    assert fills(ex)[2:] == [(t_req, "BTCUSDT", -10), (t_req, "ETHUSDT", -25)]
    assert ex.positions() == {"BTCUSDT": 0, "ETHUSDT": 0}
    assert bot.paused is True and bot.flatten_requested is False
    assert len(ex.fills) == 4  # stays paused: later days' targets place nothing


def test_request_flatten_retries_stale_coin():
    bars = flat_bars({"BTCUSDT": 50_000.0, "ETHUSDT": 2_000.0}, 2)
    t_req = day(0) + pd.Timedelta(hours=5)
    bars["ETHUSDT"].loc[t_req, "stale"] = True
    targets = {day(0): {"BTCUSDT": 0.5, "ETHUSDT": 0.5}}
    bot, feed, ex = make_bot(None, bars, no_funding(SYMS), 10_000.0, targets)
    idx = feed.index
    run(bot, idx[idx < t_req])
    bot.request_flatten()
    run(bot, [t_req])
    assert ex.positions() == {"BTCUSDT": 0, "ETHUSDT": 25}
    assert bot.flatten_requested is True and bot.paused is False
    run(bot, [t_req + BAR])
    assert ex.positions() == {"BTCUSDT": 0, "ETHUSDT": 0}
    assert bot.flatten_requested is False and bot.paused is True
    assert fills(ex)[2:] == [(t_req, "BTCUSDT", -10), (t_req + BAR, "ETHUSDT", -25)]


def test_state_roundtrip_mid_day_resumes_identically():
    s = HPTrend(window=30)
    bars = scaled_bars(60)
    cut_bar = day(50)  # ETH stale here and next bar: it stays pending across the save
    bars["ETHUSDT"].loc[[cut_bar, cut_bar + BAR], "stale"] = True
    funding = make_funding(SYMS, bars[SYMS[0]].index)

    full, feed, ex = make_bot(s, bars, funding, 5_000.0)
    steps = feed.index[feed.index >= day(40)]
    eq_full = run(full, steps)

    first, rest = steps[steps <= cut_bar], steps[steps > cut_bar]
    bot1, _, ex1 = make_bot(s, bars, funding, 5_000.0)
    eq1 = run(bot1, first)
    assert bot1.pending == {"ETHUSDT"}
    blob = json.dumps({"bot": bot1.to_state(), "ex": ex1.to_state()}, allow_nan=False)
    state = json.loads(blob)

    feed2 = ReplayFeed(bars, funding)
    ex2 = SimulatedExchange.from_state(state["ex"])
    bot2 = BotLoop(s, feed2, ex2)
    bot2.restore(state["bot"])
    assert bot2.to_state() == state["bot"]
    assert ex2.to_state() == state["ex"]
    eq2 = run(bot2, rest)

    assert ex2.fills == ex.fills
    assert eq1 + eq2 == eq_full
    assert ex2.fees_paid == pytest.approx(ex.fees_paid, abs=1e-9)
    assert ex2.funding_paid == pytest.approx(ex.funding_paid, abs=1e-9)
    assert bot2.recorded_targets == full.recorded_targets
    assert bot2.actual_gross == full.actual_gross
    assert bot2.intended_gross == full.intended_gross
    assert bot2.untradable_days == full.untradable_days


def test_state_roundtrip_keeps_controls():
    bars = flat_bars({"BTCUSDT": 50_000.0, "ETHUSDT": 2_000.0}, 2)
    bot, _, ex = make_bot(None, bars, no_funding(SYMS), 10_000.0,
                          {day(0): {"BTCUSDT": 0.5, "ETHUSDT": 0.5}})
    run(bot, bars["BTCUSDT"].index[:3])
    bot.paused = True
    bot.request_flatten()
    state = json.loads(json.dumps(bot.to_state(), allow_nan=False))
    bot2, _, _ = make_bot(None, bars, no_funding(SYMS), 10_000.0)
    bot2.restore(state)
    assert bot2.paused is True and bot2.flatten_requested is True
    assert bot2.locked is False and bot2.target == {"BTCUSDT": 0.5, "ETHUSDT": 0.5}


def test_recorded_targets_match_record_targets():
    s = HPTrend(window=30)
    bars = scaled_bars(60)
    bot, feed, _ = make_bot(s, bars, no_funding(SYMS), 5_000.0)
    run(bot, feed.index[feed.index >= day(40)])
    expected = record_targets(s, bars, no_funding(SYMS), day(40), None)
    assert sorted(bot.recorded_targets) == [day(k) for k in range(40, 60)]
    assert bot.recorded_targets == expected
