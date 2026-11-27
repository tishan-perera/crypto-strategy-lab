"""Command line: ``python -m cryptobt <command> [--root DIR] ...``."""
from __future__ import annotations

import argparse
import errno
import os
import subprocess
import sys
from pathlib import Path

import requests

from cryptobt import config, pipeline
from cryptobt.data.binance import CorruptDownload
from cryptobt.paper import launchd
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
    paper = sub.add_parser("paper", parents=[common], help="paper trading: bot, dashboard, launchd setup")
    ps = paper.add_subparsers(dest="paper_cmd", required=True)
    agents = argparse.ArgumentParser(add_help=False)
    agents.add_argument("--agents-dir", type=Path, default=launchd.DEFAULT_AGENTS_DIR,
                        help="where launchd agent files live (default: ~/Library/LaunchAgents)")
    ps.add_parser("run", parents=[common], help="run the paper bot until it is stopped")
    ps.add_parser("start", parents=[common, agents],
                  help="clear a Stop so the bot can run again, and print how to restart it")
    pd_ = ps.add_parser("dashboard", parents=[common], help="serve the dashboard on 127.0.0.1")
    pd_.add_argument("--port", type=int, default=config.DASHBOARD_PORT)
    pu = ps.add_parser("url", parents=[common], help="print the dashboard link, including its key")
    pu.add_argument("--port", type=int, default=config.DASHBOARD_PORT)
    po = ps.add_parser("open", parents=[common],
                       help="open the dashboard in Google Chrome (or --browser), logged in")
    po.add_argument("--port", type=int, default=config.DASHBOARD_PORT)
    po.add_argument("--browser", default="Google Chrome",
                    help="macOS app name to open the link in (default: Google Chrome)")
    ps.add_parser("status", parents=[common], help="print a short summary of the paper bot")
    ps.add_parser("install", parents=[common, agents],
                  help="write the launchd agent files and print the commands to load them")
    ps.add_parser("uninstall", parents=[common, agents],
                  help="print the commands that stop and remove the launchd agents")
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


def _build_runner(root: Path):
    """The live runner: public Coinbase prices, files under ``root/paper``."""
    from cryptobt.paper.coinbase import CoinbasePublic
    from cryptobt.paper.feed import LiveFeed
    from cryptobt.paper.runner import PaperRunner
    from cryptobt.paper.store import PaperStore

    store = PaperStore(root / "paper")
    feed = LiveFeed(CoinbasePublic(), config.PAPER_PRODUCTS, store=store)
    from cryptobt.paper.version import head_commit

    return PaperRunner(store, feed, freeze_path=root / "state" / "freeze.json",
                       protocol_path=root / "paper_protocol.json", code_commit=head_commit)


def _take_lock(paper_dir: Path):
    """Non-blocking exclusive lock on ``bot.lock``; the returned file keeps it until exit.
    None if another process holds it."""
    import fcntl

    paper_dir.mkdir(parents=True, exist_ok=True)
    f = open(paper_dir / "bot.lock", "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def _dashboard_url(store, port: int) -> str:
    """The logged-in link. Always 127.0.0.1: the login cookie belongs to that exact host."""
    return f"http://127.0.0.1:{port}/?key={store.key()}"


def _paper(args, root: Path) -> int:
    from cryptobt.paper.store import PaperStore

    cmd = args.paper_cmd
    if cmd == "run":
        lock = _take_lock(root / "paper")
        if lock is None:
            # exit 0 on purpose: launchd restarts a program that exits non-zero, which would loop
            print("Another paper bot is already running (it holds paper/bot.lock). "
                  "Not starting a second one. Exiting 0 so launchd does not restart this copy.")
            return 0
        runner = _build_runner(root)
        if runner.start(clear_stop=False) == 0:
            print("The bot is stopped, so it did not start. To run it again: python -m cryptobt paper start")
            return 0
        return runner.run_forever()
    if cmd == "start":
        store = PaperStore(root / "paper")
        state = store.load_state()
        if state is None:
            print("No saved state yet, so there is nothing to clear.")
        elif state.get("stopped"):
            state["stopped"] = False
            store.save_state(state)
            store.append_event("command", cmd="start", source="cli")
            print("Stop cleared.")
        else:
            print("The bot isn't stopped.")
        if launchd.plist_path(args.agents_dir, launchd.BOT_LABEL).exists():
            print("Restart the bot by running this in Terminal:")
            print(f"  {launchd.KICKSTART}")
        else:
            print("The login agent is not installed. To run the bot in a Terminal window instead:")
            print("  python -m cryptobt paper run")
        return 0
    if cmd == "dashboard":
        from cryptobt.dashboard import server

        store = PaperStore(root / "paper")
        if sys.stdout.isatty():
            print(f"Dashboard: http://127.0.0.1:{args.port}/?key={store.key()}", flush=True)
        else:  # never write the key into a log file
            print(f"Dashboard running on 127.0.0.1:{args.port}. "
                  "Get the link with: python -m cryptobt paper url", flush=True)
        try:
            server.serve(port=args.port, store=store, state_dir=root / "state", alerts=True)
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                raise
            print(f"The dashboard is already running on 127.0.0.1:{args.port} "
                  "(the login agent starts it).", flush=True)
            if sys.stdout.isatty():
                print(f"Open: {_dashboard_url(store, args.port)}", flush=True)
            else:
                print("Open it with: python -m cryptobt paper open", flush=True)
        return 0
    if cmd == "url":
        print(_dashboard_url(PaperStore(root / "paper"), args.port))
        return 0
    if cmd == "open":
        url = _dashboard_url(PaperStore(root / "paper"), args.port)
        for argv in (["open", "-a", args.browser, url], ["open", url]):
            try:
                if subprocess.run(argv, check=False, capture_output=True).returncode == 0:
                    print(f"Opened the dashboard in {args.browser if '-a' in argv else 'your default browser'}.")
                    return 0
            except OSError:
                break  # no `open` command (not macOS)
        print("Couldn't open a browser. Paste this link into Chrome:")
        print(url)
        return 0
    if cmd == "status":
        snap = PaperStore(root / "paper").read_snapshot()
        if snap is None:
            print("The paper bot hasn't run yet. Start it with: python -m cryptobt paper run")
            return 0
        equity = snap.get("equity")
        print(f"status: {snap.get('status')}")
        print(f"equity: {'n/a' if equity is None else f'${equity:,.2f}'}")
        proto = snap.get("protocol")
        if isinstance(proto, dict):
            print(f"day {proto.get('day_n')} of {proto.get('length_days')} "
                  f"(paper test ends {str(proto.get('end'))[:10]})")
        else:
            print(f"day {snap.get('day_n')}")
        print(f"last check: {snap.get('last_check') or 'never'}")
        from cryptobt.paper.version import head_commit
        running, head = snap.get("code_commit"), head_commit()
        print(f"code: {str(running)[:7] if running else 'unknown'}"
              + (f" (checkout is at {head[:7]}: restart the bot to run it)"
                 if running and head and running != head else ""))
        needs = snap.get("needs_you") or []
        print("needs you: " + ("nothing" if not needs else f"{len(needs)} item(s)"))
        for item in needs:
            print(f"  - {item.get('text')}")
        return 0
    if cmd == "install":
        for line in launchd.install(args.agents_dir, os.path.abspath(sys.executable), root):
            print(line)
        return 0
    for line in launchd.uninstall_lines(args.agents_dir):  # uninstall
        print(line)
    return 0


def main(argv: list[str] | None = None, git_info=None) -> int:
    args = _parser().parse_args(argv)
    # --root may come before or after the command
    if args.cmd == "paper":
        root = Path(getattr(args, "root", pipeline.PROJECT_DIR)).resolve()
    else:
        root = Path(getattr(args, "root", "."))
    warning = pipeline.root_warning(root)
    if warning:
        print(warning, file=sys.stderr)
    try:
        if args.cmd == "paper":
            return _paper(args, root)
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
