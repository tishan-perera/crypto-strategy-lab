import re

import numpy as np
import pandas as pd

from cryptobt.report.html import ReportData, StrategyRow, write_report


def _row(name="s1", verdict="pass", **kw):
    base = dict(
        name=name, total_return=0.234, sharpe=1.234, max_drawdown=-0.156,
        ex_best_month=0.101, regimes={"Bull": 0.2, "Bear": -0.05, "Recovery/chop": 0.03},
        sharpe_2x=0.91, n_variants=12, deflated_sharpe=0.97,
        verdict_label=verdict, history_start="2021-01-01",
    )
    base.update(kw)
    return StrategyRow(**base)


def _data(rows, **kw):
    idx = pd.date_range("2021-01-01", periods=60, freq="D", tz="UTC")
    rng = np.random.default_rng(0)
    eq = {r.name: pd.Series((1 + rng.normal(0.001, 0.01, 60)).cumprod(), index=idx) for r in rows}
    dd = {k: v / v.cummax() - 1 for k, v in eq.items()}
    return ReportData(stage=kw.pop("stage", "development"), rows=rows, equity=eq, drawdown=dd,
                      notes=kw.pop("notes", ["a note"]), **kw)


def test_report_writes_file_with_all_rows(tmp_path):
    rows = [_row("alpha"), _row("beta", "fail"), _row("gamma", "fragile"), _row("buyhold_btc", "killed_at_validation")]
    p = write_report(_data(rows), tmp_path)
    assert p == tmp_path / "report.html" and p.exists()
    html = p.read_text()
    for r in rows:
        assert r.name in html
    for w in ("Pass", "Fail", "Fragile (fails at 2x costs)", "Killed at validation"):
        assert w in html
    assert "1 of 3 strategies passed" in html
    assert "23.4%" in html and "1.23" in html and "<svg" in html


def test_report_has_no_external_urls(tmp_path):
    html = write_report(_data([_row()]), tmp_path).read_text()
    for m in re.findall(r'(?:src|href)\s*=\s*["\']([^"\']*)', html):
        assert not m.startswith(("http", "//")), m
    assert "http://" not in html.replace("http://www.w3.org/2000/svg", "")
    assert "https://" not in html
    assert "url(http" not in html


def test_rerun_banner_shown(tmp_path):
    html = write_report(_data([_row()], stage="holdout", rerun_label="holdout re-run after fix"), tmp_path).read_text()
    assert "holdout re-run after fix" in html and "banner" in html
    html2 = write_report(_data([_row()]), tmp_path / "x").read_text()
    assert 'class="banner' not in html2


def test_no_claude_paths_in_output(tmp_path):
    html = write_report(_data([_row()]), tmp_path).read_text()
    assert ".claude" not in html and "/Users/" not in html and "~/" not in html


def test_html_escapes_names(tmp_path):
    html = write_report(_data([_row("<script>alert(1)</script>")], notes=["<b>x</b>"]), tmp_path).read_text()
    assert "<script>alert" not in html and "&lt;script&gt;" in html
    assert "<b>x</b>" not in html and "&lt;b&gt;x&lt;/b&gt;" in html


def test_missing_values_render_as_dash(tmp_path):
    r = _row(sharpe=None, total_return=float("nan"), deflated_sharpe=None, history_start=None,
             regimes={"Bull": None, "Bear": float("nan"), "Recovery/chop": 0.03})
    html = write_report(_data([r]), tmp_path).read_text()
    body = re.sub(r"data:[^)]*", "", html)  # ignore embedded font bytes
    assert "None" not in body and "nan" not in body.lower()
    assert html.count("—") >= 4
    assert body.count("<span>n/a</span>") == 2  # regimes without data (M8)


def test_regime_without_data_is_na_but_real_zero_is_zero(tmp_path):
    r = _row(regimes={"Bull": None, "Bear": 0.0, "Recovery/chop": 0.03})
    body = _strip_fonts(write_report(_data([r]), tmp_path).read_text())
    assert "<span>n/a</span><span>0.0%</span><span>3.0%</span>" in body


def _strip_fonts(html):
    return re.sub(r"data:[^)]*", "", html)


def test_amber_absent_without_rerun_label(tmp_path):
    body = _strip_fonts(write_report(_data([_row(), _row("b", "fragile")]), tmp_path).read_text()).lower()
    assert "amber" not in body and "f59e0b" not in body and "245,158,11" not in body.replace(" ", "")
    shown = _strip_fonts(write_report(_data([_row()], rerun_label="holdout re-run after fix"), tmp_path / "y").read_text())
    assert "var(--amber" in shown and "needs to review" not in shown


def test_summary_excludes_baselines(tmp_path):
    rows = [_row("a"), _row("b", "fail"), _row("buyhold_btc", "pass"), _row("ma_btc", "fail")]
    html = write_report(_data(rows), tmp_path).read_text()
    assert "1 of 2 strategies passed" in html


def test_equity_series_rebased_to_one(tmp_path):
    from cryptobt.report.html import _rebase

    idx = pd.date_range("2021-01-01", periods=10, freq="D", tz="UTC")
    raw = pd.Series([100.0 + i for i in range(10)], index=idx)
    rb = _rebase(raw)
    assert rb.iloc[0] == 1.0 and rb.iloc[-1] == 1.09
    d = ReportData("development", [_row("a")], {"a": raw}, {"a": pd.Series([0.0] * 10, index=idx)}, [])
    html = write_report(d, tmp_path).read_text()
    assert "100.00x" not in html and "1.0" in html
