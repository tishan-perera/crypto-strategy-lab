"""Command line: ``python -m cryptobt <command> [--root DIR] ...``."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import requests

from cryptobt import pipeline
from cryptobt.data.binance import CorruptDownload
from cryptobt.evaluate.holdout import (
    CodeChanged,
    DirtyWorktree,
    GitUnavailable,
    FreezeTampered,
    HoldoutAlreadyOpened,
    HoldoutNotFrozen,
)

_EXPECTED = (pipeline.PipelineError, pipeline.HoldoutNotOpen, HoldoutAlreadyOpened, HoldoutNotFrozen,
             FreezeTampered, DirtyWorktree, CodeChanged, GitUnavailable, CorruptDownload, ValueError,
             FileNotFoundError, requests.RequestException)


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", type=Path, default=argparse.SUPPRESS,
                        help="directory holding data_cache/, state/ and reports/ (default: .)")
    ap = argparse.ArgumentParser(prog="python -m cryptobt", parents=[common],
                                 description="Crypto strategy backtest pipeline.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("download", parents=[common], help="download Binance archives (complete months)")
    d = sub.add_parser("develop", parents=[common], help="run one variant on development data and log it")
    d.add_argument("--strategy", required=True)
    d.add_argument("--param", action="append", default=[], metavar="K=V")
    s = sub.add_parser("select", parents=[common], help="choose a logged variant for validation")
    s.add_argument("--strategy", required=True)
    s.add_argument("--variant-id", type=int, required=True)
    s.add_argument("--rerun-reason")
    v = sub.add_parser("validate", parents=[common], help="apply the validation kill gate")
    v.add_argument("--rerun-reason")
    c = sub.add_parser("combine", parents=[common], help="fit Kakushadze-Yu weights on survivors")
    c.add_argument("--rerun-reason")
    sub.add_parser("freeze", parents=[common], help="freeze the selection before the holdout")
    h = sub.add_parser("holdout", parents=[common], help="open the holdout and apply the pass bar")
    h.add_argument("--rerun-reason")
    sub.add_parser("rehearse", parents=[common],
                   help="run the holdout code path on 2024 data without opening the holdout")
    sub.add_parser("basis", parents=[common], help="Coinbase vs Binance venue gap check")
    r = sub.add_parser("replay", parents=[common],
                       help="replay the holdout survivor through the bot loop and find the minimum capital")
    r.add_argument("--strategy", default=pipeline.REPLAY_STRATEGY)
    return ap


def _fmt(metrics: dict) -> str:
    return (f"sharpe {metrics['sharpe']:.2f}  total_return {metrics['total_return'] * 100:.1f}%  "
            f"max_drawdown {metrics['max_drawdown'] * 100:.1f}%")


def _replay_lines(data: dict) -> list[str]:
    mc = data["min_capital"]
    cap, limit = data["replay_capital"], data["max_drawdown_limit"] * 100
    ref = data["reference_capital"]
    if data["drawdown_500_ok"]:
        dd = f"${cap:,.0f} drawdown: within the {limit:.0f}% limit in every period"
    else:
        dd = f"${cap:,.0f} drawdown: over the {limit:.0f}% limit in at least one period (needs a human)"
    return [
        "minimum capital: " + (f"${mc:,.0f}" if mc is not None else "none on the grid"),
        dd,
        f"reference run (${ref:,.0f}): " + ("tracks the harness" if data["reference_tracks"]
                                           else "does not track the harness; explain before paper trading"),
    ]


def main(argv: list[str] | None = None, git_info=None) -> int:
    args = _parser().parse_args(argv)
    root = Path(getattr(args, "root", "."))  # --root may come before or after the command
    warning = pipeline.root_warning(root)
    if warning:
        print(warning, file=sys.stderr)
    try:
        if args.cmd == "download":
            pipeline.download(root)
            print("download complete")
        elif args.cmd == "develop":
            vid, metrics = pipeline.develop(root, args.strategy, pipeline.parse_params(args.param))
            print(f"{args.strategy}: {_fmt(metrics)}")
            print(f"variant id: {vid}")
        elif args.cmd == "select":
            entry = pipeline.select(root, args.strategy, args.variant_id, args.rerun_reason)
            print(f"selected {args.strategy} variant {entry['variant_id']}: {entry['params']}")
        elif args.cmd == "validate":
            gates = pipeline.validate(root, args.rerun_reason, git_info=git_info)
            for name, g in gates.items():
                print(f"{name}: {'validated' if g.passed else 'killed_at_validation'}")
            print(f"report: {root / 'reports' / 'validation' / 'report.html'}")
        elif args.cmd == "combine":
            comb = pipeline.combine(root, args.rerun_reason, git_info=git_info)
            if comb["status"] == "fitted":
                for k, w in comb["weights"].items():
                    print(f"{k}: {w:.3f}")
            else:
                print(f"combination skipped: {comb['reason']}")
        elif args.cmd == "freeze":
            digest = pipeline.freeze(root, git_info=git_info)
            print(f"frozen, manifest sha256 {digest}")
        elif args.cmd == "holdout":
            verdicts = pipeline.holdout(root, args.rerun_reason, git_info=git_info)
            for name, v in verdicts.items():
                print(f"{name}: {v['label']}")
            print(f"report: {root / 'reports' / 'holdout' / 'report.html'}")
        elif args.cmd == "rehearse":
            verdicts = pipeline.rehearse(root)
            for name, v in verdicts.items():
                print(f"{name}: {v['label']} (rehearsal)")
            print(f"report: {root / 'reports' / 'rehearsal' / 'report.html'}")
        elif args.cmd == "basis":
            data = pipeline.basis(root)
            if data["status"] == "ok":
                for k, v in data["symbols"].items():
                    print(f"{k}: mean {v['mean_abs_bps']:.1f} bps, p95 {v['p95_abs_bps']:.1f} bps")
            else:
                print(f"basis check unavailable: {data['reason']}")
        elif args.cmd == "replay":
            data = pipeline.replay(root, args.strategy, git_info=git_info)
            for line in _replay_lines(data):
                print(line)
            print(f"report: {root / 'reports' / 'replay' / 'report.html'}")
    except _EXPECTED as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
