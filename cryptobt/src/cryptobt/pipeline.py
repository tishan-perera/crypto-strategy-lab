"""End-to-end pipeline: develop -> select -> validate -> combine -> freeze -> rehearse -> holdout.

Everything lives under one root directory:
  data_cache/            Binance monthly zips (see data.binance)
  state/variants.jsonl   every develop run (the deflated-Sharpe trial count)
  state/selected.json    chosen params and their status per strategy
  state/devval_returns.csv  survivors' DEV+VALIDATION daily returns (for combine)
  state/freeze.json ...  holdout guard files
  state/freeze_history.jsonl  one line per freeze
  state/rehearsal_verdicts.json  verdicts of the holdout rehearsal on 2024
  state/basis.json       Coinbase vs Binance venue gap check
  state/replay.json      stage 3 bot replay vs the harness, minimum capital
  reports/<stage>/report.html
"""
from __future__ import annotations

import ast
import json
import os
from collections.abc import Mapping, Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from cryptobt import config
from cryptobt.combine.kakushadze_yu import combine_returns, kakushadze_yu_weights
from cryptobt.config import BARS_PER_YEAR, DEV, HOLDOUT, REGIMES, SYMBOLS, VALIDATION, Period
from cryptobt.data.binance import download_all
from cryptobt.data.load import load_bars, load_funding, slice_period
from cryptobt.engine.backtest import BacktestResult, CostModel, run_backtest
from cryptobt.engine.metrics import (
    daily_returns,
    max_drawdown,
    regime_totals,
    sharpe,
    total_return,
    total_without_best_month,
)
from cryptobt.engine.sizing import unit_vol_target_weights, vol_target_weights
from cryptobt.engine.variants import VariantLog
from cryptobt.evaluate.gates import GateResult, pass_bar, validation_gate
from cryptobt.evaluate import holdout as holdout_guard
from cryptobt.evaluate.holdout import HoldoutGuard
from cryptobt.report.html import ReportData, StrategyRow, write_report
from cryptobt.report.replay_html import ReplayReport, ReplayRow, tracking_definition, write_replay_report
from cryptobt.strategies import base as _registers_all  # noqa: F401  (package import registers every strategy)
from cryptobt.strategies.base import REGISTRY, Strategy, family, pays_funding, sizing_mode

BASELINES = ("buyhold_btc", "ma_btc")
COMBINATION = "combination"
DEV_VAL = Period("development+validation", DEV.start, VALIDATION.end)
DECIDED = ("validated", "killed_at_validation")
DATA_START = pd.Timestamp("2021-01-01", tz="UTC")
PROJECT_DIR = Path(__file__).resolve().parents[2]  # cryptobt/, whose .gitignore covers state/

COINBASE = "https://api.coinbase.com/api/v3/brokerage"
BASIS_SINCE = pd.Timestamp("2025-07-01", tz="UTC")
_CANDLE_CHUNK_DAYS = 300  # Coinbase caps a candles request at 350 rows

GitInfo = Callable[[], tuple[str, bool]] | None


class PipelineError(Exception):
    """A refused or impossible pipeline step (printed as a clean CLI error)."""


class HoldoutNotOpen(Exception):
    """Raised when a period touching HOLDOUT is evaluated before the guard opened it."""


# ---------------------------------------------------------------- paths / state

@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def cache(self) -> Path:
        return self.root / "data_cache"

    @property
    def state(self) -> Path:
        return self.root / "state"

    @property
    def variants(self) -> Path:
        return self.state / "variants.jsonl"

    @property
    def selected(self) -> Path:
        return self.state / "selected.json"

    @property
    def devval(self) -> Path:
        return self.state / "devval_returns.csv"

    @property
    def basis(self) -> Path:
        return self.state / "basis.json"

    @property
    def verdicts(self) -> Path:
        return self.state / "holdout_verdicts.json"

    @property
    def rehearsal_verdicts(self) -> Path:
        return self.state / "rehearsal_verdicts.json"

    @property
    def replay(self) -> Path:
        return self.state / "replay.json"

    def report_dir(self, stage: str) -> Path:
        return self.root / "reports" / stage


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True, default=float))
    os.replace(tmp, path)


def _load_selected(p: Paths) -> dict:
    return json.loads(p.selected.read_text()) if p.selected.exists() else {}


def _strategy_names(sel: dict) -> list[str]:
    return [k for k in sel if not k.startswith("_")]


def _guard(p: Paths, git_info: GitInfo) -> HoldoutGuard:
    return HoldoutGuard(p.state, git_info=git_info)


def _build(name: str, params: dict) -> Strategy:
    if name not in REGISTRY:
        raise PipelineError(f"unknown strategy: {name} (known: {', '.join(sorted(REGISTRY))})")
    try:
        return REGISTRY[name](**params)
    except (TypeError, ValueError) as e:
        raise PipelineError(f"bad params for {name}: {e}") from e


def parse_params(items: Sequence[str] | None) -> dict:
    """``["k=v", ...]`` -> dict; values via ast.literal_eval, falling back to str."""
    out: dict = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"--param must be k=v, got {item!r}")
        k, v = item.split("=", 1)
        try:
            out[k.strip()] = ast.literal_eval(v)
        except (ValueError, SyntaxError):
            out[k.strip()] = v
    return out


def _one_x() -> CostModel:
    return CostModel(config.TAKER_FEE_BPS, config.SLIPPAGE_BPS)


def _two_x() -> CostModel:
    return CostModel(config.TAKER_FEE_BPS, config.SLIPPAGE_BPS, config.COST_STRESS_MULTIPLIER)


def _maker() -> CostModel:
    return CostModel(config.MAKER_FEE_BPS, config.SLIPPAGE_BPS)


# ---------------------------------------------------------------- evaluation

def _overlaps_holdout(period: Period) -> bool:
    after_start = period.end_exclusive is None or period.end_exclusive > HOLDOUT.start
    before_end = HOLDOUT.end_exclusive is None or period.start < HOLDOUT.end_exclusive
    return after_start and before_end


def _target_weights(
    strategy: Strategy, end_exclusive: pd.Timestamp | None, cache_dir: Path
) -> tuple[pd.DataFrame, dict[str, pd.DataFrame], dict[str, pd.Series]]:
    """Weights over the full history up to ``end_exclusive`` (data after it is dropped
    before signals are computed, a second guard against peeking)."""
    bars = load_bars(strategy.symbols, strategy.freq, cache_dir)
    funding = load_funding(strategy.symbols, cache_dir)
    if end_exclusive is not None:
        bars = {s: df[df.index < end_exclusive] for s, df in bars.items()}
        funding = {s: f[f.index < end_exclusive] for s, f in funding.items()}
    signals = strategy.signals(bars, funding).reindex(columns=list(strategy.symbols))
    return size_weights(strategy, signals, bars), bars, funding


def size_weights(strategy: Strategy, signals: pd.DataFrame, bars: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Signals -> target weights: vol-targeted per coin, or as one unit for
    ``sizing == "unit"`` (pairs keep their hedge ratio), or raw when not ``sized``."""
    if not strategy.sized:
        return signals.fillna(0.0)
    close = pd.DataFrame({s: bars[s]["close"] for s in strategy.symbols}).reindex(signals.index)
    returns = close / close.shift(1) - 1.0
    if sizing_mode(strategy) == "unit":
        return unit_vol_target_weights(signals, returns, BARS_PER_YEAR[strategy.freq])
    return vol_target_weights(signals, returns, BARS_PER_YEAR[strategy.freq])


def slice_result(res: BacktestResult, period: Period) -> BacktestResult:
    """Restrict a result to ``period``; equity is re-compounded from 1.0 at the start."""
    r = slice_period(res.returns, period)
    return BacktestResult(
        returns=r,
        equity=(1.0 + r).cumprod().rename("equity"),
        weights=slice_period(res.weights, period),
        turnover=slice_period(res.turnover, period),
        costs=slice_period(res.costs, period),
        funding=slice_period(res.funding, period),
        freq=res.freq,
    )


def _check_guard(period: Period, guard: HoldoutGuard) -> None:
    if _overlaps_holdout(period) and not guard.is_open:
        raise HoldoutNotOpen(f"{period.name} overlaps the holdout, which has not been opened")


def evaluate_many(
    strategy: Strategy,
    period: Period,
    costs: Sequence[CostModel],
    guard: HoldoutGuard,
    cache_dir: Path,
) -> list[BacktestResult]:
    """Like ``evaluate`` for several cost models, computing the signals once."""
    _check_guard(period, guard)
    weights, bars, funding = _target_weights(strategy, period.end_exclusive, cache_dir)
    if not pays_funding(strategy):
        funding = {}  # spot holding (buy-and-hold baseline): no funding in any scenario
    return [slice_result(run_backtest(weights, bars, funding, c, strategy.freq), period) for c in costs]


def evaluate(
    strategy: Strategy, period: Period, costs: CostModel, guard: HoldoutGuard, cache_dir: Path
) -> BacktestResult:
    """Backtest ``strategy`` and return the result restricted to ``period``.

    Signals see the full cached history up to the period end (earlier data is warm-up).
    Raises HoldoutNotOpen if the period overlaps HOLDOUT and the guard is not open.
    """
    return evaluate_many(strategy, period, [costs], guard, cache_dir)[0]


def _synthetic_result(returns: pd.Series) -> BacktestResult:
    """A daily BacktestResult for a combined return stream (no per-coin detail)."""
    zero = pd.Series(0.0, index=returns.index)
    return BacktestResult(
        returns=returns.rename("returns"),
        equity=(1.0 + returns).cumprod().rename("equity"),
        weights=pd.DataFrame(index=returns.index),
        turnover=zero, costs=zero, funding=zero, freq="1D",
    )


# ---------------------------------------------------------------- report helpers

def _history_start(res: BacktestResult) -> str | None:
    if res.returns.empty:
        return None
    if res.weights.shape[1]:
        active = res.weights.abs().sum(axis=1) > 0
        if not active.any():
            return None
        return active.idxmax().date().isoformat()
    return res.returns.index[0].date().isoformat()


def _row(name: str, res: BacktestResult, label: str, n_variants: int | None,
         res_2x: BacktestResult | None = None, dsr: float | None = None) -> StrategyRow:
    bpy = BARS_PER_YEAR[res.freq]
    return StrategyRow(
        name=name,
        total_return=total_return(res.returns),
        sharpe=sharpe(res.returns, bpy),
        max_drawdown=max_drawdown(res.equity) if len(res.equity) else None,
        ex_best_month=total_without_best_month(res.returns),
        regimes=regime_totals(res.returns, REGIMES),
        sharpe_2x=None if res_2x is None else sharpe(res_2x.returns, bpy),
        n_variants=n_variants,
        deflated_sharpe=dsr,
        verdict_label=label,
        history_start=_history_start(res),
    )


def _drawdown(equity: pd.Series) -> pd.Series:
    return equity / equity.cummax() - 1.0


def _basis_note(p: Paths) -> str | None:
    if not p.basis.exists():
        return None
    try:
        data = json.loads(p.basis.read_text())
    except ValueError:
        return None
    if data.get("status") != "ok":
        return f"Coinbase vs Binance basis check unavailable ({data.get('reason', 'unknown reason')})."
    parts = [f"{k} {v['mean_abs_bps']:.1f} bps mean, {v['p95_abs_bps']:.1f} bps p95 over {v['n_days']} days"
             for k, v in sorted(data["symbols"].items())]
    return f"Coinbase vs Binance daily close gap since {data['since']}: " + "; ".join(parts) + "."


def _fmt_bps(fees) -> str:
    if not isinstance(fees, Mapping):
        return f"{fees:g}"
    return ", ".join(f"{s.removesuffix('USDT')} {v:.1f}" for s, v in fees.items())


def _common_notes(p: Paths) -> list[str]:
    notes = [
        "Funding uses Binance rates as a proxy for Coinbase funding.",
        "Buy-and-hold BTC is a spot holding and pays no funding; the moving-average baseline "
        "holds a perp and pays funding like the strategies.",
        "Rebalancing back to target weights each bar is not charged (slight cost understatement).",
        f"Coinbase taker fees per coin: {_fmt_bps(config.TAKER_FEE_BPS)} bps, plus "
        f"{config.SLIPPAGE_BPS:g} bps slippage per unit traded; the stress test doubles both. "
        "Each is one nano contract's commission (0.02%, $0.15 minimum) plus the $0.10 exchange "
        "fee, at 2026-10-31 prices and applied unchanged to all history (the $0.25 floor costs "
        "more in bps when prices were lower).",
        "Daily-bar strategies are tested on daily bars; the intraday 3% loss limit cannot trigger "
        "for them. Stage 3 replays them on 15-minute bars.",
    ]
    if config.PLACEHOLDER_FEES:
        notes.append("Fees are placeholders until the published Coinbase schedule is entered in config.py.")
    basis = _basis_note(p)
    if basis:
        notes.append(basis)
    return notes


# ---------------------------------------------------------------- commands

def download(root: Path) -> None:
    """Fetch every complete month from 2021-01 to the end of last month."""
    p = Paths(Path(root))
    last_month_end = pd.Timestamp.now(tz="UTC").normalize().replace(day=1) - pd.Timedelta(days=1)
    download_all(SYMBOLS, DATA_START, last_month_end, p.cache)


def develop(root: Path, name: str, params: dict) -> tuple[int, dict]:
    """Run one variant on DEV at 1x costs and log it. Returns (variant id, metrics)."""
    p = Paths(Path(root))
    strat = _build(name, params)
    res = evaluate(strat, DEV, _one_x(), _guard(p, None), p.cache)
    metrics = {
        "sharpe": sharpe(res.returns, BARS_PER_YEAR[res.freq]),
        "total_return": total_return(res.returns),
        "max_drawdown": max_drawdown(res.equity),
    }
    log = VariantLog(p.variants)
    log.record(name, params, DEV.name, metrics)
    return log.count(name) - 1, metrics


def root_warning(root: Path) -> str | None:
    """A warning when ``root`` is not the project folder, whose .gitignore covers
    state/, reports/ and data_cache/ (untracked state elsewhere dirties the worktree)."""
    if Path(root).resolve() == PROJECT_DIR:
        return None
    return (f"warning: --root {root} is not the project folder {PROJECT_DIR}; its state/, reports/ and "
            "data_cache/ are not covered by the project .gitignore and may make the git worktree dirty")


def _refuse_if_frozen(guard: HoldoutGuard, reason: str, step: str) -> None:
    if guard.is_frozen and not reason:
        raise PipelineError(f"frozen: {step} after the freeze is refused; pass --rerun-reason to log a bug-fix re-run")


STAMP_CHANGED = "fees/code changed since validation; re-run validate and combine"


def _fees() -> dict:
    return {"taker_bps": config.TAKER_FEE_BPS, "maker_bps": config.MAKER_FEE_BPS,
            "slippage_bps": config.SLIPPAGE_BPS}


def _stamp(guard: HoldoutGuard) -> dict:
    """The costs and code a validate/combine result was produced with."""
    commit, dirty = guard.git_info()
    return {"fees": _fees(), "commit": commit, "dirty": bool(dirty)}


def _check_stamps(sel: dict, commit: str) -> None:
    """Freeze only what was validated and combined at the current fees and commit."""
    for stamp in (sel.get("_validated_with"), sel.get("_combination")):
        stamp = stamp or {}
        if stamp.get("fees") != _fees() or stamp.get("commit") != commit or stamp.get("dirty", True):
            raise PipelineError(STAMP_CHANGED)


def _rerun_entry(stage: str, reason: str) -> dict:
    return {"at": _now(), "stage": stage, "reason": reason}


def _check_combination(sel: dict, survivors: list[str]) -> None:
    """The combination's non-zero weights must all name current survivors."""
    weights = (sel.get("_combination") or {}).get("weights") or {}
    stale = sorted(k for k, w in weights.items() if w and k not in survivors)
    if stale:
        raise PipelineError(f"combination weights name non-survivors ({', '.join(stale)}); re-run combine")


def _holdout_data_missing(cache: Path, symbols: Sequence[str]) -> list[str]:
    """Symbols lacking a non-empty klines or funding archive for a month at or after the
    holdout start. Looks only at file names and sizes, never at the data."""
    first = HOLDOUT.start.tz_localize(None).to_period("M")
    missing = []
    for sym in symbols:
        for kind in ("klines", "funding"):
            ok = False
            for f in (Path(cache) / kind / sym).glob("*.zip"):
                try:
                    month = pd.Period(f.stem[-7:], freq="M")
                except ValueError:
                    continue
                if month >= first and f.stat().st_size > 0:
                    ok = True
                    break
            if not ok:
                missing.append(sym)
                break
    return missing


def select(root: Path, name: str, variant_id: int, rerun_reason: str | None = None) -> dict:
    p = Paths(Path(root))
    reason = (rerun_reason or "").strip()
    _refuse_if_frozen(_guard(p, None), reason, "select")
    rows = VariantLog(p.variants).rows(name)
    if not 0 <= variant_id < len(rows):
        raise PipelineError(f"{name} has no variant {variant_id} ({len(rows)} logged)")
    sel = _load_selected(p)
    if sel.get(name, {}).get("status") in DECIDED:
        raise PipelineError(f"{name} is already {sel[name]['status']}; its selection is locked")
    entry = {"params": rows[variant_id]["params"], "variant_id": variant_id, "status": "selected"}
    _build(name, entry["params"])  # fail now, not at validation, if params are unusable
    # Decided selections are locked above, so there is never a re-run to log here; the
    # reason only lifts the freeze lock and is kept on the entry as a record of that.
    if reason and _guard(p, None).is_frozen:
        entry["post_freeze_reason"] = reason
    sel[name] = entry
    _write_json(p.selected, sel)
    return entry


def validate(root: Path, rerun_reason: str | None = None, git_info: GitInfo = None) -> dict[str, GateResult]:
    """Run selected strategies and both baselines on VALIDATION and apply the kill gate."""
    p = Paths(Path(root))
    guard = _guard(p, git_info)
    reason = (rerun_reason or "").strip()
    _refuse_if_frozen(guard, reason, "validate")
    sel = _load_selected(p)
    names = _strategy_names(sel)
    if not names:
        raise PipelineError("nothing selected; run select first")
    validated = [n for n in names if sel[n].get("status") == "validated"]
    killed = [n for n in names if sel[n].get("status") == "killed_at_validation"]
    if (validated or killed) and not reason:
        parts = []
        if validated:
            parts.append(f"already validated: {', '.join(validated)}")
        if killed:
            parts.append(f"already killed at validation: {', '.join(killed)}")
        raise PipelineError("; ".join(parts) + ". Re-validation is refused; pass --rerun-reason to log a bug-fix re-run")

    log = VariantLog(p.variants)
    gates: dict[str, GateResult] = {}
    rows, equity, dd = [], {}, {}
    devval: dict[str, pd.Series] = {}
    # Killed at validation means killed, with no retries: a re-run never re-judges them.
    not_rejudged = killed
    for n in names:
        if n in not_rejudged:
            continue
        was_decided = sel[n].get("status") in DECIDED
        full = evaluate(_build(n, sel[n]["params"]), DEV_VAL, _one_x(), guard, p.cache)
        val = slice_result(full, VALIDATION)
        gate = validation_gate(val)
        gates[n] = gate
        sel[n]["status"] = "validated" if gate.passed else "killed_at_validation"
        sel[n]["validation"] = {"checks": gate.checks, "values": gate.values}
        if reason and was_decided:
            sel[n].setdefault("reruns", []).append(_rerun_entry("validation", reason))
        if gate.passed:
            devval[n] = daily_returns(full.returns)
        rows.append(_row(n, val, gate.label, log.count(n)))
        equity[n], dd[n] = val.equity, _drawdown(val.equity)
    for b in BASELINES:
        val = evaluate(REGISTRY[b](), VALIDATION, _one_x(), guard, p.cache)
        rows.append(_row(b, val, "baseline", None))
        equity[b], dd[b] = val.equity, _drawdown(val.equity)

    sel.pop("_combination", None)  # any earlier fit is stale now; combine must run again
    sel["_validated_with"] = _stamp(guard)
    pd.DataFrame(devval).to_csv(p.devval, index_label="date")
    _write_json(p.selected, sel)
    notes = _common_notes(p)
    if reason:
        notes.append(f"Validation re-run after a fix: {reason}")
    notes.extend(f"{n}: not re-judged (killed, no retries)" for n in not_rejudged)
    write_report(ReportData("validation", rows, equity, dd, notes), p.report_dir("validation"))
    return gates


def combine(root: Path, rerun_reason: str | None = None, git_info: GitInfo = None) -> dict:
    """Fit Kakushadze-Yu weights on survivors' DEV+VALIDATION daily returns."""
    p = Paths(Path(root))
    reason = (rerun_reason or "").strip()
    guard = _guard(p, git_info)
    _refuse_if_frozen(guard, reason, "combine")
    sel = _load_selected(p)
    names = _strategy_names(sel)
    pending = [n for n in names if sel[n].get("status") not in DECIDED]
    if not names or pending:
        raise PipelineError("run validate first" + (f" (not validated: {', '.join(pending)})" if pending else ""))
    survivors = [n for n in names if sel[n]["status"] == "validated"]
    if not survivors:
        comb = {"status": "skipped", "reason": "no survivors"}
    else:
        df = pd.read_csv(p.devval, index_col=0, parse_dates=True) if p.devval.exists() else pd.DataFrame()
        missing = [n for n in survivors if n not in df.columns]
        if missing:
            raise PipelineError(f"no DEV+VALIDATION returns for {', '.join(missing)}; re-run validate")
        w = kakushadze_yu_weights(df[survivors])
        weights = {k: float(v) for k, v in w.items()}
        if not any(weights.values()):
            comb = {"status": "skipped", "reason": "no survivor has positive expected return",
                    "weights": weights}
        else:
            comb = {"status": "fitted", "weights": weights, "fit_period": DEV_VAL.name}
    if reason:
        comb["rerun_reason"] = reason
    comb.update(_stamp(guard))
    sel["_combination"] = comb
    _write_json(p.selected, sel)
    return comb


def _trial_snapshot(p: Paths, names: Sequence[str]) -> dict:
    """Deflated-Sharpe trial inputs. ``_trials``: per strategy, pooled over its family
    (every s4_pairs_* variant counts for each pairs strategy). ``_trials_all``: every
    logged variant of every strategy (used for the combination)."""
    rows = VariantLog(p.variants).all_rows()
    trials = {}
    for n in names:
        fam = [r for r in rows if family(str(r.get("strategy"))) == family(n)]
        trials[n] = {"family": family(n), "n_trials": len(fam), "sharpes": VariantLog.row_sharpes(fam)}
    return {"_trials": trials,
            "_trials_all": {"n_trials": len(rows), "sharpes": VariantLog.row_sharpes(rows)}}


def freeze(root: Path, git_info: GitInfo = None) -> str:
    """Freeze selected.json plus a snapshot of each strategy's trial count and Sharpes."""
    p = Paths(Path(root))
    if config.PLACEHOLDER_FEES:
        raise PipelineError("replace placeholder Coinbase fees in config.py first")
    sel = _load_selected(p)
    names = _strategy_names(sel)
    pending = [n for n in names if sel[n].get("status") not in DECIDED]
    if not names or pending:
        raise PipelineError("run validate first")
    if "_combination" not in sel:
        raise PipelineError("run combine first")
    _check_combination(sel, [n for n in names if sel[n]["status"] == "validated"])
    guard = _guard(p, git_info)
    commit, dirty = guard.git_info()
    if not dirty:  # a dirty worktree is refused by guard.freeze with its own message
        _check_stamps(sel, commit)
    manifest = dict(sel)
    manifest.update(_trial_snapshot(p, names))
    manifest["_packages"] = holdout_guard.package_versions()
    return guard.freeze(manifest)


REHEARSAL_PERIOD = VALIDATION  # stand-in for the holdout; ends 2024-12-31, never touches HOLDOUT
REHEARSAL_BANNER = "Rehearsal on 2024 data, not the holdout"
COMBINATION_NOTE = ("Combination weights are effectively inverse-volatility over strategies with positive "
                    "mean returns in the last 60 days of 2024.")


def _pre_open_checks(p: Paths, manifest: dict) -> dict[str, Strategy]:
    """Everything that can fail predictably before the holdout opens. Returns the
    survivors' strategies, built from the manifest."""
    survivors = [n for n in _strategy_names(manifest) if manifest[n].get("status") == "validated"]
    strategies = {n: _build(n, manifest[n]["params"]) for n in survivors}
    _check_combination(manifest, survivors)
    symbols = sorted({s for st in strategies.values() for s in st.symbols}
                     | {s for b in BASELINES for s in REGISTRY[b]().symbols})
    lacking = _holdout_data_missing(p.cache, symbols)
    if lacking:
        raise PipelineError(f"holdout data missing for {', '.join(lacking)}, run `python -m cryptobt download`")
    trials = manifest.get("_trials", {})
    no_snapshot = [n for n in survivors if n not in trials]
    if no_snapshot:
        raise PipelineError(f"frozen manifest has no trial snapshot for {', '.join(no_snapshot)}")
    if (manifest.get("_combination") or {}).get("status") == "fitted" and "_trials_all" not in manifest:
        raise PipelineError("frozen manifest has no all-strategy trial snapshot for the combination; re-run freeze")
    return strategies


def _final_run(
    p: Paths,
    manifest: dict,
    strategies: dict[str, Strategy],
    period: Period,
    dev_val: Period,
    guard: HoldoutGuard,
    stage: str,
    verdicts_path: Path,
    rerun_label: str | None = None,
    banner: str | None = None,
    extra_notes: Sequence[str] = (),
) -> dict[str, dict]:
    """The holdout code path: survivors, the combination and both baselines at 1x, 2x and
    maker costs on ``period``, judged by ``pass_bar`` with ``dev_val`` as the earlier
    history, then verdicts and the report. Shared by ``holdout`` and ``rehearse``."""
    trials = manifest.get("_trials", {})
    costs = [_one_x(), _two_x(), _maker()]
    base: dict[str, list[BacktestResult]] = {
        b: evaluate_many(REGISTRY[b](), period, costs, guard, p.cache) for b in BASELINES}
    bh, ma = base["buyhold_btc"][0], base["ma_btc"][0]

    verdicts: dict[str, dict] = {}
    rows, equity, dd = [], {}, {}
    maker_notes = []
    daily = {"h1": {}, "h2": {}, "mk": {}, "dv": {}}
    for n, strat in strategies.items():
        n_trials, sharpes = int(trials[n]["n_trials"]), list(trials[n]["sharpes"])
        h1, h2, mk = evaluate_many(strat, period, costs, guard, p.cache)
        dv = evaluate(strat, dev_val, _one_x(), guard, p.cache)
        gate = pass_bar(h1, h2, dv, bh, ma, n_trials, sharpes)
        verdicts[n] = {"label": gate.label, "passed": gate.passed, "checks": gate.checks, "values": gate.values}
        rows.append(_row(n, h1, gate.label, n_trials, h2, gate.values["deflated_sharpe"]))
        equity[n], dd[n] = h1.equity, _drawdown(h1.equity)
        maker_notes.append((n, mk))
        for key, res in (("h1", h1), ("h2", h2), ("mk", mk), ("dv", dv)):
            daily[key][n] = daily_returns(res.returns)

    comb = manifest.get("_combination", {})
    weights = pd.Series(comb.get("weights", {}), dtype=float)
    if comb.get("status") == "fitted" and (weights != 0).any():
        c = {k: _synthetic_result(combine_returns(pd.DataFrame(v), weights)) for k, v in daily.items()}
        n_trials = int(manifest["_trials_all"]["n_trials"])
        trial_sharpes = list(manifest["_trials_all"]["sharpes"])
        gate = pass_bar(c["h1"], c["h2"], c["dv"], bh, ma, n_trials, trial_sharpes)
        verdicts[COMBINATION] = {"label": gate.label, "passed": gate.passed, "checks": gate.checks,
                                 "values": gate.values, "weights": comb["weights"]}
        rows.append(_row(COMBINATION, c["h1"], gate.label, n_trials, c["h2"], gate.values["deflated_sharpe"]))
        equity[COMBINATION], dd[COMBINATION] = c["h1"].equity, _drawdown(c["h1"].equity)
        maker_notes.append((COMBINATION, c["mk"]))

    for b in BASELINES:
        h1, h2, mk = base[b]
        verdicts[b] = {"label": "baseline", "values": {
            "total_return": total_return(h1.returns), "sharpe": sharpe(h1.returns, BARS_PER_YEAR[h1.freq])}}
        rows.append(_row(b, h1, "baseline", None, h2))
        equity[b], dd[b] = h1.equity, _drawdown(h1.equity)
        maker_notes.append((b, mk))

    _write_json(verdicts_path, verdicts)
    notes = list(extra_notes) + _common_notes(p)
    notes.append("Variants tried and the deflated Sharpe pool each strategy family (every s4_pairs_* "
                 "variant counts for each pairs strategy); the combination counts every logged variant "
                 f"of every strategy ({int((manifest.get('_trials_all') or {}).get('n_trials', 0))}).")
    notes.append("The Sharpe gates compare Sharpe ratios on daily-compounded returns; the table shows "
                 "Sharpe at each strategy's own bar frequency.")
    if COMBINATION in verdicts:
        notes.append("The combination rebalances daily between strategies at fixed weights; "
                     "that rebalancing is not charged.")
        notes.append(COMBINATION_NOTE)
    else:
        notes.append(f"No combination was run ({comb.get('reason', 'not fitted')}).")
    for n, mk in maker_notes:
        notes.append(
            f"Maker-fee scenario ({_fmt_bps(config.MAKER_FEE_BPS)} bps fees, {config.SLIPPAGE_BPS:g} bps slippage, "
            "not used by the gates): "
            f"{n} total return {total_return(mk.returns) * 100:.1f}%, "
            f"Sharpe {sharpe(mk.returns, BARS_PER_YEAR[mk.freq]):.2f}.")
    write_report(ReportData(stage, rows, equity, dd, notes, rerun_label=rerun_label, banner=banner),
                 p.report_dir(stage))
    return verdicts


def holdout(root: Path, rerun_reason: str | None = None, git_info: GitInfo = None) -> dict[str, dict]:
    """Open the holdout once and apply the pass bar to the frozen survivors.

    Every check that can fail predictably runs before the guard opens the holdout.
    """
    p = Paths(Path(root))
    guard = _guard(p, git_info)
    manifest = guard.frozen_manifest()  # the frozen selection, not the live selected.json
    strategies = _pre_open_checks(p, manifest)
    if (rerun_reason or "").strip() and not guard.is_open:
        raise PipelineError("no holdout run to re-run yet; run holdout without --rerun-reason first")
    guard.open(rerun_reason)  # also checks the worktree, HEAD and package versions against the freeze
    return _final_run(p, manifest, strategies, HOLDOUT, DEV_VAL, guard, "holdout", p.verdicts,
                      rerun_label=guard.rerun_label)


def rehearse(root: Path) -> dict[str, dict]:
    """Run the full holdout code path on a stand-in period (VALIDATION, 2024) with
    DEV as the earlier history. Never opens, writes or otherwise changes the guard.

    Uses the frozen manifest when there is one, else the live selection with a fresh
    trial snapshot (so it can run before the freeze too).
    """
    p = Paths(Path(root))
    guard = _guard(p, None)  # read only: frozen_manifest() and the is_open check in evaluate
    if guard.is_frozen:
        manifest, source = guard.frozen_manifest(), "frozen manifest"
    else:
        sel = _load_selected(p)
        names = _strategy_names(sel)
        pending = [n for n in names if sel[n].get("status") not in DECIDED]
        if not names or pending:
            raise PipelineError("run validate first")
        if "_combination" not in sel:
            raise PipelineError("run combine first")
        manifest = dict(sel)
        manifest.update(_trial_snapshot(p, names))
        source = "live selection (not frozen yet)"
    strategies = _pre_open_checks(p, manifest)
    notes = [f"Rehearsal: the holdout code path run on {REHEARSAL_PERIOD.name} "
             f"({REHEARSAL_PERIOD.start.date()} to {REHEARSAL_PERIOD.end.date()}) as a stand-in for the holdout, "
             f"with {DEV.name} as the earlier history. Selection from the {source}. "
             "The holdout guard was not touched, and bars from 2025 on are dropped before any signal is computed."]
    return _final_run(p, manifest, strategies, REHEARSAL_PERIOD, DEV, guard, "rehearsal",
                      p.rehearsal_verdicts, banner=REHEARSAL_BANNER, extra_notes=notes)


# ---------------------------------------------------------------- stage 3 replay

REPLAY_STRATEGY = "s1_hp_trend"


def _jsonable(obj: object) -> object:
    """Strict-JSON copy: NaN and infinities become null, numpy scalars become Python ones."""
    if isinstance(obj, Mapping):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, np.generic):
        obj = obj.item()
    if isinstance(obj, float) and not np.isfinite(obj):
        return None
    return obj


def _write_strict_json(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(_jsonable(obj), indent=2, sort_keys=True, allow_nan=False))
    os.replace(tmp, path)


def _replay_refusals(p: Paths, guard: HoldoutGuard, name: str) -> dict:
    """The frozen params of ``name``, after every refusal that needs no heavy work."""
    if not guard.is_frozen:
        raise PipelineError("no freeze recorded; freeze first (`python -m cryptobt freeze`)")
    try:
        manifest = guard.frozen_manifest()
    except holdout_guard.HoldoutNotFrozen as e:
        raise PipelineError(f"{e}; freeze first") from e
    except holdout_guard.FreezeTampered as e:
        raise PipelineError(str(e)) from e
    if name not in _strategy_names(manifest):
        raise PipelineError(f"{name} is not in the frozen manifest")
    verdicts = json.loads(p.verdicts.read_text()) if p.verdicts.exists() else {}
    label = (verdicts.get(name) or {}).get("label")
    if label != "pass":
        raise PipelineError(f"{name} did not pass the holdout (verdict: {label or 'none recorded'}); "
                            "only a holdout survivor is replayed")
    return dict(manifest[name]["params"])


def _equity_drawdown(equity: pd.Series, capital: float) -> float:
    """Max drawdown of the 15-minute equity rebased to 1, the starting capital counted as the first peak."""
    curve = np.concatenate([[1.0], equity.to_numpy(dtype=float) / capital])
    peak = np.maximum.accumulate(curve)
    return float(np.nanmax(1.0 - curve / peak))


def _mean(s: pd.Series) -> float:
    return float(s.mean()) if len(s) else float("nan")


def _run_record(period: Period, capital: float, reference: bool, res, track) -> dict:
    return {
        "period": period.name,
        "capital": float(capital),
        "reference": reference,
        "total_return": total_return(res.daily_returns),
        "daily_sharpe": sharpe(res.daily_returns, 365),
        "max_drawdown": _equity_drawdown(res.equity, capital),
        "fees_paid": res.fees_paid,
        "funding_paid": res.funding_paid,
        "untradable_days": int(res.untradable_days),
        "mean_intended_gross": _mean(res.intended_gross),
        "mean_actual_gross": _mean(res.actual_gross),
        "loss_limit_days": int(res.loss_limit_days),
        "rejected_orders": int(res.rejected_orders),
        "tracking": asdict(track),
    }


def _replay_notes(include_holdout: bool) -> list[str]:
    ticks = ", ".join(f"{s.removesuffix('USDT')} {t:g}" for s, t in config.COINBASE_TICKS.items())
    sizes = ", ".join(f"{s.removesuffix('USDT')} {size:g}" for s, (size, _) in config.COINBASE_CONTRACTS.items())
    notes = [
        f"Tick sizes per contract ({ticks}) are taken from the contract specifications; verify them "
        "against Coinbase before trading live.",
        f"Contract sizes: {sizes}. Orders are whole contracts, minimum 1; gross exposure is capped at "
        f"{config.GROSS_CAP:g}x of equity after rounding, and the venue leverage cap is "
        f"{config.VENUE_LEVERAGE_CAP:g}x.",
        "Funding uses Binance rates as a proxy for Coinbase funding; a long pays when the rate is "
        "positive, the same as the harness.",
        f"Fees are charged in dollars per contract per side: the larger of {config.COMMISSION_BPS / 100:g}% of "
        f"contract notional and ${config.COMMISSION_MIN_USD:.2f}, plus a ${config.EXCHANGE_FEE_USD:.2f} "
        f"exchange fee, with {config.SLIPPAGE_BPS:g} bps slippage applied against each fill. The harness "
        "charges the same rule as fixed bps per coin at 2026-10-31 prices.",
        "Daily targets were recomputed live each day from the strategy's own signal and sizing code on "
        "trailing data only. They do not depend on capital, so each period's targets were computed once "
        "and reused for every capital.",
        f"The {config.DAILY_LOSS_LIMIT * 100:g}% daily loss limit is checked on every 15-minute bar; after a "
        "breach the bot flattens at the next bar's open and stays flat until 00:00 UTC.",
        "Mean actual gross is measured at bar-open prices on each day's rebalance; mean intended gross is "
        "the sum of absolute target weights. An untradable day has a non-zero target but rounds to zero "
        "contracts in every coin.",
        "The harness reference is the research backtest of the same frozen strategy at 1x costs on daily "
        "bars over the same period.",
        "The replay's worst drawdown is measured on 15-minute equity, with starting capital as the first "
        "peak. That is stricter than the research harness's daily figures, so the two are not directly "
        "comparable.",
    ]
    if include_holdout:
        notes.append("The holdout has been opened, so the holdout period is replayed too.")
    return notes


def replay(root: Path, strategy_name: str = REPLAY_STRATEGY, git_info: GitInfo = None) -> dict:
    """Replay the frozen holdout survivor through the 15-minute bot loop on a simulated Coinbase
    exchange, compare it with the harness and search the capital grid for the minimum capital.

    Writes ``state/replay.json`` and ``reports/replay/report.html`` only after every run succeeded.
    """
    # Imported here: cryptobt.bot.targets imports this module at load time.
    from cryptobt.bot.compare import min_capital, tracking
    from cryptobt.bot.loop import record_targets, replay as bot_replay

    p = Paths(Path(root))
    guard = _guard(p, git_info)
    params = _replay_refusals(p, guard, strategy_name)
    strategy = _build(strategy_name, params)
    commit = guard.git_info()[0]

    grid = [float(c) for c in config.CAPITAL_GRID]
    replay_capital = float(config.REPLAY_CAPITAL)
    capitals = sorted(set(grid) | {replay_capital})
    reference_capital = float(config.REFERENCE_CAPITAL)
    periods = [DEV, VALIDATION] + ([HOLDOUT] if guard.is_open else [])

    bars15 = load_bars(strategy.symbols, "15min", p.cache)
    funding = load_funding(strategy.symbols, p.cache)

    runs: list[dict] = []
    by_capital: dict[float, dict[str, object]] = {c: {} for c in grid}
    ref_tracks: list[bool] = []
    dd_failed: list[str] = []
    equity: dict[str, dict[str, pd.Series]] = {}
    curves: dict[str, dict[float, pd.Series]] = {}
    harness_daily: dict[str, pd.Series] = {}
    for period in periods:
        harness = evaluate(strategy, period, _one_x(), guard, p.cache)
        h_daily = daily_returns(harness.returns)
        harness_daily[period.name] = h_daily
        targets = record_targets(strategy, bars15, funding, period.start, period.end_exclusive)
        curves[period.name] = {}
        for capital, reference in [(reference_capital, True)] + [(c, False) for c in capitals]:
            res = bot_replay(strategy, bars15, funding, capital, period.start, period.end_exclusive,
                             targets=targets)
            track = tracking(res.daily_returns, h_daily)
            rec = _run_record(period, capital, reference, res, track)
            runs.append(rec)
            if reference:
                ref_tracks.append(track.tracks)
                continue
            curves[period.name][capital] = res.equity
            if capital in by_capital:
                by_capital[capital][period.name] = track
            if capital == replay_capital and not rec["max_drawdown"] <= config.MAX_DRAWDOWN_LIMIT:
                dd_failed.append(period.name)

    min_cap = min_capital(by_capital)
    reference_tracks = bool(ref_tracks) and all(ref_tracks)
    drawdown_ok = not dd_failed

    for period in periods:
        lines = {f"${replay_capital:,.0f}": curves[period.name][replay_capital]}
        if min_cap is not None and min_cap != replay_capital:
            lines[f"${min_cap:,.0f} (minimum capital)"] = curves[period.name][min_cap]
        lines["harness (1x costs)"] = (1.0 + harness_daily[period.name]).cumprod()
        equity[period.name] = lines

    data = {
        "strategy": strategy_name,
        "params": params,
        "periods": [{"name": pr.name, "start": pr.start.date().isoformat(),
                     "end": None if pr.end is None else pr.end.date().isoformat()} for pr in periods],
        "capital_grid": grid,
        "replay_capital": replay_capital,
        "reference_capital": reference_capital,
        "runs": runs,
        "min_capital": min_cap,
        "reference_tracks": reference_tracks,
        "drawdown_500_ok": drawdown_ok,
        "max_drawdown_limit": config.MAX_DRAWDOWN_LIMIT,
        "tracking_definition": tracking_definition(config.TRACK_MIN_CORR, config.TRACK_MAX_ANN_DIFF),
        "commit": commit,
        "generated_at": _now(),
    }
    data = _jsonable(data)

    rows = [ReplayRow(
        period=r["period"], capital=r["capital"], reference=r["reference"],
        total_return=r["total_return"], daily_sharpe=r["daily_sharpe"], max_drawdown=r["max_drawdown"],
        fees_paid=r["fees_paid"], funding_paid=r["funding_paid"], untradable_days=r["untradable_days"],
        mean_intended_gross=r["mean_intended_gross"], mean_actual_gross=r["mean_actual_gross"],
        loss_limit_days=r["loss_limit_days"], rejected_orders=r["rejected_orders"],
        corr=r["tracking"]["corr"], ann_diff=r["tracking"]["ann_diff"], tracks=r["tracking"]["tracks"],
    ) for r in data["runs"]]
    report = ReplayReport(
        strategy=strategy_name, params=params, commit=commit, periods=[pr.name for pr in periods],
        capitals=capitals, reference_capital=reference_capital, rows=rows, equity=equity,
        min_capital=min_cap, reference_tracks=reference_tracks, drawdown_500_ok=drawdown_ok,
        max_drawdown_limit=config.MAX_DRAWDOWN_LIMIT, notes=_replay_notes(guard.is_open),
        track_min_corr=config.TRACK_MIN_CORR, track_max_ann_diff=config.TRACK_MAX_ANN_DIFF,
        replay_capital=replay_capital, failed_periods=dd_failed,
        period_days={k: int(len(v)) for k, v in harness_daily.items()},
    )
    write_replay_report(report, p.report_dir("replay"))
    _write_strict_json(p.replay, data)
    return data


# ---------------------------------------------------------------- basis check

def _find_perp(products: list[dict], root_unit: str) -> str | None:
    """Pick the perpetual-style future for ``root_unit`` (e.g. BTC) from a products list."""
    for prod in products:
        details = prod.get("future_product_details") or {}
        unit = str(details.get("contract_root_unit") or prod.get("base_currency_id") or "").upper()
        expiry = str(details.get("contract_expiry_type") or "").upper()
        label = f"{prod.get('display_name', '')} {details.get('group_description', '')}".upper()
        if unit == root_unit and (expiry == "PERPETUAL" or "PERP" in label):
            return str(prod["product_id"])
    return None


def _coinbase_closes(product_id: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.Series:
    out: dict[pd.Timestamp, float] = {}
    t = start
    while t < end:
        t2 = min(t + pd.Timedelta(days=_CANDLE_CHUNK_DAYS), end)
        resp = requests.get(
            f"{COINBASE}/market/products/{product_id}/candles",
            params={"start": str(int(t.timestamp())), "end": str(int(t2.timestamp())),
                    "granularity": "ONE_DAY"},
            timeout=30,
        )
        resp.raise_for_status()
        for c in resp.json()["candles"]:
            out[pd.Timestamp(int(c["start"]), unit="s", tz="UTC").normalize()] = float(c["close"])
        t = t2
    return pd.Series(out, dtype=float).sort_index()


def basis(root: Path) -> dict:
    """Compare Coinbase perpetual-style futures daily closes with Binance (bps).

    Never raises: any failure writes {"status": "unavailable", "reason": ...}.
    """
    p = Paths(Path(root))
    since = BASIS_SINCE
    end = pd.Timestamp.now(tz="UTC").normalize()
    try:
        resp = requests.get(f"{COINBASE}/market/products", params={"product_type": "FUTURE"}, timeout=30)
        resp.raise_for_status()
        products = resp.json()["products"]
        result: dict[str, dict] = {}
        for unit, sym in (("BTC", "BTCUSDT"), ("ETH", "ETHUSDT")):
            pid = _find_perp(products, unit)
            if pid is None:
                raise ValueError(f"no perpetual-style {unit} future in the products list")
            cb = _coinbase_closes(pid, since, end)
            bn = load_bars([sym], "1D", p.cache)[sym]["close"]
            both = pd.concat({"cb": cb, "bn": bn}, axis=1, sort=True).dropna()
            both = both[both.index >= since]
            if both.empty:
                raise ValueError(f"no overlapping days for {unit}")
            gap = ((both["cb"] - both["bn"]).abs() / both["bn"] * 1e4).to_numpy()
            result[unit] = {"product_id": pid, "n_days": int(len(gap)),
                            "mean_abs_bps": float(np.mean(gap)),
                            "p95_abs_bps": float(np.percentile(gap, 95))}
        data = {"status": "ok", "since": since.date().isoformat(), "symbols": result}
    except Exception as e:  # noqa: BLE001  never block the pipeline on this check
        data = {"status": "unavailable", "reason": f"{type(e).__name__}: {e}"}
    _write_json(p.basis, data)
    return data
