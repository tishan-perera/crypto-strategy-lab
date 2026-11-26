import math

import pandas as pd
import pytest

from cryptobt.bot.contracts import round_to_tick
from cryptobt.bot.exchange import Exchange, Fill, OrderRejected, SimulatedExchange

T0 = pd.Timestamp("2025-01-01 00:00", tz="UTC")
T1 = pd.Timestamp("2025-01-01 00:15", tz="UTC")


def test_buy_then_sell_round_trip_costs_fees_and_slippage():
    ex = SimulatedExchange(1000.0, ["BTCUSDT"])
    ex.place_market_order(T0, "BTCUSDT", 1, 50_000.0)
    ex.mark({"BTCUSDT": 50_000.0})
    ex.place_market_order(T1, "BTCUSDT", -1, 50_000.0)
    assert ex.positions() == {"BTCUSDT": 0}
    fees = 2 * (max(500 * 2e-4, 0.15) + 0.10)
    slip = 0.01 * (round_to_tick(50_015.0, 5.0) - round_to_tick(49_985.0, 5.0))
    assert ex.equity() == pytest.approx(1000.0 - fees - slip)
    assert ex.fees_paid == pytest.approx(fees)


def test_mark_to_market_long_and_short():
    ex = SimulatedExchange(1000.0, ["ETHUSDT"], slippage_bps=0.0)
    ex.place_market_order(T0, "ETHUSDT", -2, 2000.0)
    ex.mark({"ETHUSDT": 1900.0})
    assert ex.equity() == pytest.approx(1000.0 - 2 * 0.25 + 2 * 0.1 * 100.0)


def test_flip_realizes_pnl_at_average_entry():
    ex = SimulatedExchange(10_000.0, ["SOLUSDT"], slippage_bps=0.0)
    ex.place_market_order(T0, "SOLUSDT", 2, 100.0)
    ex.place_market_order(T1, "SOLUSDT", -3, 110.0)
    ex.mark({"SOLUSDT": 110.0})
    assert ex.positions() == {"SOLUSDT": -1}
    assert ex.equity() == pytest.approx(10_000.0 + 2 * 5 * 10.0 - ex.fees_paid)


def test_funding_long_pays_positive_rate():
    ex = SimulatedExchange(1000.0, ["BTCUSDT"], slippage_bps=0.0)
    ex.place_market_order(T0, "BTCUSDT", 1, 50_000.0)
    ex.mark({"BTCUSDT": 50_000.0})
    paid = ex.apply_funding({"BTCUSDT": 0.0001})
    assert paid == pytest.approx(500.0 * 0.0001)
    assert ex.funding_paid == pytest.approx(paid)


def test_order_over_venue_leverage_rejected():
    ex = SimulatedExchange(100.0, ["BTCUSDT"])
    with pytest.raises(OrderRejected):
        ex.place_market_order(T0, "BTCUSDT", 3, 50_000.0)
    assert ex.positions() == {"BTCUSDT": 0} and ex.fills == []
    assert ex.fees_paid == 0.0 and ex.equity() == 100.0


def test_simulated_exchange_satisfies_protocol():
    assert isinstance(SimulatedExchange(1.0, ["BTCUSDT"]), Exchange)


def test_zero_contracts_and_unknown_symbol_raise():
    ex = SimulatedExchange(1000.0, ["BTCUSDT"])
    with pytest.raises(ValueError):
        ex.place_market_order(T0, "BTCUSDT", 0, 50_000.0)
    with pytest.raises(KeyError):
        ex.place_market_order(T0, "NOPEUSDT", 1, 100.0)


def test_charge_fees_false_gives_zero_fee():
    ex = SimulatedExchange(1000.0, ["BTCUSDT"], slippage_bps=0.0, charge_fees=False)
    f = ex.place_market_order(T0, "BTCUSDT", 1, 50_000.0)
    assert isinstance(f, Fill) and f.fee == 0.0 and ex.fees_paid == 0.0
    assert ex.equity() == pytest.approx(1000.0)


def test_buys_pay_up_sells_receive_less():
    ex = SimulatedExchange(10_000.0, ["BTCUSDT"])
    b = ex.place_market_order(T0, "BTCUSDT", 1, 50_000.0)
    s = ex.place_market_order(T1, "BTCUSDT", -2, 50_000.0)
    assert b.price > 50_000.0 > s.price


def test_fill_sets_mark_if_never_marked():
    ex = SimulatedExchange(1000.0, ["BTCUSDT"], slippage_bps=0.0, charge_fees=False)
    ex.place_market_order(T0, "BTCUSDT", 1, 50_000.0)
    assert ex.equity() == pytest.approx(1000.0)


def test_funding_ignores_missing_and_nan_and_short_receives():
    ex = SimulatedExchange(1000.0, ["BTCUSDT", "ETHUSDT"], slippage_bps=0.0)
    ex.place_market_order(T0, "BTCUSDT", -1, 50_000.0)
    ex.mark({"BTCUSDT": 50_000.0})
    assert ex.apply_funding({"ETHUSDT": 0.001}) == 0.0
    assert ex.apply_funding({"BTCUSDT": math.nan}) == 0.0
    paid = ex.apply_funding({"BTCUSDT": 0.0001})
    assert paid == pytest.approx(-0.05)
    assert ex.funding_paid == pytest.approx(-0.05)


def test_reducing_order_never_rejected():
    ex = SimulatedExchange(1_000.0, ["BTCUSDT", "ETHUSDT"], slippage_bps=0.0, charge_fees=False)
    ex.place_market_order(T0, "BTCUSDT", 10, 50_000.0)  # $5000 notional
    ex.place_market_order(T0, "ETHUSDT", 20, 2_000.0)  # $4000 notional
    ex.mark({"BTCUSDT": 41_000.0, "ETHUSDT": 2_000.0})  # equity 100; gross 8100 > 10 x 100
    assert ex.equity() == pytest.approx(100.0)
    f = ex.place_market_order(T1, "BTCUSDT", -10, 41_000.0)  # still > 10x after, but reduces
    assert f.contracts == -10 and ex.positions()["BTCUSDT"] == 0
    ex.place_market_order(T1, "ETHUSDT", -1, 2_000.0)  # partial reduce also fills
    assert ex.positions()["ETHUSDT"] == 19
    with pytest.raises(OrderRejected):  # an order that adds gross is still checked
        ex.place_market_order(T1, "ETHUSDT", 1, 2_000.0)
