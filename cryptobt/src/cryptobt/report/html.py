"""Branded, self-contained HTML results report (inline SVG charts, embedded fonts)."""
from __future__ import annotations

import base64
import html as _html
import math
from dataclasses import dataclass
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Literal

import pandas as pd

DASH = "—"

VERDICT_WORDS = {
    "pass": "Pass",
    "fail": "Fail",
    "fragile": "Fragile (fails at 2x costs)",
    "killed_at_validation": "Killed at validation",
}
STAGE_TITLES = {
    "development": "Development stage",
    "validation": "Validation stage",
    "holdout": "Holdout stage",
    "rehearsal": "Holdout rehearsal",
}
# Strategies drawn as muted dashed baselines rather than coloured series.
BASELINE_NAMES = {"buyhold_btc", "ma_btc"}
BASELINE_COLOR = "#8F99A3"  # navy tint on paper (about 50% navy)

# Series palette derived from the brand tokens: teal, navy, then tints/shades of each.
SERIES_COLORS = ["#14B8A6", "#0B1F33", "#0B7A6E", "#5B6B7A", "#7FD8CE", "#A3ACB5"]
SERIES_DASHES = ["", "", "", "", "", ""]

REGIME_ORDER = (("bull", "Bull"), ("bear", "Bear"), ("chop", "Chop"))

FONTS = (
    ("Inter", 400, "Inter-Regular.ttf"),
    ("Inter", 600, "Inter-SemiBold.ttf"),
    ("JetBrains Mono", 400, "JetBrainsMono-Regular.ttf"),
)


@dataclass
class StrategyRow:
    name: str
    total_return: float | None
    sharpe: float | None
    max_drawdown: float | None
    ex_best_month: float | None
    regimes: dict
    sharpe_2x: float | None
    n_variants: int | None
    deflated_sharpe: float | None
    verdict_label: str
    history_start: str | None


@dataclass
class ReportData:
    stage: Literal["development", "validation", "holdout", "rehearsal"]
    rows: list[StrategyRow]
    equity: dict[str, pd.Series]
    drawdown: dict[str, pd.Series]
    notes: list[str]
    rerun_label: str | None = None
    banner: str | None = None  # neutral information banner (e.g. a rehearsal), never amber


# ---------- formatting ----------

def _esc(x: object) -> str:
    return _html.escape(str(x), quote=True)


def _missing(v: object) -> bool:
    if v is None:
        return True
    try:
        return bool(pd.isna(v))
    except (TypeError, ValueError):
        return False


def _pct(v: object) -> str:
    return DASH if _missing(v) else f"{float(v) * 100:.1f}%"  # type: ignore[arg-type]


def _num(v: object, nd: int = 2) -> str:
    return DASH if _missing(v) else f"{float(v):.{nd}f}"  # type: ignore[arg-type]


def _regime_pct(v: object) -> str:
    """A regime with no data in the slice shows "n/a"; a real 0.0 shows 0.0%."""
    return "n/a" if _missing(v) else _pct(v)


def _int(v: object) -> str:
    return DASH if _missing(v) else str(int(v))  # type: ignore[arg-type]


def _text(v: object) -> str:
    return DASH if _missing(v) or str(v) == "" else _esc(v)


def _verdict_word(label: str) -> str:
    return VERDICT_WORDS.get(label, label)


def _verdict_kind(label: str) -> str:
    return {"pass": "pass", "fail": "fail", "fragile": "fragile", "killed_at_validation": "fail"}.get(label, "other")


def _regime_values(regimes: dict) -> list[object]:
    """Bull / Bear / Chop in that order; match keys by name, else fall back to dict order."""
    lowered = {str(k).lower(): v for k, v in (regimes or {}).items()}
    out: list[object] = []
    for key, _ in REGIME_ORDER:
        hit = next((v for k, v in lowered.items() if key in k), None)
        out.append(hit)
    if all(v is None for v in out) and regimes:
        vals = list(regimes.values())[:3]
        out = vals + [None] * (3 - len(vals))
    return out


# ---------- fonts / css ----------

def _font_css() -> str:
    base = resources.files("cryptobt.report") / "assets"
    parts = []
    for family, weight, fname in FONTS:
        b64 = base64.b64encode((base / fname).read_bytes()).decode("ascii")
        parts.append(
            f'@font-face{{font-family:"{family}";font-weight:{weight};font-style:normal;'
            f'font-display:swap;src:url(data:font/ttf;base64,{b64}) format("truetype");}}'
        )
    return "\n".join(parts)


CSS = """
:root{--navy:#0B1F33;--teal:#14B8A6;--paper:#F8FAFC;--surface:#FFFFFF;
--border:rgba(11,31,51,.12);--text:var(--navy);--text-2:rgba(11,31,51,.70);--text-3:rgba(11,31,51,.50);
--teal-soft:rgba(20,184,166,.12);
--font-sans:"Inter",system-ui,sans-serif;--font-mono:"JetBrains Mono",ui-monospace,monospace;
--radius:12px;--space:8px}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--paper);color:var(--text);font-family:var(--font-sans);font-size:15px;line-height:1.5;
border-top:8px solid var(--navy);overflow-x:hidden}
.topline{height:2px;background:var(--teal);width:100%}
main{max-width:1200px;margin:0 auto;padding:calc(var(--space)*4) calc(var(--space)*2) calc(var(--space)*6)}
h1{font-size:28px;font-weight:600;margin:0 0 var(--space);line-height:1.2}
h2{font-size:18px;font-weight:600;margin:0 0 var(--space)}
.meta{font-family:var(--font-mono);font-size:13px;color:var(--text-3);margin:0 0 var(--space)}
.summary{font-size:18px;margin:0 0 calc(var(--space)*3);color:var(--text)}
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:calc(var(--space)*3);margin-bottom:calc(var(--space)*3)}
.card>p.sub{margin:0 0 calc(var(--space)*2);color:var(--text-2);font-size:14px}
.scroll{overflow-x:auto;-webkit-overflow-scrolling:touch}
table{border-collapse:collapse;width:100%;min-width:1040px;font-size:14px}
th,td{padding:var(--space) calc(var(--space)*1.5);border-bottom:1px solid var(--border);text-align:left;vertical-align:middle}
th{font-weight:600;font-size:13px;color:var(--text-2);white-space:normal;vertical-align:bottom}
th.n,td.n{text-align:right}
td.n,td.reg{font-family:var(--font-mono);font-variant-numeric:tabular-nums;white-space:nowrap}
td.name{font-family:var(--font-mono);font-weight:400;white-space:nowrap}
tr:last-child td{border-bottom:0}
tr.base td{color:var(--text-2)}
.reg span{display:inline-block;min-width:48px;text-align:right}
.chip{display:inline-block;padding:2px var(--space);border-radius:999px;font-size:13px;font-weight:600;border:1px solid var(--border);white-space:nowrap}
.chip.pass{background:var(--teal-soft);border-color:var(--teal)}
.chip.fail,.chip.fragile,.chip.other{background:rgba(11,31,51,.06)}
.chip.fragile{border-style:dashed;border-color:var(--text-3)}
svg.chart{width:100%;max-width:880px;height:auto;display:block}
svg text{font-family:var(--font-mono);font-size:12px;fill:var(--text-3)}
@media(max-width:600px){svg.chart text{font-size:22px}}
.legend{list-style:none;padding:0;margin:var(--space) 0 0;display:flex;flex-wrap:wrap;gap:var(--space) calc(var(--space)*2);font-size:13px}
.legend li{display:flex;align-items:center;gap:var(--space)}
.legend svg{width:24px;height:8px;flex:none}
.legend .nm{font-family:var(--font-mono)}
.legend .tag{color:var(--text-3)}
.empty{color:var(--text-3);font-size:14px}
ul.notes{margin:0;padding-left:calc(var(--space)*2.5)}
ul.notes li{margin-bottom:var(--space)}
footer{color:var(--text-3);font-size:13px;margin-top:calc(var(--space)*2)}
@media(max-width:640px){main{padding:calc(var(--space)*2) calc(var(--space)*2) calc(var(--space)*4)}
h1{font-size:22px}.summary{font-size:16px}.card{padding:calc(var(--space)*2)}}
"""


# Amber is reserved for "a person needs to look at this"; its tokens and styles are
# only emitted when the re-run banner is shown.
BANNER_CSS = """
:root{--amber:#F59E0B;--amber-soft:rgba(245,158,11,.14)}
.banner{background:var(--amber-soft);border:1px solid var(--amber);border-left-width:8px;border-radius:var(--radius);
padding:calc(var(--space)*2) calc(var(--space)*3);margin-bottom:calc(var(--space)*3);font-weight:600}
"""


# A neutral banner for information that needs no action (navy text on a teal tint).
INFO_CSS = """
.info{background:var(--teal-soft);border:1px solid var(--border);border-left:8px solid var(--teal);
border-radius:var(--radius);padding:calc(var(--space)*2) calc(var(--space)*3);margin-bottom:calc(var(--space)*3);
font-weight:600;color:var(--text)}
"""


# ---------- charts ----------

W, H = 640, 320
ML, MR, MT, MB = 84, 12, 12, 36


def _clean(s: pd.Series, positive: bool) -> pd.Series:
    s = pd.Series(s).astype(float).replace([math.inf, -math.inf], math.nan).dropna()
    if positive:
        s = s[s > 0]
    if len(s) > 400:  # keep the file small; the shape survives
        step = math.ceil(len(s) / 400)
        s = pd.concat([s.iloc[::step], s.iloc[[-1]]]).loc[lambda x: ~x.index.duplicated()]
    return s


def _style_for(names: list[str], baselines: frozenset[str] | set[str] = frozenset()) -> dict[str, tuple[str, str, str]]:
    """name -> (colour, dasharray, width). Baselines muted/dashed; others cycle the palette.
    ``baselines`` adds names to BASELINE_NAMES for this chart."""
    out: dict[str, tuple[str, str, str]] = {}
    i = 0
    for n in names:
        if n in BASELINE_NAMES or n in baselines:
            out[n] = (BASELINE_COLOR, "6 4", "1.5")
        else:
            out[n] = (SERIES_COLORS[i % len(SERIES_COLORS)], "" if i < len(SERIES_COLORS) else "2 3", "2")
            i += 1
    return out


def _ticks_linear(lo: float, hi: float, n: int = 4) -> list[float]:
    if hi == lo:
        return [lo]
    return [lo + (hi - lo) * k / (n - 1) for k in range(n)]


def _legend(styles: dict[str, tuple[str, str, str]]) -> str:
    items = []
    for n, (c, d, w) in styles.items():
        dash = f' stroke-dasharray="{d}"' if d else ""
        tag = ' <span class="tag">baseline</span>' if n in BASELINE_NAMES else ""
        items.append(
            f'<li><svg viewBox="0 0 24 8" aria-hidden="true"><line x1="0" y1="4" x2="24" y2="4" stroke="{c}" '
            f'stroke-width="{w}"{dash}/></svg><span class="nm">{_esc(n)}</span>{tag}</li>'
        )
    return f'<ul class="legend">{"".join(items)}</ul>'


def _rebase(s: pd.Series) -> pd.Series:
    """Divide by the first value so the line starts at exactly 1.0 (needs positive values)."""
    return s / s.iloc[0] if len(s) else s


def _line_chart(series: dict[str, pd.Series], *, log: bool, fmt_y, label: str, rebase: bool = False,
                baselines: frozenset[str] | set[str] = frozenset()) -> str:
    assert log or not rebase, "rebase needs positive values: use log=True (positive cleaning)"
    cleaned = {k: _clean(v, positive=log) for k, v in series.items()}
    if rebase:  # every line starts at 1.00x at its first valid value
        cleaned = {k: _rebase(v) for k, v in cleaned.items()}
    cleaned = {k: v for k, v in cleaned.items() if len(v) >= 2}
    if not cleaned:
        return '<p class="empty">No data to chart.</p>'
    styles = _style_for(list(cleaned), baselines)
    tx = lambda s: s.map(math.log) if log else s  # noqa: E731
    t0 = min(s.index.min() for s in cleaned.values())
    t1 = max(s.index.max() for s in cleaned.values())
    span = max((t1 - t0).total_seconds(), 1.0)
    ys = [tx(s) for s in cleaned.values()]
    lo = min(y.min() for y in ys)
    hi = max(y.max() for y in ys)
    if not log:
        hi = 0.0  # drawdown chart is anchored at the zero line
    if hi == lo:
        hi, lo = hi + 1, lo - 1
    pad = (hi - lo) * 0.05
    lo = lo - pad
    hi = hi if not log else hi + pad
    px = lambda t: ML + (t - t0).total_seconds() / span * (W - ML - MR)  # noqa: E731
    py = lambda v: MT + (hi - v) / (hi - lo) * (H - MT - MB)  # noqa: E731
    out = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="{_esc(label)}">']
    for v in _ticks_linear(lo, hi):
        y = py(v)
        shown = math.exp(v) if log else v
        out.append(f'<line x1="{ML}" y1="{y:.1f}" x2="{W - MR}" y2="{y:.1f}" stroke="rgba(11,31,51,.12)" stroke-width="1"/>')
        out.append(f'<text x="{ML - 8}" y="{y + 4:.1f}" text-anchor="end">{_esc(fmt_y(shown))}</text>')
    for k in range(3):
        t = t0 + (t1 - t0) * k / 2
        x = px(t)
        anchor = "start" if k == 0 else "end" if k == 2 else "middle"
        out.append(f'<text x="{x:.1f}" y="{H - 10}" text-anchor="{anchor}">{t.strftime("%Y-%m")}</text>')
    for n, s in cleaned.items():
        c, d, w = styles[n]
        y = tx(s)
        pts = " ".join(f"{px(t):.1f},{py(v):.1f}" for t, v in zip(s.index, y))
        dash = f' stroke-dasharray="{d}"' if d else ""
        out.append(
            f'<polyline points="{pts}" fill="none" stroke="{c}" stroke-width="{w}"{dash} '
            f'stroke-linejoin="round" stroke-linecap="round"><title>{_esc(n)}</title></polyline>'
        )
    out.append("</svg>")
    return "".join(out) + _legend(styles)


# ---------- sections ----------

def _table(rows: list[StrategyRow]) -> str:
    heads = [
        ("Strategy", ""), ("Verdict", ""), ("Total return", "n"), ("Sharpe", "n"), ("Worst drawdown", "n"),
        ("Without best month", "n"), ("Regimes (Bull / Bear / Chop)", "n"), ("Sharpe at 2x costs", "n"),
        ("Variants tried", "n"), ("Deflated Sharpe", "n"), ("History from", ""),
    ]
    th = "".join(f'<th scope="col"{" class=n" if c else ""}>{_esc(h)}</th>' for h, c in heads)
    body = []
    for r in rows:
        reg = "".join(f"<span>{_regime_pct(v)}</span>" for v in _regime_values(r.regimes))
        cls = ' class="base"' if r.name in BASELINE_NAMES else ""
        body.append(
            f"<tr{cls}><td class=\"name\">{_esc(r.name)}</td>"
            f'<td><span class="chip {_verdict_kind(r.verdict_label)}">{_esc(_verdict_word(r.verdict_label))}</span></td>'
            f'<td class="n">{_pct(r.total_return)}</td><td class="n">{_num(r.sharpe)}</td>'
            f'<td class="n">{_pct(r.max_drawdown)}</td><td class="n">{_pct(r.ex_best_month)}</td>'
            f'<td class="n reg">{reg}</td><td class="n">{_num(r.sharpe_2x)}</td>'
            f'<td class="n">{_int(r.n_variants)}</td><td class="n">{_num(r.deflated_sharpe)}</td>'
            f"<td class=\"name\">{_text(r.history_start)}</td></tr>"
        )
    return (f'<div class="scroll"><table><thead><tr>{th}</tr></thead><tbody>{"".join(body)}</tbody></table></div>')


def _summary(rows: list[StrategyRow]) -> str:
    rows = [r for r in rows if r.name not in BASELINE_NAMES]
    n = len(rows)
    passed = sum(1 for r in rows if r.verdict_label == "pass")
    return f"{passed} of {n} strateg{'y' if n == 1 else 'ies'} passed"


def build_html(data: ReportData, generated: date | None = None) -> str:
    generated = generated or date.today()
    stage = STAGE_TITLES.get(data.stage, _esc(data.stage))
    banner = ""
    if data.rerun_label:
        banner = (f'<div class="banner" role="status">{_esc(data.rerun_label)}</div>')
    if data.banner:
        banner += f'<div class="info" role="note">{_esc(data.banner)}</div>'
    notes = "".join(f"<li>{_esc(n)}</li>" for n in data.notes) or '<li class="empty">No notes.</li>'
    eq = _line_chart(data.equity, log=True, fmt_y=lambda v: f"{v:.2f}x", label="Growth of 1 unit, log scale", rebase=True)
    dd = _line_chart(data.drawdown, log=False, fmt_y=lambda v: f"{v * 100:.0f}%", label="Drawdown from peak")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>cryptobt report: {stage}</title>
<style>{_font_css()}
{CSS}{BANNER_CSS if data.rerun_label else ''}{INFO_CSS if data.banner else ''}</style></head>
<body><div class="topline"></div>
<main>
<h1>{stage}</h1>
<p class="meta">Generated {generated.isoformat()}</p>
<p class="summary">{_esc(_summary(data.rows))}</p>
{banner}
<section class="card"><h2>Strategy comparison</h2>
<p class="sub">Each row is one strategy. Percentages are shown to one decimal place; dashes mean no value was available, and n/a in a regime column means the period has no data in that regime.</p>
{_table(data.rows)}</section>
<section class="card"><h2>How the money would have grown</h2>
<p class="sub">Growth of 1, each line starting from its first day of data. Log scale, so equal percentage moves look equal.</p>
{eq}</section>
<section class="card"><h2>How far each strategy fell from its peak</h2>
<p class="sub">Drawdown over time. Deeper dips mean larger losses before recovery.</p>
{dd}</section>
<section class="card"><h2>Notes</h2><ul class="notes">{notes}</ul></section>
<footer>Backtest results are historical and do not predict future returns.</footer>
</main></body></html>
"""


def write_report(data: ReportData, out_dir: Path) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "report.html"
    path.write_text(build_html(data), encoding="utf-8")
    return path
