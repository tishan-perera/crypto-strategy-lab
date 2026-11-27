"""Research payload for the dashboard's Strategy Lab views: real files only, never invented."""
import json
import shutil
from pathlib import Path

from cryptobt import config
from cryptobt.dashboard import research

FIXTURES = Path(__file__).parent / "fixtures" / "dashboard"


def _cache(tmp_path):
    root = tmp_path / "data_cache"
    for sym, months in {"BTCUSDT": ["2021-01", "2021-02", "2026-10"],
                        "ETHUSDT": ["2021-01"]}.items():
        d = root / "klines" / sym
        d.mkdir(parents=True)
        for m in months:
            (d / f"{sym}-15m-{m}.zip").write_bytes(b"")
        (d / "README.txt").write_text("not a month")
        (d / f"{sym}-15m-2020-01.zip.part").write_bytes(b"")  # partial download: not a month
    return root


def test_research_payload_from_real_state_shape(tmp_path):
    state = tmp_path / "state"
    shutil.copytree(FIXTURES, state)
    p = research.payload(state, data_cache=_cache(tmp_path))
    json.dumps(p, allow_nan=False)  # serializable as-is

    ov = p["overview"]
    stages = {s["id"]: s["status"] for s in ov["stages"]}
    assert all(v == "done" for v in stages.values()), stages
    assert ov["headline"]["s1_hp_trend"]["label"] == "pass"
    assert ov["headline"]["s1_hp_trend"]["passed"] is True
    assert ov["headline"]["combination"]["label"] == "pass"
    assert ov["headline"]["s1_hp_trend"]["values"]["holdout_total_return"] == (
        json.loads((FIXTURES / "holdout_verdicts.json").read_text())
        ["s1_hp_trend"]["values"]["holdout_total_return"])

    st = p["strategies"]
    rows = {r["name"]: r for r in st["rows"]}
    assert set(rows) == {"s1_hp_trend", "s2_knn", "s4_pairs_xrp_btc"}
    assert rows["s1_hp_trend"]["status"] == "validated"
    assert rows["s1_hp_trend"]["params"] == {"lamb": 10.0, "window": 7}
    assert rows["s1_hp_trend"]["n_variants"] == 3
    assert rows["s2_knn"]["n_variants"] == 2
    assert rows["s4_pairs_xrp_btc"]["n_variants"] == 0
    assert rows["s2_knn"]["validation"]["checks"]["profitable"] is False
    assert st["combination"]["weights"]["s1_hp_trend"] == 0.6

    v = {r["name"]: r for r in p["verdict"]["rows"]}
    assert v["s1_hp_trend"]["checks"]["survives_2x"] is True
    assert v["buyhold_btc"]["label"] == "baseline"

    d = p["data"]
    assert d["symbols"]["BTCUSDT"]["months"] == ["2021-01", "2021-02", "2026-10"]
    assert d["symbols"]["BTCUSDT"]["first"] == "2021-01"
    assert d["symbols"]["BTCUSDT"]["last"] == "2026-10"
    assert d["symbols"]["ETHUSDT"]["n_months"] == 1
    assert d["basis"]["symbols"]["BTC"]["product_id"] == "BTC-TEST"

    c = p["costs_risk"]
    assert c["taker_fee_bps"] == config.TAKER_FEE_BPS
    assert c["slippage_bps"] == config.SLIPPAGE_BPS
    assert c["target_vol"] == config.TARGET_VOL and c["gross_cap"] == config.GROSS_CAP
    assert c["daily_loss_limit"] == config.DAILY_LOSS_LIMIT
    assert c["max_drawdown_limit"] == config.MAX_DRAWDOWN_LIMIT
    assert c["cost_stress_multiplier"] == config.COST_STRESS_MULTIPLIER

    r = p["readiness"]
    assert r["min_capital"] == 200.0
    assert r["drawdown_500_ok"] is True and r["reference_tracks"] is True
    assert r["capital_grid"] == [100.0, 200.0, 400.0]
    assert r["runs"] and r["tracking_definition"]
    assert len(r["checklist"]) == 8
    assert all(item["status"] == "todo" and item["text"] for item in r["checklist"])


def test_research_missing_files_are_none(tmp_path):
    p = research.payload(tmp_path / "empty", data_cache=tmp_path / "no_cache")
    assert p["strategies"] is None
    assert p["verdict"] is None
    assert p["data"] is None
    assert p["readiness"] is None
    assert p["overview"]["headline"] is None
    assert all(s["status"] == "todo" for s in p["overview"]["stages"])
    assert p["costs_risk"]["gross_cap"] == config.GROSS_CAP  # config is always there


def test_research_unreadable_files_are_none(tmp_path):
    state = tmp_path / "state"
    shutil.copytree(FIXTURES, state)
    (state / "selected.json").write_text("{torn")
    (state / "holdout_verdicts.json").write_bytes(b"\xff\xfe")
    (state / "replay.json").write_text("[1, 2]")  # wrong shape
    p = research.payload(state, data_cache=tmp_path / "no_cache")
    assert p["strategies"] is None
    assert p["verdict"] is None
    assert p["readiness"] is None
    assert p["overview"]["headline"] is None
    # basis.json alone still gives a data section, without inventing coverage
    assert p["data"]["symbols"] is None and p["data"]["basis"]["status"] == "ok"


def test_research_variants_missing_gives_none_counts(tmp_path):
    state = tmp_path / "state"
    shutil.copytree(FIXTURES, state)
    (state / "variants.jsonl").unlink()
    rows = research.payload(state, data_cache=tmp_path / "x")["strategies"]["rows"]
    assert all(r["n_variants"] is None for r in rows)


def test_research_nan_becomes_none(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "holdout_verdicts.json").write_text(
        '{"s1_hp_trend": {"label": "pass", "passed": true, "values": {"x": NaN}}}')
    p = research.payload(state, data_cache=tmp_path / "x")
    assert p["verdict"]["rows"][0]["values"]["x"] is None
    json.dumps(p, allow_nan=False)


def test_verdict_evidence_for_passed_strategies():
    fixtures = Path(__file__).parent / "fixtures" / "dashboard"
    from cryptobt.dashboard import research
    ev = research.payload(fixtures)["verdict"]["evidence"]
    names = [e["strategy"] for e in ev]
    assert "combination" not in names and names  # passed single strategies only
    e = ev[0]
    assert e["n_variants_total"] and e["n_variants_total"] > 0
    assert e["holdout_sharpe"] is not None
    assert isinstance(e["regimes"], dict)  # the trimmed fixture has no regime values


def test_verdict_evidence_reads_trials_and_regimes(tmp_path):
    from cryptobt.dashboard import research
    v = {"s1_hp_trend": {"passed": True, "values": {"deflated_sharpe": 0.94, "n_trials": 6.0,
                                                    "regime_Bull": 0.03, "regime_Bear": -0.001}},
         "combination": {"passed": True, "values": {"deflated_sharpe": 0.0, "n_trials": 36.0}},
         "s4_pairs_xrp_btc": {"passed": False, "values": {}}}
    ev = research._evidence(v, {"s1_hp_trend": {"validation": {"values": {"total_return": 0.035}}}},
                            {"s1_hp_trend": 6, "s4_pairs_xrp_btc": 18, "s2_knn": 12})
    assert [e["strategy"] for e in ev] == ["s1_hp_trend"]
    e = ev[0]
    assert e["n_trials"] == 6.0 and e["n_variants_total"] == 36
    assert e["combination_deflated_sharpe"] == 0.0 and e["combination_n_trials"] == 36.0
    assert e["regimes"] == {"Bull": 0.03, "Bear": -0.001}
    assert e["validation"] == {"total_return": 0.035}
