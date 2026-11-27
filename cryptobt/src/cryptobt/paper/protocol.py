"""The paper-test protocol: how long paper trading runs and what counts as a pass, fixed in
advance in ``cryptobt/paper_protocol.json`` (committed, with a sha256 sidecar) so it can't be
bent once results come in. Evaluation only reads numbers the runner already computes.

Checks (thresholds from the file):
  - replay_corr: daily-return correlation with the replay of the same days >= replay_corr_min
  - max_drawdown: worst paper drawdown < max_drawdown_max (fails at once when breached)
  - uptime: share of 15-minute checks made >= uptime_min_pct
  - no_open_replay_alert: no unexplained paper-vs-replay drift alert open at the end
Before the end every check but a breached drawdown is "pending" (with its current value);
at the end each is "pass" or "fail".
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pandas as pd

DAY = pd.Timedelta(days=1)


def _digest_path(path: Path) -> Path:
    return path.with_suffix(".sha256")


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_digest(path: Path) -> None:
    """Record the protocol's sha256 next to it (done once, when the protocol is decided)."""
    path = Path(path)
    _digest_path(path).write_text(_digest(path) + "\n", encoding="utf-8")


def load(path: Path | None) -> tuple[dict | None, str | None]:
    """(protocol, None), or (None, problem) when it is missing, unreadable or edited."""
    if path is None:
        return None, None
    path = Path(path)
    if not path.exists():
        return None, f"The paper-test protocol {path.name} is missing."
    sidecar = _digest_path(path)
    try:
        recorded = sidecar.read_text(encoding="utf-8").strip()
    except OSError:
        return None, f"The paper-test protocol has no recorded sha256 ({sidecar.name})."
    if recorded != _digest(path):
        return None, ("The paper-test protocol changed after it was fixed. Restore it from "
                      "git, or record a deliberate change in git first.")
    try:
        proto = json.loads(path.read_text(encoding="utf-8"))
        int(proto["length_days"]), pd.Timestamp(proto["paper_start"])
        dict(proto["checks"])
    except (ValueError, KeyError, TypeError) as e:
        return None, f"The paper-test protocol can't be read: {e}"
    return proto, None


def _num(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def evaluate(proto: dict, paper_start: pd.Timestamp, now: pd.Timestamp, snap: dict) -> dict:
    """Day count and each check's status. ``snap`` needs ``stats`` and ``comparison``."""
    start = pd.Timestamp(proto["paper_start"])
    start = start.tz_localize("UTC") if start.tzinfo is None else start.tz_convert("UTC")
    length = int(proto["length_days"])
    end = start + length * DAY
    done = now >= end
    stats = snap.get("stats") or {}
    cmp = snap.get("comparison") or {}
    th = proto["checks"]

    def final(ok: bool | None) -> str:
        if not done:
            return "pending"
        return "pass" if ok else "fail"

    corr, dd = _num(cmp.get("corr")), _num(stats.get("max_drawdown"))
    up, alert = _num(stats.get("uptime_pct")), bool(cmp.get("alert"))
    dd_max = float(th["max_drawdown_max"])
    checks = [
        {"id": "replay_corr", "label": "Tracks the replay of the same days",
         "threshold": float(th["replay_corr_min"]), "value": corr, "unit": "corr",
         "status": final(corr is not None and corr >= float(th["replay_corr_min"]))},
        {"id": "max_drawdown", "label": "Worst drawdown under the limit",
         "threshold": dd_max, "value": dd, "unit": "pct",
         "status": "fail" if dd is not None and dd >= dd_max
         else final(dd is not None and dd < dd_max)},
        {"id": "uptime", "label": "Checks made on time",
         "threshold": float(th["uptime_min_pct"]), "value": up, "unit": "pct100",
         "status": final(up is not None and up >= float(th["uptime_min_pct"]))},
    ]
    if th.get("no_open_replay_alert"):
        checks.append({"id": "no_open_replay_alert", "label": "No unexplained drift from the replay",
                       "threshold": None, "value": alert, "unit": "flag",
                       "status": final(not alert)})
    problem = None
    if paper_start is not None and abs(paper_start - start) > pd.Timedelta(minutes=1):
        problem = (f"The paper-test protocol's start {start.isoformat()} differs from the "
                   f"bot's paper start {paper_start.isoformat()}.")
    return {
        "day_n": max(1, min(length, (now.normalize() - start.normalize()).days + 1)),
        "length_days": length,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "complete": bool(done),
        "decided_on": proto.get("decided_on"),
        "checks": checks,
        "problem": problem,
    }
