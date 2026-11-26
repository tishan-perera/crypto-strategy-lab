import pytest

from cryptobt.bot.contracts import fee_usd, round_to_tick, spec_for, target_contracts


def test_spec_for():
    btc = spec_for("BTCUSDT")
    assert (btc.symbol, btc.size, btc.tick) == ("BTCUSDT", 0.01, 5.0)
    with pytest.raises(KeyError):
        spec_for("DOGEUSDT")


def test_fee_usd_minimum_and_rate():
    btc = spec_for("BTCUSDT")  # 0.01 BTC
    assert fee_usd(btc, 1, 77522.6) == pytest.approx(max(775.226 * 2e-4, 0.15) + 0.10)
    assert fee_usd(btc, -3, 77522.6) == pytest.approx(3 * (max(775.226 * 2e-4, 0.15) + 0.10))
    assert fee_usd(spec_for("ETHUSDT"), 2, 2254.54) == pytest.approx(2 * 0.25)
    assert fee_usd(btc, 0, 77522.6) == 0.0


def test_round_to_tick():
    assert round_to_tick(77522.6, 5.0) == 77525.0
    assert round_to_tick(1.25137, 0.0001) == pytest.approx(1.2514)


def test_small_target_rounds_to_zero():
    # 0.3 x $500 = $150 of BTC, under one $775 contract -> 0
    assert target_contracts({"BTCUSDT": 0.3}, 500.0, {"BTCUSDT": 77522.6}) == {"BTCUSDT": 0}


def test_rounds_to_nearest_contract():
    assert target_contracts({"BTCUSDT": 0.9}, 1000.0, {"BTCUSDT": 77522.6}) == {"BTCUSDT": 1}
    assert target_contracts({"BTCUSDT": -1.4}, 1000.0, {"BTCUSDT": 77522.6}) == {"BTCUSDT": -2}


def test_ties_round_away_from_zero():
    # price chosen so w*equity/(size*price) is exactly 0.5 / 1.5 / -0.5
    assert target_contracts({"BTCUSDT": 0.5}, 100.0, {"BTCUSDT": 10000.0}) == {"BTCUSDT": 1}
    assert target_contracts({"BTCUSDT": 1.5}, 100.0, {"BTCUSDT": 10000.0}) == {"BTCUSDT": 2}
    assert target_contracts({"BTCUSDT": -0.5}, 100.0, {"BTCUSDT": 10000.0}) == {"BTCUSDT": -1}


def test_rounding_respects_gross_cap():
    out = target_contracts({"BTCUSDT": 0.9, "ETHUSDT": 0.9}, 500.0,
                           {"BTCUSDT": 77522.6, "ETHUSDT": 2254.54})
    gross = abs(out["BTCUSDT"]) * 775.226 + abs(out["ETHUSDT"]) * 225.454
    assert gross <= 2.0 * 500.0
    assert out == {"BTCUSDT": 0, "ETHUSDT": 2}


def test_nan_weight_or_price_is_zero():
    assert target_contracts({"BTCUSDT": float("nan")}, 1e6, {"BTCUSDT": 77522.6}) == {"BTCUSDT": 0}
    assert target_contracts({"BTCUSDT": 0.5}, 1e6, {"BTCUSDT": float("nan")}) == {"BTCUSDT": 0}
