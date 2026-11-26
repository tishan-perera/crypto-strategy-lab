"""The paper record against a replay of the same days.

The replay runs ``bot.loop.replay`` on the stored bars from the paper start, from the same flat
capital, with the paper bot's recorded daily targets and the funding it was charged, but with
no downtime, pauses or manual actions. So the gap between the two is the cost of downtime and
of manual actions. Days with downtime, a manual pause or flatten, a command or a stale-data
pause are "explained" (the runner keeps ``state["explained_days"]``), and so is the day after
each, since positions only resync at the next rebalance. The alert measures the drift since
the gap at the latest explained day; a drift above ``REPLAY_GAP_ALERT`` of capital on an
unexplained day points to a bug.

No I/O except through the injected store.
"""
from __future__ import annotations

import math

import pandas as pd

from cryptobt.bot.compare import tracking
from cryptobt.bot.loop import replay
from cryptobt.config import REPLAY_GAP_ALERT

BAR = pd.Timedelta(minutes=15)
DAY = pd.Timedelta(days=1)
BAR_COLS = ["open", "high", "low", "close", "volume", "stale"]


def _ts(x) -> pd.Timestamp:
    t = pd.Timestamp(x)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def _num(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _flt(x) -> float:
    return math.nan if x is None else float(x)


def _grid_bars(store, symbol: str, grid: pd.DatetimeIndex) -> pd.DataFrame:
    """Stored bars on ``grid``; a bar missing from the store is stale with the close
    forward-filled (open, high and low equal to that close, no volume)."""
    df = store.bars(symbol)
    df = df[~df.index.duplicated(keep="last")].reindex(grid)
    missing = df["stale"].isna().to_numpy()
    close = df["close"].ffill()
    for c in ("open", "high", "low", "close"):
        df.loc[missing, c] = close[missing]
    df.loc[missing, "volume"] = 0.0
    df["stale"] = df["stale"].where(~missing, True).astype(bool)
    return df[BAR_COLS].astype({c: "float64" for c in BAR_COLS[:-1]})


def _funding(state: dict, symbols: list[str]) -> dict[str, pd.Series]:
    """The funding the paper bot was charged, bar start -> rate, per symbol."""
    rows = state.get("funding_rates") or {}
    out = {}
    for s in symbols:
        pts = {_ts(t): float(r[s]) for t, r in rows.items() if _num(r.get(s)) is not None}
        idx = pd.DatetimeIndex(sorted(pts), tz="UTC") if pts else pd.DatetimeIndex([], tz="UTC")
        out[s] = pd.Series([pts[t] for t in idx], index=idx, dtype="float64")
    return out


def _returns(daily: pd.Series, capital: float) -> pd.Series:
    prev = daily.shift(1)
    if len(prev):
        prev.iloc[0] = capital
    return daily / prev - 1.0


def compare_paper(store, state: dict, strategy, capital: float) -> dict | None:
    """Compare the paper record in ``state`` (the runner state, with the loop's state under
    ``loop``) with a replay of the stored bars. None before any bar has closed.

    Returns ``paper_equity`` and ``replay_equity`` (lists of {"date", "equity"}), ``gap_usd``
    (paper minus replay on the latest common day), ``gap_pct`` (of ``capital``), ``corr`` (of
    daily returns over the common days, None when undefined), ``days`` (common days),
    ``drift_usd`` (today's gap minus the gap at the latest explained day, or minus 0),
    ``days_with_downtime_or_manual`` (explained days in the compared range), ``alert`` and
    ``alert_since`` (the first day of the current unexplained breach, else None).
    """
    if state.get("last_closed") is None:
        return None
    start, last = _ts(state["paper_start"]), _ts(state["last_closed"])
    symbols = list(state["symbols"])
    grid = pd.date_range(start, last, freq=BAR)
    bars15 = {s: _grid_bars(store, s, grid) for s in symbols}
    targets = {_ts(d): {s: _flt(w) for s, w in ws.items()}
               for d, ws in (state.get("loop") or {}).get("recorded_targets", {}).items()}
    res = replay(strategy, bars15, _funding(state, symbols), capital, start, last + BAR,
                 targets=targets)

    eq = res.equity
    rep = eq.groupby(eq.index.normalize()).last()
    pap = pd.Series({_ts(d): float(v) for d, v in state.get("equity_series", {}).items()
                     if _num(v) is not None}, dtype="float64").sort_index()
    common = rep.index.intersection(pap.index).sort_values()
    diff = pap[common] - rep[common]
    gap = diff / capital
    # correlation of daily returns over the common days only
    corr = tracking(_returns(rep[common], capital), _returns(pap[common], capital)).corr

    explained = {_ts(d) for d in state.get("explained_days") or []}
    in_range = {d for d in explained if len(common) and common[0] <= d <= common[-1]}
    # positions only resync at the next rebalance: an explained day also explains the next
    covered = explained | {d + DAY for d in explained}
    latest = common[-1] if len(common) else None
    base_day = max((d for d in common if d in covered), default=None)
    base = float(diff[base_day]) if base_day is not None else 0.0
    limit = REPLAY_GAP_ALERT * capital
    drift = None if latest is None else float(diff[latest]) - base
    alert = latest is not None and latest not in covered and abs(drift) > limit
    since = None
    if alert:  # the run of breaching, unexplained days after base's day, ending today
        for d in reversed(common):
            if (base_day is not None and d <= base_day) or d in covered \
                    or abs(float(diff[d]) - base) <= limit:
                break
            since = d

    def series(s: pd.Series) -> list[dict]:
        return [{"date": d.strftime("%Y-%m-%d"), "equity": _num(v)} for d, v in s.items()]

    return {
        "paper_equity": series(pap),
        "replay_equity": series(rep),
        "as_of": None if latest is None else latest.strftime("%Y-%m-%d"),
        "gap_usd": None if latest is None else _num(diff[latest]),
        "gap_pct": None if latest is None else _num(gap[latest]),
        "corr": _num(corr),
        "days": int(len(common)),
        "drift_usd": _num(drift),
        "days_with_downtime_or_manual": len(in_range),
        "alert": bool(alert),
        "alert_since": None if since is None else since.strftime("%Y-%m-%d"),
    }
