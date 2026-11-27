"""Real research results for the dashboard's Strategy Lab views.

Every figure comes from a file under ``cryptobt/state/``, the data-cache filenames or
``cryptobt.config``. A missing or unreadable source makes its section ``None``; nothing is
filled in or estimated.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

from cryptobt import config

# Go-live items from docs/whats-next.md ("What paper trading needs"). Always "todo": the
# dashboard has no way to know any of them is done, so it never claims so.
GO_LIVE_CHECKLIST = (
    "Coinbase Advanced Trade API keys with futures access: view and trade only, "
    "no withdrawal permission.",
    "Futures enabled on the Coinbase account.",
    "Contract details confirmed from a real order preview (tick sizes and fee tier "
    "compared with config.py).",
    "A real Exchange connector on the same interface as the simulated one, logging "
    "orders only at first.",
    "Position sizing checked at the chosen capital (whole contracts: BTC 0.01, ETH 0.1).",
    "A forward paper-trading period, with its length and pass criteria fixed before it "
    "starts.",
    "Residency eligibility for Coinbase futures confirmed for the state you trade from.",
    "A loss-limit flatten that does not wait for fresh data.",
)

# (stage id, label, file whose presence means the stage ran)
STAGES = (
    ("search", "Variant search", "variants.jsonl"),
    ("validation", "Validation", "selected.json"),
    ("freeze", "Freeze", "freeze.json"),
    ("holdout", "Holdout verdict", "holdout_verdicts.json"),
    ("replay", "Bot replay", "replay.json"),
    ("basis", "Coinbase basis check", "basis.json"),
)

_MONTH_FILE = re.compile(r"(?P<sym>[A-Z0-9]+)-15m-(?P<month>\d{4}-\d{2})\.zip")  # fullmatch


def _clean(v):
    """JSON-safe copy: NaN and infinities become None."""
    if isinstance(v, dict):
        return {str(k): _clean(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_clean(x) for x in v]
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def _read_json(path: Path) -> dict | None:
    """A dict from the file, or None when it is missing, unreadable or not an object."""
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # ValueError covers JSON and UTF-8 decode errors
        return None
    return _clean(obj) if isinstance(obj, dict) else None


def _variant_counts(path: Path) -> dict[str, int] | None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return None
    counts: dict[str, int] = {}
    for ln in lines:
        try:
            rec = json.loads(ln)
        except ValueError:
            continue  # blank or torn line
        if isinstance(rec, dict) and isinstance(rec.get("strategy"), str):
            counts[rec["strategy"]] = counts.get(rec["strategy"], 0) + 1
    return counts


def _overview(state_dir: Path, verdicts: dict | None, freeze: dict | None) -> dict:
    stages = [{"id": sid, "label": label,
               "status": "done" if (state_dir / fname).is_file() else "todo"}
              for sid, label, fname in STAGES]
    headline = None
    if verdicts is not None:
        headline = {}
        for name in ("s1_hp_trend", "combination"):
            v = verdicts.get(name)
            if isinstance(v, dict):
                headline[name] = {"label": v.get("label"), "passed": v.get("passed"),
                                  "values": v.get("values")}
            else:
                headline[name] = None
    frozen = None
    if freeze is not None:
        frozen = {k: freeze.get(k) for k in ("frozen_at", "commit", "sha256")}
    return {"stages": stages, "headline": headline, "freeze": frozen}


def _strategies(selected: dict | None, counts: dict[str, int] | None) -> dict | None:
    if selected is None:
        return None
    rows = []
    for name, rec in sorted(selected.items()):
        if name.startswith("_") or not isinstance(rec, dict):
            continue
        rows.append({
            "name": name,
            "status": rec.get("status"),
            "params": rec.get("params"),
            "variant_id": rec.get("variant_id"),
            "validation": rec.get("validation"),
            "n_variants": None if counts is None else counts.get(name, 0),
        })
    combo = selected.get("_combination")
    combination = None
    if isinstance(combo, dict):
        combination = {k: combo.get(k) for k in ("status", "weights", "fit_period")}
    return {"rows": rows, "combination": combination}


def _evidence(verdicts: dict, selected: dict | None, counts: dict[str, int] | None) -> list[dict]:
    """For each strategy that passed the holdout (not the combination): how strong the case
    is, from numbers already recorded. Facts only; the deflated Sharpe is the one the pass bar
    reported (it is not recomputed: that would read the holdout again)."""
    combo = verdicts.get("combination") if isinstance(verdicts.get("combination"), dict) else {}
    cv = combo.get("values") if isinstance(combo.get("values"), dict) else {}
    out = []
    for name, rec in sorted(verdicts.items()):
        if name == "combination" or not isinstance(rec, dict) or rec.get("passed") is not True:
            continue
        v = rec.get("values") if isinstance(rec.get("values"), dict) else {}
        sel = (selected or {}).get(name) if isinstance(selected, dict) else None
        val = (sel or {}).get("validation") if isinstance(sel, dict) else None
        out.append({
            "strategy": name,
            "holdout_total_return": v.get("holdout_total_return"),
            "holdout_sharpe": v.get("holdout_sharpe"),
            "buyhold_sharpe": v.get("buyhold_sharpe"),
            "deflated_sharpe": v.get("deflated_sharpe"),
            "n_trials": v.get("n_trials"),
            "n_variants_total": None if counts is None else sum(counts.values()),
            "combination_deflated_sharpe": cv.get("deflated_sharpe"),
            "combination_n_trials": cv.get("n_trials"),
            "regimes": {k[len("regime_"):]: x for k, x in v.items() if k.startswith("regime_")},
            "validation": (val or {}).get("values") if isinstance(val, dict) else None,
        })
    return out


def _verdict(verdicts: dict | None, selected: dict | None = None,
             counts: dict[str, int] | None = None) -> dict | None:
    if verdicts is None:
        return None
    rows = []
    for name, rec in sorted(verdicts.items()):
        if not isinstance(rec, dict):
            continue
        rows.append({"name": name, "label": rec.get("label"), "passed": rec.get("passed"),
                     "checks": rec.get("checks"), "values": rec.get("values"),
                     "weights": rec.get("weights")})
    return {"rows": rows, "evidence": _evidence(verdicts, selected, counts)}


def _coverage(data_cache: Path) -> dict | None:
    klines = data_cache / "klines"
    try:
        dirs = sorted(p for p in klines.iterdir() if p.is_dir())
    except OSError:
        return None
    out = {}
    for d in dirs:
        try:
            names = [p.name for p in d.iterdir()]
        except OSError:
            continue
        months = sorted(m.group("month") for n in names
                        if (m := _MONTH_FILE.fullmatch(n)) and m.group("sym") == d.name)
        if months:
            out[d.name] = {"months": months, "first": months[0], "last": months[-1],
                           "n_months": len(months)}
    return out or None


def _data(data_cache: Path, basis: dict | None) -> dict | None:
    symbols = _coverage(data_cache)
    if symbols is None and basis is None:
        return None
    return {"symbols": symbols, "basis": basis}


def _costs_risk() -> dict:
    return {
        "taker_fee_bps": dict(config.TAKER_FEE_BPS),
        "slippage_bps": config.SLIPPAGE_BPS,
        "commission_bps": config.COMMISSION_BPS,
        "commission_min_usd": config.COMMISSION_MIN_USD,
        "exchange_fee_usd": config.EXCHANGE_FEE_USD,
        "cost_stress_multiplier": config.COST_STRESS_MULTIPLIER,
        "target_vol": config.TARGET_VOL,
        "gross_cap": config.GROSS_CAP,
        "daily_loss_limit": config.DAILY_LOSS_LIMIT,
        "max_drawdown_limit": config.MAX_DRAWDOWN_LIMIT,
        "paper_capital": config.PAPER_CAPITAL,
    }


def _readiness(replay: dict | None) -> dict | None:
    if replay is None:
        return None
    keys = ("strategy", "params", "min_capital", "drawdown_500_ok", "reference_tracks",
            "capital_grid", "max_drawdown_limit", "tracking_definition", "periods", "runs",
            "generated_at")
    out = {k: replay.get(k) for k in keys}
    out["checklist"] = [{"text": t, "status": "todo"} for t in GO_LIVE_CHECKLIST]
    return out


def payload(state_dir: Path, data_cache: Path | None = None) -> dict:
    """All Strategy Lab sections. ``data_cache`` defaults to the sibling of ``state_dir``."""
    state_dir = Path(state_dir)
    data_cache = Path(data_cache) if data_cache is not None else state_dir.parent / "data_cache"
    verdicts = _read_json(state_dir / "holdout_verdicts.json")
    selected = _read_json(state_dir / "selected.json")
    counts = _variant_counts(state_dir / "variants.jsonl")
    return {
        "overview": _overview(state_dir, verdicts, _read_json(state_dir / "freeze.json")),
        "strategies": _strategies(selected, counts),
        "verdict": _verdict(verdicts, selected, counts),
        "data": _data(data_cache, _read_json(state_dir / "basis.json")),
        "costs_risk": _costs_risk(),
        "readiness": _readiness(_read_json(state_dir / "replay.json")),
    }
