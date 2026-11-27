"""End-to-end pipeline and CLI tests on a synthetic Binance-format cache."""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from cryptobt import config, pipeline
from cryptobt.__main__ import main
from cryptobt.config import DEV, HOLDOUT, VALIDATION, Period
from cryptobt.engine.backtest import CostModel
from cryptobt.evaluate.holdout import HoldoutGuard
from cryptobt.strategies.base import REGISTRY

SYMS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT")
FIRST, LAST = pd.Timestamp("2021-01-01", tz="UTC"), pd.Timestamp("2025-04-01", tz="UTC")


def _zip(name: str, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, text)
    return buf.getvalue()


def build_cache(cache: Path) -> None:
    """15m klines and 8h funding, 2021-01 .. 2025-03, as monthly Binance zips.

    Low-vol upward drift per symbol so trend strategies have something to find.
    """
    idx = pd.date_range(FIRST, LAST, freq="15min", tz="UTC", inclusive="left")
    step = 15 / (365 * 24 * 60)
    rng = np.random.default_rng(7)
    fidx = pd.date_range(FIRST, LAST, freq="8h", tz="UTC", inclusive="left")
    for i, s in enumerate(SYMS):
        vol, drift = 0.35 + 0.05 * i, 0.6 - 0.1 * i
        r = (drift - 0.5 * vol**2) * step + vol * np.sqrt(step) * rng.standard_normal(len(idx))
        close = 100.0 * np.exp(np.cumsum(r))
        open_ = np.concatenate([[100.0], close[:-1]])
        df = pd.DataFrame({
            "open_time": idx.as_unit("ns").asi8 // 1_000_000, "open": open_,
            "high": np.maximum(open_, close) * 1.001, "low": np.minimum(open_, close) * 0.999,
            "close": close, "volume": 1.0,
        })
        for c in ("close_time", "quote_volume", "count", "tbv", "tbqv", "ignore"):
            df[c] = 0
        months = idx.tz_localize(None).to_period("M")
        kd = cache / "klines" / s
        kd.mkdir(parents=True)
        for p, part in df.groupby(months):
            name = f"{s}-15m-{p.year}-{p.month:02d}"
            (kd / f"{name}.zip").write_bytes(_zip(name + ".csv", part.to_csv(index=False, header=False)))
        f = pd.DataFrame({
            "calc_time": fidx.as_unit("ns").asi8 // 1_000_000, "interval": 8,
            "rate": 1e-4 + 1e-4 * rng.standard_normal(len(fidx)),
        })
        fd = cache / "funding" / s
        fd.mkdir(parents=True)
        for p, part in f.groupby(fidx.tz_localize(None).to_period("M")):
            name = f"{s}-fundingRate-{p.year}-{p.month:02d}"
            (fd / f"{name}.zip").write_bytes(_zip(name + ".csv", part.to_csv(index=False, header=False)))


@pytest.fixture(scope="session")
def shared_cache(tmp_path_factory):
    cache = tmp_path_factory.mktemp("cache") / "data_cache"
    build_cache(cache)
    return cache


@pytest.fixture
def root(tmp_path, shared_cache):
    r = tmp_path / "work"
    r.mkdir()
    (r / "data_cache").symlink_to(shared_cache, target_is_directory=True)
    return r


def fake_git():
    return ("abc123", False)


def run(root: Path, *args: str) -> int:
    return main(["--root", str(root), *args], git_info=fake_git)


def selected(root: Path) -> dict:
    return json.loads((root / "state" / "selected.json").read_text())


TEST_STRATS = {
    "s1_hp_trend": ["window=30"],
    "s5_funding": ["z_window=240", "z_entry=1.5"],
}


def develop_and_select(root: Path) -> None:
    for name, params in TEST_STRATS.items():
        args = []
        for p in params:
            args += ["--param", p]
        assert run(root, "develop", "--strategy", name, *args) == 0
        assert run(root, "select", "--strategy", name, "--variant-id", "0") == 0


# ---------------------------------------------------------------- brief's five

def test_full_pipeline_on_synthetic(root, monkeypatch, capsys):
    develop_and_select(root)
    out = capsys.readouterr().out
    assert "variant id: 0" in out and "sharpe" in out

    assert run(root, "validate") == 0
    assert (root / "reports" / "validation" / "report.html").exists()
    sel = selected(root)
    for name in TEST_STRATS:
        assert sel[name]["status"] in ("validated", "killed_at_validation")
    survivors = [n for n in TEST_STRATS if sel[n]["status"] == "validated"]
    assert survivors, "fixture should leave at least one survivor"
    devval = pd.read_csv(root / "state" / "devval_returns.csv", index_col=0, parse_dates=True)
    assert sorted(devval.columns) == sorted(survivors)

    assert run(root, "combine") == 0
    comb = selected(root)["_combination"]
    assert set(comb["weights"]) == set(survivors)
    assert sum(abs(w) for w in comb["weights"].values()) == pytest.approx(1.0)

    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    assert run(root, "freeze") == 0
    assert (root / "state" / "freeze.json").exists()

    frozen = json.loads((root / "state" / "freeze.json").read_text())["manifest"]
    snap = frozen["_trials"]
    assert snap[survivors[0]]["n_trials"] == 1 and len(snap[survivors[0]]["sharpes"]) == 1
    # padding variants.jsonl after the freeze must not change the trial count used
    with (root / "state" / "variants.jsonl").open("a") as f:
        for _ in range(5):
            f.write(json.dumps({"strategy": survivors[0], "params": {}, "period": "development",
                                "metrics": {"sharpe": 0.0}}) + "\n")

    assert run(root, "holdout") == 0
    report = root / "reports" / "holdout" / "report.html"
    assert report.exists()
    html = report.read_text()
    verdicts = json.loads((root / "state" / "holdout_verdicts.json").read_text())
    for name in survivors + ["combination"]:
        assert verdicts[name]["label"] in ("pass", "fail", "fragile")
        assert name in html
    for b in ("buyhold_btc", "ma_btc"):
        assert b in verdicts and b in html
    assert "Funding uses Binance rates as a proxy for Coinbase funding." in html
    assert "Buy-and-hold BTC is a spot holding and pays no funding" in html
    assert "Rebalancing back to target weights each bar is not charged" in html
    assert "Coinbase taker fees per coin" in html
    assert "BTC 3.3" in html and "ETH 11.1" in html
    assert "Maker-fee scenario" in html
    assert "The combination rebalances daily between strategies at fixed weights; that rebalancing is not charged." in html
    assert verdicts[survivors[0]]["values"]["n_trials"] == 1
    assert verdicts["combination"]["values"]["n_trials"] == len(TEST_STRATS)  # every logged variant
    assert "Variants tried and the deflated Sharpe pool each strategy family" in html
    assert "re-run" not in html.lower()

    # opening again needs a reason, which then labels the report
    assert run(root, "holdout") == 1
    assert run(root, "holdout", "--rerun-reason", "fix sizing bug") == 0
    assert "holdout re-run after fix" in report.read_text()


def test_freeze_refused_with_placeholder_fees(root, monkeypatch, capsys):
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", True)
    assert run(root, "freeze") == 1
    assert "replace placeholder Coinbase fees in config.py first" in capsys.readouterr().err
    assert not (root / "state" / "freeze.json").exists()


def test_validate_twice_refused(root, capsys):
    assert run(root, "develop", "--strategy", "s1_hp_trend", "--param", "window=30") == 0
    assert run(root, "select", "--strategy", "s1_hp_trend", "--variant-id", "0") == 0
    assert run(root, "validate") == 0
    first = selected(root)["s1_hp_trend"]["status"]
    capsys.readouterr()
    assert run(root, "validate") == 1
    assert "already" in capsys.readouterr().err
    assert selected(root)["s1_hp_trend"]["status"] == first
    assert run(root, "validate", "--rerun-reason", "fixed a loader bug") == 0
    entry = selected(root)["s1_hp_trend"]
    assert entry["status"] == first
    assert entry["reruns"][0]["reason"] == "fixed a loader bug"


def test_evaluate_holdout_requires_open_guard(root):
    guard = HoldoutGuard(root / "state", git_info=fake_git)
    strat = REGISTRY["buyhold_btc"]()
    costs = CostModel(config.TAKER_FEE_BPS, config.SLIPPAGE_BPS)
    with pytest.raises(pipeline.HoldoutNotOpen):
        pipeline.evaluate(strat, HOLDOUT, costs, guard, root / "data_cache")
    # a period that merely touches the holdout is refused too
    spill = Period("spill", pd.Timestamp("2024-12-01", tz="UTC"), pd.Timestamp("2025-01-05", tz="UTC"))
    with pytest.raises(pipeline.HoldoutNotOpen):
        pipeline.evaluate(strat, spill, costs, guard, root / "data_cache")
    res = pipeline.evaluate(strat, VALIDATION, costs, guard, root / "data_cache")
    assert res.returns.index[0] >= VALIDATION.start
    assert res.returns.index[-1] < VALIDATION.end_exclusive


def test_basis_unavailable_does_not_fail(root, monkeypatch, capsys):
    import requests

    def boom(*a, **kw):
        raise requests.ConnectionError("no network")

    monkeypatch.setattr(requests, "get", boom)
    assert run(root, "basis") == 0
    data = json.loads((root / "state" / "basis.json").read_text())
    assert data["status"] == "unavailable" and "no network" in data["reason"]
    assert "basis check unavailable" in capsys.readouterr().out


# ---------------------------------------------------------------- extra coverage

class _Resp:
    def __init__(self, payload, status=200):
        self._p, self.status_code = payload, status

    def json(self):
        return self._p

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"HTTP {self.status_code}")


def test_basis_auth_required_is_unavailable(root, monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **kw: _Resp({"error": "unauthorized"}, 401))
    assert run(root, "basis") == 0
    assert json.loads((root / "state" / "basis.json").read_text())["status"] == "unavailable"


def test_basis_computes_mean_and_p95(root, monkeypatch):
    import requests

    from cryptobt.data.load import load_bars
    daily = load_bars(["BTCUSDT", "ETHUSDT"], "1D", root / "data_cache")
    products = {"products": [
        {"product_id": "BIP-20DEC30-CDE", "product_type": "FUTURE",
         "future_product_details": {"contract_root_unit": "BTC", "contract_expiry_type": "PERPETUAL"}},
        {"product_id": "ETP-20DEC30-CDE", "product_type": "FUTURE",
         "future_product_details": {"contract_root_unit": "ETH", "contract_expiry_type": "PERPETUAL"}},
        {"product_id": "BIT-27MAR26-CDE", "product_type": "FUTURE",
         "future_product_details": {"contract_root_unit": "BTC", "contract_expiry_type": "EXPIRING"}},
    ]}
    calls = []

    def get(url, params=None, timeout=None, **kw):
        calls.append((url, params))
        if url.endswith("/market/products"):
            return _Resp(products)
        pid = url.split("/products/")[1].split("/")[0]
        sym = "BTCUSDT" if pid.startswith("BIP") else "ETHUSDT"
        start = pd.Timestamp(int(params["start"]), unit="s", tz="UTC")
        end = pd.Timestamp(int(params["end"]), unit="s", tz="UTC")
        d = daily[sym].loc[(daily[sym].index >= start) & (daily[sym].index < end), "close"]
        return _Resp({"candles": [
            {"start": str(int(t.timestamp())), "close": str(c * 1.001)} for t, c in d.items()
        ]})

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(pipeline, "BASIS_SINCE", pd.Timestamp("2025-01-01", tz="UTC"))
    assert run(root, "basis") == 0
    data = json.loads((root / "state" / "basis.json").read_text())
    assert data["status"] == "ok"
    assert data["symbols"]["BTC"]["product_id"] == "BIP-20DEC30-CDE"
    assert data["symbols"]["BTC"]["mean_abs_bps"] == pytest.approx(10.0, rel=1e-6)
    assert data["symbols"]["ETH"]["p95_abs_bps"] == pytest.approx(10.0, rel=1e-6)
    assert all(not u.split("/products/")[-1].startswith("BIT") for u, _ in calls)
    assert all(p is None or p.get("granularity") in (None, "ONE_DAY") for _, p in calls)


def test_evaluate_truncates_data_before_signals(root):
    seen = {}

    class Spy:
        name, symbols, freq, sized, params = "spy", ("BTCUSDT",), "1D", False, {}

        def signals(self, bars, funding):
            seen["bars_end"] = bars["BTCUSDT"].index[-1]
            seen["fund_end"] = funding["BTCUSDT"].index[-1]
            return pd.DataFrame({"BTCUSDT": 1.0}, index=bars["BTCUSDT"].index)

    guard = HoldoutGuard(root / "state", git_info=fake_git)
    pipeline.evaluate(Spy(), DEV, CostModel(6, 3), guard, root / "data_cache")
    assert seen["bars_end"] < DEV.end_exclusive
    assert seen["fund_end"] < DEV.end_exclusive


def test_evaluate_sized_uses_vol_target(root):
    guard = HoldoutGuard(root / "state", git_info=fake_git)
    strat = REGISTRY["ma_btc"](fast=5, slow=20)
    res = pipeline.evaluate(strat, VALIDATION, CostModel(6, 3), guard, root / "data_cache")
    w = res.weights["BTCUSDT"]
    assert w.abs().max() <= config.GROSS_CAP + 1e-9
    assert set(np.round(w.unique(), 6)) - {0.0, 1.0}, "sized weights should not be raw 0/1 signals"


def test_parse_params():
    assert pipeline.parse_params(["window=30", "lamb=1e5", "lags=(1,2)", "symbols=BTCUSDT", "fast=True"]) == {
        "window": 30, "lamb": 1e5, "lags": (1, 2), "symbols": "BTCUSDT", "fast": True,
    }
    with pytest.raises(ValueError):
        pipeline.parse_params(["novalue"])


def test_variant_ids_count_per_strategy(root, capsys):
    assert run(root, "develop", "--strategy", "ma_btc", "--param", "fast=5", "--param", "slow=20") == 0
    assert run(root, "develop", "--strategy", "s1_hp_trend", "--param", "window=30") == 0
    assert run(root, "develop", "--strategy", "ma_btc", "--param", "fast=10", "--param", "slow=40") == 0
    out = capsys.readouterr().out
    assert out.count("variant id: 1") == 1
    rows = [json.loads(l) for l in (root / "state" / "variants.jsonl").read_text().splitlines()]
    assert [r["period"] for r in rows] == ["development"] * 3
    assert set(rows[0]["metrics"]) == {"sharpe", "total_return", "max_drawdown"}
    assert run(root, "select", "--strategy", "ma_btc", "--variant-id", "1") == 0
    assert selected(root)["ma_btc"] == {"params": {"fast": 10, "slow": 40}, "variant_id": 1, "status": "selected"}
    assert run(root, "select", "--strategy", "ma_btc", "--variant-id", "7") == 1


def test_unknown_strategy_is_clean_error(root, capsys):
    assert run(root, "develop", "--strategy", "nope") == 1
    assert "unknown strategy" in capsys.readouterr().err


def test_combine_with_no_survivors_records_skip(root, monkeypatch):
    state = root / "state"
    state.mkdir()
    (state / "selected.json").write_text(json.dumps(
        {"s1_hp_trend": {"params": {}, "variant_id": 0, "status": "killed_at_validation"}}))
    assert run(root, "combine") == 0
    comb = selected(root)["_combination"]
    assert comb["status"] == "skipped"


def test_freeze_requires_validation_first(root, monkeypatch, capsys):
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    assert run(root, "develop", "--strategy", "s1_hp_trend", "--param", "window=30") == 0
    assert run(root, "select", "--strategy", "s1_hp_trend", "--variant-id", "0") == 0
    assert run(root, "freeze") == 1
    assert "validate" in capsys.readouterr().err


def test_dirty_worktree_freeze_refused(root, monkeypatch, capsys):
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    state = root / "state"
    state.mkdir()
    (state / "selected.json").write_text(json.dumps({
        "s1_hp_trend": {"params": {}, "variant_id": 0, "status": "killed_at_validation"},
        "_combination": {"status": "skipped", "reason": "no survivors"}}))
    rc = main(["--root", str(root), "freeze"], git_info=lambda: ("abc", True))
    assert rc == 1
    err = capsys.readouterr().err
    assert "uncommitted" in err and "must be gitignored" in err


def test_holdout_uses_frozen_manifest_not_live_selection(root, monkeypatch):
    """Editing selected.json after the freeze must not change what the holdout runs."""
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    state = root / "state"
    state.mkdir()
    manifest = {
        "s1_hp_trend": {"params": {"window": 30}, "variant_id": 0, "status": "killed_at_validation"},
        "_combination": {"status": "skipped", "reason": "no survivors"}}
    _write_sel(root, manifest)
    assert run(root, "freeze") == 0
    tampered = dict(manifest)
    tampered["s1_hp_trend"] = {**manifest["s1_hp_trend"], "status": "validated"}
    (state / "selected.json").write_text(json.dumps(tampered))
    assert run(root, "holdout") == 0
    verdicts = json.loads((state / "holdout_verdicts.json").read_text())
    assert "s1_hp_trend" not in verdicts
    assert set(verdicts) == {"buyhold_btc", "ma_btc"}


def test_download_command_requests_complete_months(root, monkeypatch):
    seen = {}
    monkeypatch.setattr(pipeline, "download_all",
                        lambda syms, start, end, cache: seen.update(syms=syms, start=start, end=end, cache=cache))
    assert run(root, "download") == 0
    assert seen["syms"] == config.SYMBOLS
    assert seen["start"] == pd.Timestamp("2021-01-01", tz="UTC")
    now = pd.Timestamp.now(tz="UTC")
    assert seen["end"] < now.normalize().replace(day=1)
    assert seen["cache"] == root / "data_cache"


def test_runtime_dirs_gitignored():
    ignore = (Path(__file__).resolve().parents[1] / ".gitignore").read_text().split()
    # state/ is tracked on purpose (frozen research); only its placeholder archives are ignored
    for d in ("data_cache/", "reports/", "*.placeholder-fees-archive/"):
        assert d in ignore
    assert "state/" not in ignore


def test_root_option_after_command(root, capsys):
    assert main(["develop", "--root", str(root), "--strategy", "s1_hp_trend", "--param", "window=30"]) == 0
    assert (root / "state" / "variants.jsonl").exists()


# ---------------------------------------------------------------- fix round 1

def _stamp() -> dict:
    """What validate/combine record under the fake git and the current config fees."""
    return {"fees": {"taker_bps": config.TAKER_FEE_BPS, "maker_bps": config.MAKER_FEE_BPS,
                     "slippage_bps": config.SLIPPAGE_BPS}, "commit": "abc123", "dirty": False}


def _write_sel(root: Path, sel: dict, stamp: bool = True) -> None:
    """Write selected.json; by default with the fee/commit stamps validate and combine leave."""
    sel = json.loads(json.dumps(sel))
    if stamp:
        sel.setdefault("_validated_with", _stamp())
        if "_combination" in sel:
            for k, v in _stamp().items():
                sel["_combination"].setdefault(k, v)
    (root / "state").mkdir(exist_ok=True)
    (root / "state" / "selected.json").write_text(json.dumps(sel))


def test_validate_drops_stale_combination(root):
    assert run(root, "develop", "--strategy", "s1_hp_trend", "--param", "window=30") == 0
    assert run(root, "select", "--strategy", "s1_hp_trend", "--variant-id", "0") == 0
    assert run(root, "validate") == 0
    assert run(root, "combine") == 0
    assert "_combination" in selected(root)
    assert run(root, "validate", "--rerun-reason", "fixed a bug") == 0
    assert "_combination" not in selected(root)


def test_freeze_refuses_combination_naming_non_survivor(root, monkeypatch, capsys):
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    _write_sel(root, {
        "s1_hp_trend": {"params": {"window": 30}, "variant_id": 0, "status": "killed_at_validation"},
        "_combination": {"status": "fitted", "weights": {"s1_hp_trend": 1.0}}})
    assert run(root, "freeze") == 1
    assert "re-run combine" in capsys.readouterr().err
    assert not (root / "state" / "freeze.json").exists()


def test_holdout_checks_run_before_open(root, capsys):
    guard = HoldoutGuard(root / "state", git_info=fake_git)
    guard.freeze({"nope": {"params": {}, "variant_id": 0, "status": "validated"},
                  "_combination": {"status": "skipped", "reason": "x"}})
    assert run(root, "holdout") == 1
    assert "unknown strategy" in capsys.readouterr().err
    assert not guard.is_open

    guard2 = HoldoutGuard(root / "state2", git_info=fake_git)
    guard2.freeze({"s1_hp_trend": {"params": {"window": 30}, "variant_id": 0, "status": "killed_at_validation"},
                   "_combination": {"status": "fitted", "weights": {"s1_hp_trend": 1.0}}})
    import shutil
    shutil.rmtree(root / "state")
    (root / "state2").rename(root / "state")
    assert run(root, "holdout") == 1
    assert "re-run combine" in capsys.readouterr().err
    assert not (root / "state" / "holdout_opened.json").exists()


def test_holdout_refused_when_code_changed_since_freeze(root, monkeypatch, capsys):
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    _write_sel(root, {
        "s1_hp_trend": {"params": {"window": 30}, "variant_id": 0, "status": "killed_at_validation"},
        "_combination": {"status": "skipped", "reason": "no survivors"}})
    assert run(root, "freeze") == 0
    rc = main(["--root", str(root), "holdout"], git_info=lambda: ("other-commit", False))
    assert rc == 1
    assert "abc123" in capsys.readouterr().err
    assert not (root / "state" / "holdout_opened.json").exists()


def test_frozen_blocks_validate_select_combine(root, monkeypatch, capsys):
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    assert run(root, "develop", "--strategy", "s1_hp_trend", "--param", "window=30") == 0
    assert run(root, "select", "--strategy", "s1_hp_trend", "--variant-id", "0") == 0
    assert run(root, "validate") == 0
    assert run(root, "combine") == 0
    assert run(root, "freeze") == 0
    capsys.readouterr()
    for args in (["validate"], ["combine"], ["select", "--strategy", "s1_hp_trend", "--variant-id", "0"]):
        assert run(root, *args) == 1
        assert "frozen" in capsys.readouterr().err
    assert run(root, "validate", "--rerun-reason", "post-freeze loader fix") == 0
    assert "post-freeze loader fix" in (root / "reports" / "validation" / "report.html").read_text()
    assert run(root, "combine", "--rerun-reason", "post-freeze loader fix") == 0


def test_reruns_only_logged_for_decided(root):
    assert run(root, "develop", "--strategy", "s1_hp_trend", "--param", "window=30") == 0
    assert run(root, "select", "--strategy", "s1_hp_trend", "--variant-id", "0") == 0
    assert run(root, "validate") == 0
    assert run(root, "develop", "--strategy", "ma_btc", "--param", "fast=5", "--param", "slow=20") == 0
    assert run(root, "select", "--strategy", "ma_btc", "--variant-id", "0") == 0
    assert run(root, "validate", "--rerun-reason", "fix") == 0
    sel = selected(root)
    assert len(sel["s1_hp_trend"]["reruns"]) == 1
    assert "reruns" not in sel["ma_btc"]


def test_refusal_names_killed_strategies(root, capsys):
    _write_sel(root, {
        "s1_hp_trend": {"params": {"window": 30}, "variant_id": 0, "status": "killed_at_validation"}})
    assert run(root, "validate") == 1
    assert "already killed at validation: s1_hp_trend" in capsys.readouterr().err


def test_root_outside_project_warns(root, capsys):
    assert run(root, "develop", "--strategy", "s1_hp_trend", "--param", "window=30") == 0
    assert "not covered by the project .gitignore" in capsys.readouterr().err
    project = Path(pipeline.__file__).resolve().parents[2]
    assert pipeline.root_warning(project) is None
    assert pipeline.root_warning(root) is not None


def test_cli_reports_request_and_runtime_errors(root, monkeypatch, capsys):
    import requests
    from cryptobt import __main__ as cli

    def boom(_root):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(cli.pipeline, "download", boom)
    assert run(root, "download") == 1
    assert "offline" in capsys.readouterr().err

    from cryptobt.evaluate.holdout import GitUnavailable

    def git_fail():
        raise GitUnavailable("holdout guard needs a git repository")

    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    _write_sel(root, {
        "s1_hp_trend": {"params": {}, "variant_id": 0, "status": "killed_at_validation"},
        "_combination": {"status": "skipped", "reason": "no survivors"}})
    assert main(["--root", str(root), "freeze"], git_info=git_fail) == 1
    assert "git repository" in capsys.readouterr().err


# ---------------------------------------------------------------- fix round 2

def _killed_only_freeze(root: Path, monkeypatch) -> None:
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    _write_sel(root, {
        "s1_hp_trend": {"params": {"window": 30}, "variant_id": 0, "status": "killed_at_validation"},
        "_combination": {"status": "skipped", "reason": "no survivors"}})
    assert run(root, "freeze") == 0


def test_holdout_refused_when_holdout_data_missing(tmp_path, shared_cache, monkeypatch, capsys):
    root = tmp_path / "work"
    for f in shared_cache.rglob("*.zip"):
        rel = f.relative_to(shared_cache)
        dst = root / "data_cache" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if f.parent.parent.name == "klines" and f.parent.name == "BTCUSDT" and "2025-" in f.name:
            if f.name.endswith("2025-01.zip"):
                dst.write_bytes(b"")  # a 404 marker does not count as data
            continue
        dst.symlink_to(f)
    _killed_only_freeze(root, monkeypatch)
    capsys.readouterr()
    assert run(root, "holdout") == 1
    err = capsys.readouterr().err
    assert "holdout data missing for BTCUSDT" in err and "python -m cryptobt download" in err
    assert not (root / "state" / "holdout_opened.json").exists()


def test_first_holdout_with_rerun_reason_refused(root, monkeypatch, capsys):
    _killed_only_freeze(root, monkeypatch)
    capsys.readouterr()
    assert run(root, "holdout", "--rerun-reason", "x") == 1
    assert "no holdout run to re-run yet" in capsys.readouterr().err
    assert not (root / "state" / "holdout_opened.json").exists()


def test_select_rerun_reason_adds_no_reruns_entry(root, monkeypatch):
    assert run(root, "develop", "--strategy", "ma_btc", "--param", "fast=5", "--param", "slow=20") == 0
    assert run(root, "select", "--strategy", "ma_btc", "--variant-id", "0", "--rerun-reason", "r") == 0
    assert "reruns" not in selected(root)["ma_btc"]
    _killed_only_freeze(root, monkeypatch)
    assert run(root, "select", "--strategy", "ma_btc", "--variant-id", "0", "--rerun-reason", "post-freeze") == 0
    entry = selected(root)["ma_btc"]
    assert "reruns" not in entry
    assert entry["post_freeze_reason"] == "post-freeze"


def test_cli_unexpected_runtime_error_propagates(root, monkeypatch):
    from cryptobt import __main__ as cli

    def boom(_root):
        raise RuntimeError("genuine bug")

    monkeypatch.setattr(cli.pipeline, "download", boom)
    with pytest.raises(RuntimeError, match="genuine bug"):
        run(root, "download")


def test_cli_reports_corrupt_download(root, monkeypatch, capsys):
    from cryptobt import __main__ as cli
    from cryptobt.data.binance import CorruptDownload

    def boom(_root):
        raise CorruptDownload("corrupt zip after retry: x")

    monkeypatch.setattr(cli.pipeline, "download", boom)
    assert run(root, "download") == 1
    assert "corrupt zip" in capsys.readouterr().err


# ---------------------------------------------------------------- final review fixes

def test_buyhold_baseline_pays_no_funding_ma_does(root):
    """I2: buy-and-hold BTC is a spot holding (no funding) in every cost scenario."""
    guard = HoldoutGuard(root / "state", git_info=fake_git)
    bh = REGISTRY["buyhold_btc"]()
    assert bh.pays_funding is False
    costs = [pipeline._one_x(), pipeline._two_x(), pipeline._maker()]
    for res in pipeline.evaluate_many(bh, VALIDATION, costs, guard, root / "data_cache"):
        assert (res.funding == 0.0).all()
    ma = REGISTRY["ma_btc"](fast=5, slow=20)
    assert getattr(ma, "pays_funding", True) is True
    res = pipeline.evaluate(ma, VALIDATION, pipeline._one_x(), guard, root / "data_cache")
    assert (res.funding != 0.0).any()


def _log_variants(root: Path, counts: dict[str, list[float]]) -> None:
    (root / "state").mkdir(exist_ok=True)
    with (root / "state" / "variants.jsonl").open("a") as f:
        for name, sharpes in counts.items():
            for s in sharpes:
                f.write(json.dumps({"strategy": name, "params": {}, "period": "development",
                                    "metrics": {"sharpe": s}}) + "\n")


def test_freeze_snapshot_pools_trials_by_family(root, monkeypatch):
    """I3: every s4_pairs_* variant counts for each pairs survivor; the combination
    snapshot counts every logged variant of every strategy."""
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    _log_variants(root, {"s4_pairs_sol_btc": [0.1, 0.2], "s4_pairs_xrp_btc": [0.3, 0.4, 0.5],
                         "s4_pairs_eth_btc": [0.6], "s1_hp_trend": [0.7, 0.8]})
    _write_sel(root, {
        "s4_pairs_sol_btc": {"params": {}, "variant_id": 0, "status": "validated"},
        "s4_pairs_xrp_btc": {"params": {}, "variant_id": 0, "status": "validated"},
        "s1_hp_trend": {"params": {}, "variant_id": 0, "status": "killed_at_validation"},
        "_combination": {"status": "skipped", "reason": "x"}})
    assert run(root, "freeze") == 0
    trials = json.loads((root / "state" / "freeze.json").read_text())["manifest"]["_trials"]
    for n in ("s4_pairs_sol_btc", "s4_pairs_xrp_btc"):
        assert trials[n]["family"] == "s4_pairs"
        assert trials[n]["n_trials"] == 6
        assert sorted(trials[n]["sharpes"]) == [0.1, 0.2, 0.3, 0.4, 0.5, 0.6]
    assert trials["s1_hp_trend"]["n_trials"] == 2
    all_ = json.loads((root / "state" / "freeze.json").read_text())["manifest"]["_trials_all"]
    assert all_["n_trials"] == 8 and len(all_["sharpes"]) == 8



# ---------------------------------------------------------------- C1: fees and commit tied to validation

def test_validate_and_combine_record_fees_and_commit(root):
    assert run(root, "develop", "--strategy", "s1_hp_trend", "--param", "window=30") == 0
    assert run(root, "select", "--strategy", "s1_hp_trend", "--variant-id", "0") == 0
    assert run(root, "validate") == 0
    assert selected(root)["_validated_with"] == _stamp()
    assert run(root, "combine") == 0
    comb = selected(root)["_combination"]
    assert comb["fees"] == _stamp()["fees"] and comb["commit"] == "abc123"


def _validated_and_combined(root: Path) -> None:
    assert run(root, "develop", "--strategy", "s1_hp_trend", "--param", "window=30") == 0
    assert run(root, "select", "--strategy", "s1_hp_trend", "--variant-id", "0") == 0
    assert run(root, "validate") == 0
    assert run(root, "combine") == 0


def test_freeze_refused_when_fees_changed_since_validation(root, monkeypatch, capsys):
    _validated_and_combined(root)  # at the current fees
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    monkeypatch.setattr(config, "TAKER_FEE_BPS", {k: v + 2.0 for k, v in config.TAKER_FEE_BPS.items()})
    capsys.readouterr()
    assert run(root, "freeze") == 1
    assert "fees/code changed since validation; re-run validate and combine" in capsys.readouterr().err
    assert not (root / "state" / "freeze.json").exists()
    # re-validating alone is not enough: combine still carries the old fees
    assert run(root, "validate", "--rerun-reason", "real Coinbase fees") == 0
    assert run(root, "freeze") == 1
    assert run(root, "combine") == 0
    assert run(root, "freeze") == 0


def test_freeze_refused_when_combine_fees_differ(root, monkeypatch, capsys):
    _validated_and_combined(root)
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    monkeypatch.setattr(config, "MAKER_FEE_BPS", {k: v + 1.0 for k, v in config.MAKER_FEE_BPS.items()})
    sel = selected(root)
    sel["_validated_with"] = _stamp()  # validation matches, the combination does not
    (root / "state" / "selected.json").write_text(json.dumps(sel))
    capsys.readouterr()
    assert run(root, "freeze") == 1
    assert "fees/code changed since validation" in capsys.readouterr().err


def test_freeze_refused_when_commit_changed_since_validation(root, monkeypatch, capsys):
    _validated_and_combined(root)
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    capsys.readouterr()
    assert main(["--root", str(root), "freeze"], git_info=lambda: ("newer-commit", False)) == 1
    assert "fees/code changed since validation; re-run validate and combine" in capsys.readouterr().err
    assert not (root / "state" / "freeze.json").exists()


def test_freeze_refused_without_validation_stamp(root, monkeypatch, capsys):
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    _write_sel(root, {
        "s1_hp_trend": {"params": {"window": 30}, "variant_id": 0, "status": "killed_at_validation"},
        "_combination": {"status": "skipped", "reason": "no survivors"}}, stamp=False)
    assert run(root, "freeze") == 1
    assert "fees/code changed since validation" in capsys.readouterr().err


def test_freeze_refused_when_validated_on_dirty_worktree(root, monkeypatch, capsys):
    _validated_and_combined(root)
    sel = selected(root)
    sel["_validated_with"]["dirty"] = True
    (root / "state" / "selected.json").write_text(json.dumps(sel))
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    capsys.readouterr()
    assert run(root, "freeze") == 1
    assert "fees/code changed since validation" in capsys.readouterr().err


# ---------------------------------------------------------------- M3: killed stays killed

def test_validate_rerun_does_not_rejudge_killed(root):
    assert run(root, "develop", "--strategy", "ma_btc", "--param", "fast=5", "--param", "slow=20") == 0
    killed_record = {"checks": {"profitable": False, "drawdown_ok": True}, "values": {"total_return": -0.01}}
    _write_sel(root, {
        "s1_hp_trend": {"params": {"window": 30}, "variant_id": 0, "status": "killed_at_validation",
                        "validation": killed_record},
        "ma_btc": {"params": {"fast": 5, "slow": 20}, "variant_id": 0, "status": "selected"}})
    assert run(root, "validate", "--rerun-reason", "real fees") == 0
    sel = selected(root)
    assert sel["s1_hp_trend"]["status"] == "killed_at_validation"
    assert sel["s1_hp_trend"]["validation"] == killed_record
    assert "reruns" not in sel["s1_hp_trend"]
    assert sel["ma_btc"]["status"] in ("validated", "killed_at_validation")
    html = (root / "reports" / "validation" / "report.html").read_text()
    assert "s1_hp_trend: not re-judged (killed, no retries)" in html


def test_freeze_manifest_records_package_versions(root, monkeypatch):
    """M4: the freeze manifest carries importlib.metadata versions of the numeric stack."""
    import cryptobt.evaluate.holdout as h

    monkeypatch.setattr(h, "package_versions", lambda: {"numpy": "9.9"})
    _killed_only_freeze(root, monkeypatch)
    manifest = json.loads((root / "state" / "freeze.json").read_text())["manifest"]
    assert manifest["_packages"] == {"numpy": "9.9"}


# ---------------------------------------------------------------- I5: rehearsal

REHEARSAL_BANNER = "Rehearsal on 2024 data, not the holdout"
M1_NOTE = ("Daily-bar strategies are tested on daily bars; the intraday 3% loss limit cannot trigger "
           "for them. Stage 3 replays them on 15-minute bars.")
M5_NOTE = ("Combination weights are effectively inverse-volatility over strategies with positive mean "
           "returns in the last 60 days of 2024.")


def _frozen_with_survivors(root: Path, monkeypatch) -> list[str]:
    develop_and_select(root)
    assert run(root, "validate") == 0
    assert run(root, "combine") == 0
    monkeypatch.setattr(config, "PLACEHOLDER_FEES", False)
    assert run(root, "freeze") == 0
    sel = selected(root)
    return [n for n in TEST_STRATS if sel[n]["status"] == "validated"]


def test_rehearse_runs_holdout_path_on_2024_without_touching_guard(root, monkeypatch, capsys):
    survivors = _frozen_with_survivors(root, monkeypatch)
    state = root / "state"
    before = {f.name: f.read_bytes() for f in state.iterdir() if f.name.startswith(("freeze", "holdout"))}
    calls = []
    real_pass_bar = pipeline.pass_bar

    def spy(holdout, holdout_2x, dev_val, bh, ma, n_trials, sharpes):
        calls.append((holdout, dev_val, bh))
        return real_pass_bar(holdout, holdout_2x, dev_val, bh, ma, n_trials, sharpes)

    monkeypatch.setattr(pipeline, "pass_bar", spy)
    capsys.readouterr()
    assert run(root, "rehearse") == 0
    assert "rehearsal" in capsys.readouterr().out

    # the guard is untouched: never opened, freeze files byte-identical, no holdout verdicts
    assert not (state / "holdout_opened.json").exists()
    assert not (state / "holdout_verdicts.json").exists()
    after = {f.name: f.read_bytes() for f in state.iterdir() if f.name.startswith(("freeze", "holdout"))}
    assert after == before

    # every survivor and the combination went through pass_bar on the stand-in period
    assert len(calls) == len(survivors) + 1
    for h, dv, bh in calls:
        assert h.returns.index[0] >= VALIDATION.start and h.returns.index[-1] < VALIDATION.end_exclusive
        assert dv.returns.index[-1] < DEV.end_exclusive  # dev_val is DEV only
        assert bh.returns.index[-1] < VALIDATION.end_exclusive
        assert (bh.funding == 0).all()

    verdicts = json.loads((state / "rehearsal_verdicts.json").read_text())
    assert set(verdicts) == set(survivors) | {"combination", "buyhold_btc", "ma_btc"}
    html = (root / "reports" / "rehearsal" / "report.html").read_text()
    assert REHEARSAL_BANNER in html
    assert M1_NOTE in html and M5_NOTE in html and "Maker-fee scenario" in html
    assert "#F59E0B" not in html  # amber is only for "needs a human"

    # the real holdout still opens afterwards
    assert run(root, "holdout") == 0
    real = (root / "reports" / "holdout" / "report.html").read_text()
    assert REHEARSAL_BANNER not in real and M5_NOTE in real and M1_NOTE in real


def test_rehearse_before_freeze_uses_live_selection(root, capsys):
    develop_and_select(root)
    assert run(root, "validate") == 0
    assert run(root, "combine") == 0
    assert run(root, "rehearse") == 0
    assert not (root / "state" / "freeze.json").exists()
    html = (root / "reports" / "rehearsal" / "report.html").read_text()
    assert "live selection (not frozen yet)" in html


def test_rehearse_runs_the_pre_open_checks(root, capsys):
    guard = HoldoutGuard(root / "state", git_info=fake_git)
    guard.freeze({"nope": {"params": {}, "variant_id": 0, "status": "validated"},
                  "_combination": {"status": "skipped", "reason": "x"}})
    assert run(root, "rehearse") == 1
    assert "unknown strategy" in capsys.readouterr().err


def test_rehearse_requires_combine_first(root, capsys):
    develop_and_select(root)
    assert run(root, "validate") == 0
    capsys.readouterr()
    assert run(root, "rehearse") == 1
    assert "run combine first" in capsys.readouterr().err
