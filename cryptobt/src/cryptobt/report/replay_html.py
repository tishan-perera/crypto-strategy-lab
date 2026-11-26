"""Branded, self-contained HTML report for the stage 3 bot replay (same family as html.py)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from cryptobt.report.html import BANNER_CSS, CSS, DASH, INFO_CSS, _esc, _font_css, _line_chart, _num, _pct

REFERENCE_GAP = "replay and harness disagree at large capital: explain before paper trading"


@dataclass
class ReplayRow:
    period: str
    capital: float
    reference: bool
    total_return: float | None
    daily_sharpe: float | None
    max_drawdown: float | None
    fees_paid: float | None
    funding_paid: float | None
    untradable_days: int
    mean_intended_gross: float | None
    mean_actual_gross: float | None
    loss_limit_days: int
    rejected_orders: int
    corr: float | None
    ann_diff: float | None
    tracks: bool


@dataclass
class ReplayReport:
    strategy: str
    params: dict
    commit: str
    periods: list[str]
    capitals: list[float]  # the grid searched for the minimum capital
    reference_capital: float
    rows: list[ReplayRow]
    equity: dict[str, dict[str, pd.Series]]  # period -> label -> equity curve
    min_capital: float | None
    reference_tracks: bool
    drawdown_500_ok: bool
    max_drawdown_limit: float
    notes: list[str]
    track_min_corr: float = 0.95
    track_max_ann_diff: float = 0.03
    replay_capital: float = 500.0
    failed_periods: list[str] = field(default_factory=list)  # periods where $500 broke the limit
    period_days: dict[str, int] = field(default_factory=dict)  # period -> number of days replayed


def tracking_definition(min_corr: float, max_ann_diff: float) -> str:
    return (f"daily-return correlation with the harness ≥ {min_corr:g}, and the absolute difference "
            f"in annualized return ≤ {max_ann_diff * 100:g} percentage points, in every replayed period")


# ---------- formatting ----------

def _usd(v: object) -> str:
    try:
        x = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DASH
    if x != x:
        return DASH
    return f"${x:,.0f}" if abs(x) >= 100 or x == int(x) else f"${x:,.2f}"


def _cap(v: float) -> str:
    return f"${float(v):,.0f}"


REPLAY_CSS = """
.headline{list-style:none;padding:0;margin:0 0 calc(var(--space)*3);display:grid;gap:calc(var(--space)*2);
grid-template-columns:repeat(auto-fit,minmax(240px,1fr))}
.headline li{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:calc(var(--space)*2) calc(var(--space)*3)}
.headline .k{display:block;font-size:13px;color:var(--text-2);margin-bottom:var(--space)}
.headline .v{display:block;font-size:20px;font-weight:600}
.headline .v.num{font-family:var(--font-mono);font-variant-numeric:tabular-nums;font-weight:400}
.headline .d{display:block;font-size:13px;color:var(--text-2);margin-top:var(--space)}
table.matrix{min-width:640px}
table.runs{min-width:1280px}
td.cell{font-family:var(--font-mono);font-variant-numeric:tabular-nums;white-space:nowrap}
td.cell .chip{margin-right:var(--space)}
td.cell .sm{color:var(--text-2);font-size:13px}
blockquote{margin:0;padding:var(--space) calc(var(--space)*2);border-left:2px solid var(--teal);color:var(--text)}
.period{margin-top:calc(var(--space)*3)}
.period:first-of-type{margin-top:0}
h3{font-size:15px;font-weight:600;margin:0 0 var(--space)}
"""


# ---------- sections ----------

def _chip(tracks: bool) -> str:
    return ('<span class="chip pass">Tracks</span>' if tracks
            else '<span class="chip other">Does not track</span>')


def _headline(d: ReplayReport) -> str:
    dd500 = [r.max_drawdown for r in d.rows if r.capital == d.replay_capital and not r.reference
             and r.max_drawdown is not None]
    worst = max(dd500) if dd500 else None
    dd_word = "Within limit" if d.drawdown_500_ok else "Over limit"
    dd_detail = (f"Worst drawdown {_pct(worst)} against the {_pct(d.max_drawdown_limit)} limit, "
                 "in every replayed period" if d.drawdown_500_ok else
                 f"Worst drawdown {_pct(worst)} against the {_pct(d.max_drawdown_limit)} limit")
    untr = [(p, r.untradable_days, d.period_days.get(p)) for p in d.periods for r in d.rows
            if r.period == p and r.capital == d.replay_capital and not r.reference]
    if any(u for _, u, _ in untr):
        share = "; ".join(f"{u:,} of {n:,} days in {p}" if n else f"{u:,} days in {p}" for p, u, n in untr)
        dd_detail += f". Target not tradable on {share}, so the bot barely traded"
    if d.min_capital is None:
        mc, mc_detail = "None on the grid", f"No capital up to {_cap(max(d.capitals))} tracks the harness in every period"
    else:
        mc, mc_detail = _cap(d.min_capital), "Smallest grid capital that tracks the harness in every period"
    ref_word = "Tracks" if d.reference_tracks else "Does not track"
    ref_detail = f"Reference run at {_cap(d.reference_capital)} against the harness"
    items = [
        (f"{_cap(d.replay_capital)} drawdown re-check", dd_word, dd_detail, False),
        ("Minimum capital", mc, mc_detail, d.min_capital is not None),
        ("Reference run", ref_word, ref_detail, False),
    ]
    lis = "".join(f'<li><span class="k">{_esc(k)}</span><span class="v{" num" if num else ""}">{_esc(v)}</span>'
                  f'<span class="d">{_esc(t)}</span></li>' for k, v, t, num in items)
    return f'<ul class="headline">{lis}</ul>'


def _matrix(d: ReplayReport) -> str:
    by = {(r.capital, r.period): r for r in d.rows if not r.reference}
    ref = {r.period: r for r in d.rows if r.reference}
    th = '<th scope="col">Capital</th>' + "".join(f'<th scope="col">{_esc(p)}</th>' for p in d.periods)
    body = []

    def cells(get) -> str:
        out = []
        for p in d.periods:
            r = get(p)
            if r is None:
                out.append(f'<td class="cell">{DASH}</td>')
                continue
            out.append(f'<td class="cell">{_chip(r.tracks)}{_pct(r.total_return)} '
                       f'<span class="sm">DD {_pct(r.max_drawdown)}</span></td>')
        return "".join(out)

    for c in d.capitals:
        body.append(f'<tr><td class="name">{_cap(c)}</td>{cells(lambda p, c=c: by.get((c, p)))}</tr>')
    body.append(f'<tr class="base"><td class="name">{_cap(d.reference_capital)} (reference)</td>'
                f'{cells(ref.get)}</tr>')
    return (f'<div class="scroll"><table class="matrix"><thead><tr>{th}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


def _runs_table(d: ReplayReport) -> str:
    heads = [("Period", ""), ("Capital", "n"), ("Total return", "n"), ("Daily Sharpe", "n"),
             ("Worst drawdown", "n"), ("Fees paid", "n"), ("Funding paid", "n"), ("Untradable days", "n"),
             ("Mean intended gross", "n"), ("Mean actual gross (bar-open prices)", "n"),
             ("Loss-limit days", "n"), ("Rejected orders", "n"), ("Correlation", "n"),
             ("Annual return gap", "n"), ("Tracks", "")]
    th = "".join(f'<th scope="col"{" class=n" if c else ""}>{_esc(h)}</th>' for h, c in heads)
    body = []
    for r in d.rows:
        cls = ' class="base"' if r.reference else ""
        body.append(
            f'<tr{cls}><td class="name">{_esc(r.period)}</td><td class="n">{_cap(r.capital)}</td>'
            f'<td class="n">{_pct(r.total_return)}</td><td class="n">{_num(r.daily_sharpe)}</td>'
            f'<td class="n">{_pct(r.max_drawdown)}</td><td class="n">{_usd(r.fees_paid)}</td>'
            f'<td class="n">{_usd(r.funding_paid)}</td><td class="n">{int(r.untradable_days)}</td>'
            f'<td class="n">{_num(r.mean_intended_gross)}x</td><td class="n">{_num(r.mean_actual_gross)}x</td>'
            f'<td class="n">{int(r.loss_limit_days)}</td><td class="n">{int(r.rejected_orders)}</td>'
            f'<td class="n">{_num(r.corr)}</td><td class="n">{_pct(r.ann_diff)}</td><td>{_chip(r.tracks)}</td></tr>'
        )
    return (f'<div class="scroll"><table class="runs"><thead><tr>{th}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


def _curves(d: ReplayReport) -> str:
    parts = []
    for p in d.periods:
        series = d.equity.get(p) or {}
        chart = _line_chart(series, log=True, fmt_y=lambda v: f"{v:.2f}x",
                            label=f"Growth of 1 unit in {p}, log scale", rebase=True,
                            baselines={k for k in series if k.startswith("harness")})
        parts.append(f'<div class="period"><h3>{_esc(p)}</h3>{chart}</div>')
    return "".join(parts)


def build_replay_html(d: ReplayReport, generated: date | None = None) -> str:
    generated = generated or date.today()
    definition = tracking_definition(d.track_min_corr, d.track_max_ann_diff)
    banner = ""
    if not d.drawdown_500_ok:
        where = f" ({', '.join(d.failed_periods)})" if d.failed_periods else ""
        banner += (f'<div class="banner" role="status">Needs a human: at {_cap(d.replay_capital)} the bot\'s '
                   f'worst drawdown is over the {_pct(d.max_drawdown_limit)} limit{_esc(where)}. '
                   "Review before paper trading.</div>")
    if not d.reference_tracks:
        banner += f'<div class="info" role="note">{_esc(REFERENCE_GAP)}</div>'
    params = ", ".join(f"{k}={v}" for k, v in sorted(d.params.items())) or DASH
    notes = "".join(f"<li>{_esc(n)}</li>" for n in d.notes) or '<li class="empty">No notes.</li>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>cryptobt report: Bot replay</title>
<style>{_font_css()}
{CSS}{REPLAY_CSS}{BANNER_CSS if not d.drawdown_500_ok else ''}{INFO_CSS if not d.reference_tracks else ''}</style></head>
<body><div class="topline"></div>
<main>
<h1>Bot replay on a simulated Coinbase exchange</h1>
<p class="meta">{_esc(d.strategy)} ({_esc(params)}) &middot; commit {_esc(d.commit)} &middot; generated {generated.isoformat()}</p>
{banner}
{_headline(d)}
<section class="card"><h2>What "tracks closely" means</h2>
<p class="sub">The builder's definition, applied to the replay against the research harness at 1x costs:</p>
<blockquote>&ldquo;{_esc(definition)}&rdquo;</blockquote></section>
<section class="card"><h2>Capital against period</h2>
<p class="sub">Each cell is one replay: whether it tracks the harness, its total return and its worst drawdown (DD). The last row is the large-capital reference run.</p>
{_matrix(d)}</section>
<section class="card"><h2>How the money would have grown</h2>
<p class="sub">Growth of 1 per period, log scale: the bot at {_cap(d.replay_capital)}, at the minimum capital when there is one, and the harness.</p>
{_curves(d)}</section>
<section class="card"><h2>Every run</h2>
<p class="sub">Fees and funding are in dollars. Actual gross is the dollar exposure after each day's rebalance divided by equity, valued at bar-open prices.</p>
{_runs_table(d)}</section>
<section class="card"><h2>Notes</h2><ul class="notes">{notes}</ul></section>
<footer>Replay results are simulated on historical data and do not predict future returns.</footer>
</main></body></html>
"""


def write_replay_report(data: ReplayReport, out_dir: Path) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "report.html"
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(build_replay_html(data), encoding="utf-8")
    os.replace(tmp, path)
    return path
