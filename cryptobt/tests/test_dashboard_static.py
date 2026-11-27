"""Static checks on the Strategy Lab page (index.html, app.css, app.js).

There is no browser in the test run, so these read the files: brand rules, the CSP-safe
structure, the typed confirmations, and that the page never carries made-up numbers.
"""
import hashlib
import hmac
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from cryptobt.dashboard import app, server
from cryptobt.paper.store import PaperStore

STATIC = Path(app.__file__).resolve().parent / "static"
PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"
PORT = 8765
HOST = f"127.0.0.1:{PORT}"


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def all_text() -> dict[str, str]:
    return {n: read(n) for n in ("index.html", "app.css", "app.js")}


def css_rules(css: str) -> list[tuple[str, str]]:
    """(selector, body) for every innermost rule; @media wrappers are looked through."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [(m.group(1).strip(), m.group(2))
            for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css)]


def test_static_files_exist():
    for n in ("index.html", "app.css", "app.js"):
        assert (STATIC / n).is_file(), n
        assert STATIC.joinpath(n).name == n and app.STATIC_NAME.fullmatch(n)


def test_no_external_fonts_or_claude_paths():
    for name, text in all_text().items():
        for bad in ("fonts.googleapis.com", "fonts.gstatic.com", "~/.claude", ".claude/brand",
                    "/Users/"):
            assert bad not in text, f"{bad!r} in {name}"
        # nothing loads from another origin (CSP would block it anyway)
        assert not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", text), name
        assert not re.search(r"url\(\s*['\"]?(https?:)?//", text), name
    css = read("app.css")
    for font in sorted(app.FONTS):
        assert f"url(/static/fonts/{font})" in css or f'url("/static/fonts/{font}")' in css
    assert css.count("@font-face") == len(app.FONTS)


def test_no_mock_flag_or_synthetic_generator():
    for name, text in all_text().items():
        assert "MOCK" not in text, name
        assert "mock" not in text.lower(), name
        for bad in ("rng(", "gen(", "Math.random", "synthetic"):
            assert bad not in text, f"{bad!r} in {name}"


def test_rail_has_expected_views():
    html = read("index.html")
    nav = re.search(r'<nav[^>]*id="nav"[^>]*>(.*?)</nav>', html, flags=re.S)
    assert nav, "rail <nav id=nav> missing"
    links = re.findall(r'<a href="#([a-z]+)"[^>]*>.*?<span class="lbl-t">(.*?)</span>',
                       nav.group(1), flags=re.S)
    assert links == [
        ("paper", "Paper trading"), ("overview", "Overview"), ("strategies", "Strategies"),
        ("verdict", "Verdict"), ("data", "Data"), ("risk", "Costs &amp; risk"),
        ("readiness", "Go-live readiness"),
    ]
    assert "Runs" not in html and "agents" not in html
    for view, _ in links:
        assert f'data-view="{view}"' in html, view  # a section for every rail entry
    js = read("app.js")
    assert '"paper"' in js  # the default view
    assert "localStorage" in js and "try" in js


def test_controls_require_typed_confirm():
    js, html = read("app.js"), read("index.html")
    assert '"FLATTEN"' in js and '"STOP"' in js
    # the button enables only on an exact match, no trimming or case folding
    assert re.search(r'\.value\s*===\s*"FLATTEN"|===\s*CONFIRM\.flatten', js) or \
        'value === want' in js
    assert ".trim()" not in js and "toUpperCase" not in js
    for bid in ("btn-flatten", "btn-stop"):
        tag = re.search(rf'<button[^>]*id="{bid}"[^>]*>', html)
        assert tag, bid
        assert "disabled" in tag.group(0), f"{bid} must start disabled"
        assert "confirm" in tag.group(0), f"{bid} must be an amber confirm button"
    for iid in ("in-flatten", "in-stop"):
        assert re.search(rf'<input[^>]*id="{iid}"', html), iid
    for bid in ("btn-pause", "btn-resume"):
        tag = re.search(rf'<button[^>]*id="{bid}"[^>]*>', html)
        assert tag and "confirm" not in tag.group(0), bid
    assert "X-Dashboard-Key" in js and 'credentials: "same-origin"' in js
    assert 'name="dashboard-key"' in js or "dashboard-key" in js
    assert "Sent. The bot will act within a few seconds" in js
    assert ("Paper mode. No real orders are ever placed. Switching to live trading isn't "
            "possible from this page.") in html
    assert "alert(" not in js


def test_amber_only_in_needs_you_and_confirm():
    allowed = re.compile(r"^(\.needs\b.*|\.btn\.confirm\b.*|\.accent::after)$")
    seen = set()
    for sel, body in css_rules(read("app.css")):
        if "var(--amber" not in body:
            continue
        for s in sel.split(","):
            s = s.strip()
            assert allowed.match(s), f"amber used by {s!r}"
            seen.add(s.split()[0].split(":")[0])
    assert ".needs" in seen and ".btn.confirm" in seen
    # the raw hex appears only where the tokens are defined
    for sel, body in css_rules(read("app.css")):
        if "#F59E0B" in body.upper():
            assert sel.startswith(":root"), sel
    for name in ("index.html", "app.js"):
        text = read(name)
        assert "amber" not in text.lower(), name
        assert "F59E0B" not in text.upper(), name


def test_no_teal_text_rule():
    teal_text = re.compile(r"(?<![-\w])(color|fill)\s*:\s*var\(--teal\)")
    for sel, body in css_rules(read("app.css")):
        if teal_text.search(body):
            # fill on an SVG shape is a chart mark, not text; text classes may never be teal
            assert "color" not in teal_text.search(body).group(1), f"teal text in {sel!r}"
            assert not re.search(r"\b(ax|lbl|text|label|note)\b", sel), sel
    for name in ("index.html", "app.js"):
        assert not re.search(r"(?<![-\w])color\s*:\s*var\(--teal\)", read(name)), name
        assert "#14B8A6" not in read(name).upper(), name


def test_no_inline_script_or_handlers():
    html = read("index.html")
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", html, flags=re.I | re.S)
    assert scripts and len(scripts) == len(re.findall(r"<script\b", html, flags=re.I))
    for attrs, content in scripts:
        assert re.search(r'\ssrc="/static/[A-Za-z0-9._-]+"', attrs), attrs
        assert content.strip() == "", "inline script body"
    assert "<style" not in html.lower()  # styles live in app.css too
    assert not re.search(r"\son[a-z]+\s*=", html, flags=re.I)
    assert "javascript:" not in html.lower()
    assert "<head>" in html.lower()
    js = read("app.js")
    assert "eval(" not in js and "new Function" not in js
    assert not re.search(r"setTimeout\(\s*[\"'`]", js)


def test_page_handles_empty_snapshot():
    """With no snapshot the API returns only status, bot_alive and needs_you, so every other
    field can be missing. app.js keeps the payloads in ``snap`` (paper) and ``research``;
    every property read through them must use optional chaining, so ``snap?.stats?.return``
    is fine and ``snap.stats.return`` or ``snap?.stats.return`` is not. Values then go
    through num()/text helpers that turn missing or non-finite values into a dash."""
    js = read("app.js")
    js_nocomment = re.sub(r"//[^\n]*|/\*.*?\*/", "", js, flags=re.S)
    chains = list(re.finditer(r"\b(snap|research|cmp|stats)((?:\??\.[A-Za-z_$][\w$]*)+)",
                              js_nocomment))
    assert len(chains) > 20  # the check is actually looking at something
    for m in chains:
        chain = m.group(2)
        bare = re.findall(r"(?<!\?)\.", chain)
        assert not bare, f"unguarded access {m.group(0)!r}"
    assert "function num(" in js
    assert "Not available yet" in js
    assert "Not responding" in js and "Stopped" in js
    # no dashes rendered as zeros: missing figures are never filled with 0 for display
    assert "|| 0)" not in js and "?? 0)" not in js


def test_status_keyed_off_status_and_bot_alive():
    js = read("app.js")
    i_stop = js.index('"stopped"')
    i_alive = js.index("bot_alive === false")
    assert i_stop < i_alive  # stopped wins over not responding
    assert '"Running"' in js and '"Paused"' in js


def test_needs_you_hidden_when_empty():
    html, js = read("index.html"), read("app.js")
    tag = re.search(r'<section[^>]*id="needs"[^>]*>', html)
    assert tag and "needs" in tag.group(0) and "hidden" in tag.group(0)
    assert "needs_you" in js


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_app_js_parses():
    r = subprocess.run(["node", "--check", str(STATIC / "app.js")], capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 0, r.stderr


def test_package_data_ships_static():
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    pd = data["tool"]["setuptools"]["package-data"]
    assert pd["cryptobt.dashboard"] == ["static/*"]


def test_index_served_with_injected_key_meta(tmp_path):
    store = PaperStore(tmp_path / "paper")
    key = store.key()
    cookie = {"Cookie": f"sl_key={hmac.new(key.encode(), b'cookie', hashlib.sha256).hexdigest()}"}
    kw = dict(store=store, state_dir=tmp_path / "state", static_dir=server.DEFAULT_STATIC_DIR,
              port=PORT)
    assert server.DEFAULT_STATIC_DIR.resolve() == STATIC
    status, headers, body = app.handle("GET", "/", {}, {"Host": HOST, **cookie}, b"", **kw)
    assert status == 200
    page = body.decode()
    assert f'<meta name="dashboard-key" content="{key}">' in page
    assert re.search(r"<head[^>]*><meta name=\"dashboard-key\"", page)
    assert '<script src="/static/app.js" defer></script>' in page
    assert '<link rel="stylesheet" href="/static/app.css">' in page
    for path in ("/static/app.js", "/static/app.css", "/static/fonts/Inter-Regular.ttf",
                 "/static/fonts/Inter-SemiBold.ttf", "/static/fonts/JetBrainsMono-Regular.ttf"):
        st, _, data = app.handle("GET", path, {}, {"Host": HOST, **cookie}, b"", **kw)
        assert st == 200 and data, path


def test_chart_bands_read_downtime_periods():
    js = read("app.js")
    assert "s?.downtime_periods" in js
    # falls back to the downtime events when an older snapshot lacks the field
    assert re.search(r"Array\.isArray\(periods\)\s*\?\s*periods\s*:", js)


def test_confirm_class_only_means_the_amber_button():
    html = read("index.html")
    for tag in re.findall(r"<[a-z]+\b[^>]*\bclass=\"[^\"]*\bconfirm\b[^\"]*\"[^>]*>", html):
        assert tag.startswith("<button") and "btn confirm" in tag, tag
    for sel, _ in css_rules(read("app.css")):
        for s in sel.split(","):
            if re.search(r"\.confirm\b", s):
                assert re.search(r"\.btn\.confirm\b", s), s
    assert html.count('class="ctl-row"') == 3


def test_controls_follow_up_details():
    js, html = read("app.js"), read("index.html")
    assert "PENDING_MS = 15000" in js  # pause/resume held until the state changes or 15 s
    assert 'toISOString().slice(11, 19) + " UTC"' in js  # "updated" time in UTC
    assert '<span id="ll-pct">3%</span>' in html and 's?.loss_limit' in js
    assert '["Replay comparison", NA]' in js


# Every research key app.js reads, by section. Each must exist in what research.payload
# returns for the fixtures, and app.js must actually read it.
RESEARCH_READS = {
    "overview": {"": ["stages", "headline", "freeze"], "stages[]": ["label", "status"],
                 "headline.s1_hp_trend": ["label", "passed", "values"],
                 "headline.combination": ["label", "passed", "values"],
                 "freeze": ["frozen_at", "commit", "sha256"]},
    "strategies": {"": ["rows", "combination"],
                   "rows[]": ["name", "status", "params", "variant_id", "validation",
                              "n_variants"],
                   "rows[].validation": ["checks", "values"],
                   "combination": ["status", "weights", "fit_period"]},
    "verdict": {"": ["rows", "evidence"], "rows[]": ["name", "label", "passed", "checks", "values"],
                "evidence[]": ["strategy", "holdout_total_return", "holdout_sharpe",
                               "deflated_sharpe", "n_trials", "n_variants_total",
                               "combination_deflated_sharpe", "combination_n_trials",
                               "regimes", "validation"]},
    "data": {"": ["symbols", "basis"], "symbols.BTCUSDT": ["months", "first", "last"],
             "basis": ["since", "status", "symbols"],
             "basis.symbols.BTC": ["product_id", "mean_abs_bps", "p95_abs_bps", "n_days"]},
    "costs_risk": {"": ["taker_fee_bps", "slippage_bps", "commission_bps",
                        "commission_min_usd", "exchange_fee_usd", "cost_stress_multiplier",
                        "target_vol", "gross_cap", "daily_loss_limit", "max_drawdown_limit",
                        "paper_capital"]},
    "readiness": {"": ["strategy", "params", "min_capital", "drawdown_500_ok",
                       "reference_tracks", "capital_grid", "max_drawdown_limit",
                       "generated_at", "runs", "checklist"],
                  "runs[]": ["period", "capital", "reference", "total_return", "max_drawdown",
                             "daily_sharpe", "fees_paid", "funding_paid", "loss_limit_days",
                             "tracking"],
                  "runs[].tracking": ["corr", "tracks"], "checklist[]": ["text", "status"]},
}


def _walk(obj, path):
    for part in [p for p in path.split(".") if p]:
        many = part.endswith("[]")
        obj = obj[part[:-2]] if many else obj[part]
        if many:
            assert obj, f"{path}: empty list in the fixture payload"
            obj = obj[0]
    return obj


def test_research_keys_match_payload(tmp_path):
    from cryptobt.dashboard import research
    cache = tmp_path / "data_cache" / "klines"
    for sym in ("BTCUSDT", "ETHUSDT"):
        (cache / sym).mkdir(parents=True)
        (cache / sym / f"{sym}-15m-2024-01.zip").write_bytes(b"")
    fixtures = Path(__file__).parent / "fixtures" / "dashboard"
    payload = research.payload(fixtures, data_cache=tmp_path / "data_cache")
    js = read("app.js")
    for section, paths in RESEARCH_READS.items():
        assert f"research?.{section}" in js, section
        sec = payload[section]
        assert isinstance(sec, dict), f"{section} is None for the fixtures"
        for path, keys in paths.items():
            node = _walk(sec, path)
            assert isinstance(node, dict), (section, path)
            for k in keys:
                assert k in node, f"{section}.{path}.{k} not in research.payload"
                assert re.search(rf"[.?]\b{k}\b|\"{k}\"", js), f"app.js never reads {k}"
