import numpy as np
import pandas as pd
import pytest

import cryptobt.bot.loop as loop
from cryptobt.bot.exchange import SimulatedExchange
from cryptobt.bot.loop import ReplayResult, record_targets, replay
from cryptobt.data.load import _resample
from cryptobt.engine.backtest import CostModel, run_backtest
from cryptobt.pipeline import size_weights
from cryptobt.strategies.hp_trend import HPTrend
from tests.synthetic import START, make_bars

SYMS = ["BTCUSDT", "ETHUSDT"]
DAY = pd.Timedelta(days=1)
BAR = pd.Timedelta(minutes=15)


def day(k: int) -> pd.Timestamp:
    """UTC midnight of day k (day 0 is the first day of the synthetic data)."""
    return START + k * DAY


def no_funding(symbols) -> dict[str, pd.Series]:
    return {s: pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC")) for s in symbols}


def flat_bars(prices: dict[str, float], days: int) -> dict[str, pd.DataFrame]:
    """Constant-price 15-minute bars, all fresh."""
    idx = pd.date_range(START, periods=96 * days, freq="15min", tz="UTC")
    out = {}
    for s, p in prices.items():
        px = np.full(len(idx), float(p))
        out[s] = pd.DataFrame({"open": px, "high": px, "low": px, "close": px.copy(),
                               "volume": np.ones(len(idx)), "stale": np.zeros(len(idx), bool)},
                              index=idx)
    return out


def scaled_bars(n_days: int, seed: int = 0) -> dict[str, pd.DataFrame]:
    """make_bars at 15 minutes, rescaled so one contract is worth roughly $800 BTC / $200 ETH."""
    bars = make_bars(SYMS, "15min", 96 * n_days, seed=seed)
    for s, k in (("BTCUSDT", 800.0), ("ETHUSDT", 20.0)):
        for c in ("open", "high", "low", "close"):
            bars[s][c] = bars[s][c] * k
    return bars


def const_targets(weights: dict[str, float], days) -> dict[pd.Timestamp, dict[str, float]]:
    return {day(k): dict(weights) for k in days}


@pytest.fixture(scope="module")
def strategy_run():
    s = HPTrend(window=30)
    bars = scaled_bars(60)
    res = replay(s, bars, no_funding(SYMS), 5_000.0, start=day(40), end_exclusive=None)
    return s, bars, res


def test_whole_contracts_only(strategy_run):
    _, _, res = strategy_run
    assert isinstance(res, ReplayResult)
    assert len(res.fills) > 0
    assert np.issubdtype(res.contracts.to_numpy().dtype, np.integer)
    assert (res.contracts != 0).to_numpy().any()
    for f in res.fills:
        assert type(f.contracts) is int and f.contracts != 0


def test_orders_only_on_change():
    bars = flat_bars({"BTCUSDT": 50_000.0, "ETHUSDT": 2_000.0}, 5)
    res = replay(None, bars, no_funding(SYMS), 10_000.0, start=day(0), end_exclusive=None,
                 targets=const_targets({"BTCUSDT": 0.5, "ETHUSDT": 0.5}, range(5)))
    assert sorted(f.symbol for f in res.fills) == SYMS
    assert res.contracts.iloc[-1].to_dict() == {"BTCUSDT": 10, "ETHUSDT": 25}


def test_untradable_days_counted():
    bars = flat_bars({"BTCUSDT": 77_500.0}, 5)
    res = replay(None, bars, no_funding(["BTCUSDT"]), 500.0, start=day(0), end_exclusive=None,
                 targets=const_targets({"BTCUSDT": 0.1}, range(5)))
    assert res.fills == []
    assert (res.contracts == 0).to_numpy().all()
    assert res.untradable_days == 5
    assert res.intended_gross.tolist() == pytest.approx([0.1] * 5)
    assert res.actual_gross.tolist() == [0.0] * 5


def test_loss_limit_fires_intraday_and_resumes():
    bars = flat_bars({"BTCUSDT": 100_000.0}, 4)
    df = bars["BTCUSDT"]
    drop = day(1) + pd.Timedelta(hours=10)  # the 10:00 bar closes 5% lower
    df.loc[drop, "close"] = 95_000.0
    for c in ("open", "high", "low", "close"):
        df.loc[df.index > drop, c] = 95_000.0
    df.loc[day(2), "stale"] = True  # the first bar of day 3 is stale
    res = replay(None, bars, no_funding(["BTCUSDT"]), 1_000.0, start=day(0), end_exclusive=None,
                 targets=const_targets({"BTCUSDT": 1.0}, range(4)))
    c = res.contracts["BTCUSDT"]
    assert (c[day(0):drop] == 1).all()
    assert (c[drop + 2 * BAR: day(2) - BAR] == 0).all()  # flat 10:30 to 23:45
    assert c[drop + BAR] == 0  # flattened at the 10:15 open
    assert c[day(2)] == 0 and c[day(2) + BAR] == 1  # re-entered at the first fresh bar
    assert [(f.ts, f.contracts) for f in res.fills] == [
        (day(0), 1), (drop + BAR, -1), (day(2) + BAR, 1)]
    assert res.loss_limit_days == 1


def test_stale_bar_defers_order():
    bars = flat_bars({"BTCUSDT": 50_000.0, "ETHUSDT": 2_000.0}, 3)
    bars["ETHUSDT"].loc[day(1), "stale"] = True
    res = replay(None, bars, no_funding(SYMS), 10_000.0, start=day(0), end_exclusive=None,
                 targets={day(1): {"BTCUSDT": 0.5, "ETHUSDT": 0.5}})
    ts = {f.symbol: f.ts for f in res.fills}
    assert len(res.fills) == 2
    assert ts == {"BTCUSDT": day(1), "ETHUSDT": day(1) + BAR}


def test_gross_cap_after_rounding():
    # $1000 on ~$800 BTC and ~$200 ETH contracts: 1.3x BTC rounds up and must be trimmed.
    bars = scaled_bars(10, seed=1)
    res = replay(None, bars, no_funding(SYMS), 1_000.0, start=day(0), end_exclusive=None,
                 targets=const_targets({"BTCUSDT": 1.3, "ETHUSDT": 0.7}, range(10)))
    assert len(res.actual_gross) == 10
    assert (res.actual_gross <= 2.0 + 1e-9).all()
    assert (res.actual_gross > 0).all()
    assert res.intended_gross.tolist() == pytest.approx([2.0] * 10)


def test_replay_no_lookahead(strategy_run):
    s, bars, res = strategy_run
    cut = day(50) + pd.Timedelta(hours=5, minutes=30)
    rng = np.random.default_rng(7)
    altered = {}
    for sym, df in bars.items():
        df = df.copy()
        late = df.index > cut
        n = int(late.sum())
        for c in ("open", "high", "low", "close"):
            df.loc[late, c] = df["close"].iloc[0] * rng.uniform(0.2, 5.0, n)
        df.loc[late, "stale"] = rng.random(n) < 0.3
        altered[sym] = df
    res2 = replay(s, altered, no_funding(SYMS), 5_000.0, start=day(40), end_exclusive=None)
    before = [f for f in res.fills if f.ts <= cut]
    assert before and before == [f for f in res2.fills if f.ts <= cut]
    pd.testing.assert_series_equal(res.equity[:cut], res2.equity[:cut])
    assert not res.equity.equals(res2.equity)


def test_recorded_targets_reused(strategy_run):
    s, bars, res = strategy_run
    targets = record_targets(s, bars, no_funding(SYMS), day(40), None)
    assert sorted(targets) == [day(k) for k in range(40, 60)]
    res2 = replay(s, bars, no_funding(SYMS), 5_000.0, start=day(40), end_exclusive=None,
                  targets=targets)
    assert res2.fills == res.fills
    pd.testing.assert_series_equal(res2.equity, res.equity)
    pd.testing.assert_frame_equal(res2.contracts, res.contracts)
    pd.testing.assert_series_equal(res2.actual_gross, res.actual_gross)


def test_end_exclusive_limits_steps(strategy_run):
    s, bars, _ = strategy_run
    res = replay(s, bars, no_funding(SYMS), 5_000.0, start=day(40), end_exclusive=day(42))
    assert res.equity.index[0] == day(40) and res.equity.index[-1] == day(42) - BAR
    assert list(res.daily_returns.index) == [day(40), day(41)]
    assert res.daily_returns.iloc[0] == pytest.approx(res.equity[day(41) - BAR] / 5_000.0 - 1)


def test_large_capital_tracks_harness(monkeypatch):
    s = HPTrend(window=60)
    bars15 = make_bars(SYMS, "15min", 96 * 500, seed=3)
    daily = {k: _resample(v, "1D") for k, v in bars15.items()}
    weights = size_weights(s, s.signals(daily, {}), daily)
    harness = run_backtest(weights, daily, {}, CostModel(0.0, 0.0), "1D", daily_loss_limit=1.0)
    monkeypatch.setattr(loop, "DAILY_LOSS_LIMIT", 1.0)
    res = replay(s, bars15, no_funding(SYMS), 1e9, start=day(199), end_exclusive=None,
                 exchange_factory=lambda cash, syms: SimulatedExchange(
                     cash, syms, slippage_bps=0, charge_fees=False))
    # Days 200..498: the harness books 0 on its last bar (day 499 has no next open).
    # The residual gap is tick rounding ($5 BTC tick on ~$100-200 synthetic prices).
    days = [day(k) for k in range(200, 499)]
    a, b = res.daily_returns.reindex(days), harness.returns.reindex(days)
    assert a.notna().all() and b.notna().all()
    assert a.corr(b) >= 0.99
