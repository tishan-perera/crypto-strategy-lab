"""Read-only environment check: ``python -m cryptobt setup check``.

Verifies that a checkout can run the frozen research and the paper bot. Writes nothing.
"""
from __future__ import annotations

import json
import socket
import sys
from dataclasses import dataclass
from pathlib import Path

from cryptobt import config
from cryptobt.paper import launchd

DATA_SYMBOLS = ("BTCUSDT", "ETHUSDT")
HOLDOUT_STRATEGY = "s1_hp_trend"


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    required: bool
    detail: str


def default_port_probe(port: int) -> str:
    """'in use' if something accepts a connection on 127.0.0.1:port, else 'free'. Never binds."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return "in use"
    except OSError:
        return "free"


def _package() -> Check:
    try:
        import cryptobt  # noqa: F401
    except ImportError as e:
        return Check("package", False, True, f"cryptobt does not import: {e}")
    if sys.prefix == sys.base_prefix:
        return Check("package", False, True, "cryptobt imports, but this is not a virtual environment")
    return Check("package", True, True, f"cryptobt imports in venv {sys.prefix}")


def _freeze(state_dir: Path) -> Check:
    from cryptobt.evaluate.holdout import FreezeTampered, HoldoutGuard, HoldoutNotFrozen

    # the stub keeps the tamper check independent of git and of a clean worktree
    guard = HoldoutGuard(state_dir, git_info=lambda: ("", False))
    try:
        guard.frozen_manifest()
    except (FreezeTampered, HoldoutNotFrozen) as e:
        return Check("freeze", False, True, str(e))
    return Check("freeze", True, True, "freeze.json matches freeze.sha256")


def _holdout(state_dir: Path) -> Check:
    path = state_dir / "holdout_verdicts.json"
    try:
        label = json.loads(path.read_text())[HOLDOUT_STRATEGY]["label"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        return Check("holdout", False, True, f"cannot read {HOLDOUT_STRATEGY} verdict: {e!r}")
    return Check("holdout", label == "pass", True, f"{HOLDOUT_STRATEGY} label is {label!r}")


def _data(root: Path, enabled: bool) -> Check:
    if not enabled:
        return Check("data", True, False, "skipped (--no-data)")
    missing = [s for s in DATA_SYMBOLS
               if not any((root / "data_cache" / "klines" / s).glob("*.zip"))]
    if missing:
        return Check("data", False, True, "no zip files for " + ", ".join(missing))
    return Check("data", True, True, "kline zips present for " + ", ".join(DATA_SYMBOLS))


def _protocol(root: Path) -> Check:
    """The 8-week paper-test protocol is fixed in advance: paper_protocol.json must match the
    sha256 recorded next to it (the same check the bot makes before showing the Paper test)."""
    from cryptobt.paper import protocol

    proto, problem = protocol.load(root / "paper_protocol.json")
    if proto is None:
        return Check("protocol", False, True, problem or "paper_protocol.json can't be read")
    return Check("protocol", True, True,
                 f"paper_protocol.json matches paper_protocol.sha256 "
                 f"({proto['length_days']} days from {str(proto['paper_start'])[:10]})")


def run_checks(root: Path, data: bool = True, agents_dir: Path | None = None,
               port_probe=None) -> list[Check]:
    root = Path(root)
    agents_dir = Path(agents_dir) if agents_dir is not None else launchd.DEFAULT_AGENTS_DIR
    probe = port_probe or default_port_probe
    checks = [_package(), _freeze(root / "state"), _holdout(root / "state"), _data(root, data),
              _protocol(root)]
    missing = [label for label in launchd.LABELS.values()
               if not launchd.plist_path(agents_dir, label).exists()]
    checks.append(Check("agents", not missing, False,
                        "both launch agents installed" if not missing
                        else "not installed: " + ", ".join(missing)))
    record = root / "paper" / "state.json"
    checks.append(Check("paper_record", record.exists(), False,
                        "paper/state.json present" if record.exists() else "no paper record yet"))
    checks.append(Check("port", True, False,
                        f"port {config.DASHBOARD_PORT} is {probe(config.DASHBOARD_PORT)}"))
    return checks


def exit_code(checks) -> int:
    return 0 if all(c.ok for c in checks if c.required) else 1


def format_line(check: Check) -> str:
    if not check.required:
        status = "INFO"
    else:
        status = "PASS" if check.ok else "FAIL"
    return f"{status} {check.name}: {check.detail}"
