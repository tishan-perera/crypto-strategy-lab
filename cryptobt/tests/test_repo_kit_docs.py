"""Repo-kit docs and brand assets. Only the committed files are checked; nothing
is rendered or fetched here."""
import json
import re
import struct
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "docs" / "assets"

NAVY, TEAL, AMBER, PAPER, WHITE = "#0B1F33", "#14B8A6", "#F59E0B", "#F8FAFC", "#FFFFFF"
BRAND = {NAVY, TEAL, AMBER, PAPER, WHITE}

SVGS = {"repo-hero.svg": (1280, 400), "social-preview.svg": (1280, 640)}
PNGS = {"repo-hero.png": (1280, 400), "social-preview.png": (1280, 640)}

FLOW_LABELS = ["Live prices", "Strategy signal", "Paper fills", "You approve go-live"]
COPY = [
    "Crypto Strategy Lab",
    "Paper trading on live Coinbase prices. No real orders.",
    *FLOW_LABELS,
    "Python · pandas · Coinbase public data · launchd",
]


def _svg(name: str) -> str:
    return (ASSETS / name).read_text(encoding="utf-8")


def _png_size(path: Path) -> tuple[int, int]:
    head = path.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n", f"{path.name} is not a PNG"
    assert head[12:16] == b"IHDR"
    return struct.unpack(">II", head[16:24])


@pytest.mark.parametrize("name,size", sorted(SVGS.items()))
def test_hero_svg_viewbox_sizes(name, size):
    m = re.search(r'viewBox="0 0 (\d+) (\d+)"', _svg(name))
    assert m, f"{name} has no viewBox"
    assert (int(m.group(1)), int(m.group(2))) == size


@pytest.mark.parametrize("name,size", sorted(PNGS.items()))
def test_hero_assets_exist_with_sizes(name, size):
    assert _png_size(ASSETS / name) == size


@pytest.mark.parametrize("name", sorted(SVGS))
def test_hero_svgs_have_no_text_elements_or_external_refs(name):
    svg = _svg(name)
    assert "<text" not in svg
    assert "<style" not in svg
    assert "@font-face" not in svg
    assert "font-family" not in svg
    assert "~/.claude" not in svg and ".claude/" not in svg
    assert "url(" not in svg
    assert "<image" not in svg
    # Only the SVG namespace URI is allowed; no font or asset links.
    assert set(re.findall(r"https?://[^\s\"')]+", svg)) <= {"http://www.w3.org/2000/svg"}


@pytest.mark.parametrize("name", sorted(SVGS))
def test_hero_colors_are_brand_only(name):
    svg = _svg(name)
    hexes = {h.upper() for h in re.findall(r"#[0-9A-Fa-f]{3,8}\b", svg)}
    assert hexes, "expected brand colours"
    assert hexes <= BRAND, f"off-brand colours: {sorted(hexes - BRAND)}"
    assert not re.search(r"\b(rgb|rgba|hsl|hsla)\(", svg)
    assert {NAVY, TEAL, AMBER, PAPER} <= hexes


@pytest.mark.parametrize("name", sorted(SVGS))
def test_amber_only_on_approval_node(name):
    svg = _svg(name)
    amber_elements = [el for el in re.findall(r"<[^>]+>", svg) if AMBER.lower() in el.lower()]
    ids = sorted(re.search(r'id="([^"]+)"', el).group(1) for el in amber_elements)
    assert ids == ["approval-node", "rule-end-cap"]
    for el in amber_elements:
        assert re.search(r'fill="#F59E0B"', el, re.I), el
        assert not re.search(r'stroke="#F59E0B"', el, re.I), el


@pytest.mark.parametrize("name", sorted(SVGS))
def test_hero_copy_is_present_as_navy_shapes(name):
    """Each line of copy is a navy path group labelled with its text, so the
    words are exact even though the glyphs are outlines (no teal text)."""
    svg = _svg(name)
    groups = dict(re.findall(r'<g aria-label="([^"]+)"([^>]*)>', svg))
    for line in COPY:
        assert line in groups, f"missing copy: {line!r}"
        assert f'fill="{NAVY}"' in groups[line], f"{line!r} must be navy"
    # Glyph groups contain paths only.
    assert "<path" in svg


@pytest.mark.parametrize("name", sorted(SVGS))
def test_hero_flow_has_four_labelled_steps(name):
    svg = _svg(name)
    order = [svg.index(f'aria-label="{label}"') for label in FLOW_LABELS]
    assert order == sorted(order)
    assert 'id="approval-node"' in svg
    assert 'id="approval-check"' in svg
    check = re.search(r'<path id="approval-check"[^>]*>', svg).group(0)
    assert f'stroke="{NAVY}"' in check


# ---------------------------------------------------------------------------
# Task 5: CLAUDE.md, README.md, docs/setup.md and the rebuild-crypto-bot skill.
# ---------------------------------------------------------------------------
CLAUDE_MD = ROOT / "CLAUDE.md"
README = ROOT / "README.md"
SETUP_MD = ROOT / "docs" / "setup.md"
SKILL_MD = ROOT / ".claude" / "skills" / "rebuild-crypto-bot" / "SKILL.md"
SPEC = ROOT / "docs" / "specs" / "2026-11-27-github-repo-kit-design.md"
WHATS_NEXT = ROOT / "docs" / "whats-next.md"
STATE = ROOT / "cryptobt" / "state"
KIT_DOCS = [CLAUDE_MD, README, SETUP_MD, SKILL_MD]

CLAUDE_SECTIONS = [
    "## What this is",
    "## Hard rules",
    "## If asked to set up or move the bot",
    "## Repo map",
    "## Commands",
    "## Working conventions",
    "## Brand",
]
NETWORK_RULE = (
    "The paper bot's only network code is `paper/coinbase.py`, which reads public Coinbase market "
    "data. Research downloads (`data/binance.py`, the basis check) read public data only. No code "
    "may call an order or authenticated endpoint, and no API keys are used."
)
TAGLINE = "AI-built research harness and paper-trading bot for crypto perpetual futures. Paper only."


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _spec_hard_rules() -> list[str]:
    """The hard-rule bullets of spec section 5.4, verbatim."""
    lines = _read(SPEC).splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith("2. **Hard rules.**"))
    rules = []
    for line in lines[start + 1:]:
        if not line.startswith("   - "):
            break
        rules.append(line.strip()[2:])
    assert len(rules) == 5
    return rules


def test_claude_md_under_200_lines_and_has_hard_rules():
    text = _read(CLAUDE_MD)
    assert len(text.splitlines()) < 200
    for phrase in ["order or authenticated endpoint", "no API keys", "dashboard.key", "launchctl",
                   "one Mac"]:
        assert phrase in text, phrase
    assert NETWORK_RULE in _spec_hard_rules(), "spec 5.4 network rule changed"
    assert f"- {NETWORK_RULE}" in text
    assert "re-freeze" in text or "re-open the holdout" in text
    for rule in _spec_hard_rules():
        assert f"- {rule}" in text, f"hard rule not verbatim: {rule}"
    positions = [text.index(h + "\n") for h in CLAUDE_SECTIONS]
    assert positions == sorted(positions), "sections out of order"
    assert "rebuild-crypto-bot" in text and "docs/setup.md" in text
    for token in [NAVY, TEAL, AMBER, PAPER, "Inter", "JetBrains Mono", "docs/assets/"]:
        assert token in text, token


def _cli_commands(text: str) -> list[list[str]]:
    """Each ``python -m cryptobt ...`` mention, split into tokens up to the line or code end."""
    found = []
    for m in re.finditer(r"python -m cryptobt ([^`\n]*)", text):
        found.append(m.group(1).split())
    return found


def _subparsers(parser):
    import argparse
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return None


@pytest.mark.parametrize("path", KIT_DOCS, ids=lambda p: p.name)
def test_claude_md_commands_exist(path):
    """Every CLI mention in the kit docs names a real argparse command and real flags."""
    from cryptobt.__main__ import _parser

    commands = _cli_commands(_read(path))
    if path in (CLAUDE_MD, SETUP_MD, SKILL_MD):
        assert commands, f"{path.name} names no commands"
    top = _subparsers(_parser())
    for tokens in commands:
        assert tokens and tokens[0] in top, f"{path.name}: unknown command {tokens}"
        parser = top[tokens[0]]
        rest = tokens[1:]
        nested = _subparsers(parser)
        if nested is not None:
            assert rest and rest[0] in nested, f"{path.name}: unknown sub-command {tokens}"
            parser = nested[rest[0]]
            rest = rest[1:]
        options = {s for a in parser._actions for s in a.option_strings}
        for tok in rest:
            tok = tok.strip("[]")
            if tok.startswith("--"):
                flag = tok.split("=")[0].rstrip(".,;:)")
                assert flag in options, f"{path.name}: unknown flag {flag} in {tokens}"


def test_skill_frontmatter_and_human_steps():
    text = _read(SKILL_MD)
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert m, "missing frontmatter"
    front = dict(line.split(": ", 1) for line in m.group(1).splitlines() if ": " in line)
    assert front.get("name") == "rebuild-crypto-bot"
    desc = front.get("description", "").lower()
    for phrase in ["set up", "rebuild", "move the paper bot", "repo link"]:
        assert phrase in desc, phrase
    body = text[m.end():]
    hand = re.search(r"^## Tishan runs these in his own Terminal\n(.*?)(?=^## )", body, re.S | re.M)
    assert hand, "missing the hand-off section"
    for step in ["paper install", "launchctl", "paper url", "paper open", "paper export"]:
        assert step in hand.group(1), step
    rules = re.search(r"^## Rules for this skill\n(.*?)(?=^## )", body, re.S | re.M)
    assert rules and "`paper url`" in rules.group(1) and "`paper open`" in rules.group(1)
    for phrase in ["scripts/bootstrap.sh", "paper import", "setup check", "docs/setup.md",
                   "dashboard.key", "never push"]:
        assert phrase in body.lower() if phrase == "never push" else phrase in body, phrase
    assert "bootstrap.sh --skip-data" not in body, "--skip-data does not fix a blocked network"
    hand_text = hand.group(1)
    assert hand_text.index("paper uninstall", hand_text.index("Restoring")) < hand_text.index("`mv`")
    assert ".paper-import-" in hand_text


def test_claude_md_keeps_key_commands_for_tishan():
    """`paper url` and `paper open` both use the dashboard key: Claude never runs either."""
    text = _read(CLAUDE_MD)
    rules = text[text.index("## Hard rules"):text.index("## If asked to set up")]
    assert "python -m cryptobt paper url" in rules and "python -m cryptobt paper open" in rules
    commands = text[text.index("## Commands"):text.index("## Working conventions")]
    tishan = commands[commands.index("only Tishan runs them"):]
    assert "cryptobt paper open" in tishan and "cryptobt paper url" in tishan
    assert "paper_protocol.json" in text


def test_setup_md_offers_paper_open():
    move = _read(SETUP_MD)
    move = move[move.index("## B. Move the paper bot"):move.index("## C. Manual checks")]
    assert "cryptobt paper open" in move
    assert move.index("paper open") < move.index("setup check", move.index("paper open"))


def test_setup_md_move_order_and_recovery():
    text = _read(SETUP_MD)
    for heading in ["## A. Fresh rebuild", "## B. Move the paper bot", "## C. Manual checks"]:
        assert heading in text, heading
    move = text[text.index("## B. Move the paper bot"):text.index("## C. Manual checks")]
    assert "two Macs" in move
    assert move.index("two Macs") < move.index("paper export")
    steps = ["paper uninstall", "launchctl bootout", "paper export", "paper import",
             "paper install", "launchctl bootstrap", "paper url", "setup check"]
    order = [move.index(s) for s in steps]
    assert order == sorted(order), "move steps out of order"
    assert "If an import is interrupted" in move
    assert "paper.bak-" in move and re.search(r"^\s*mv .*paper\.bak-", move, re.M)
    restore = move[move.index("If an import is interrupted"):]
    steps = ["paper uninstall", "launchctl bootout", "mv paper", "paper status", "setup check",
             "paper install", "launchctl bootstrap"]
    order = [restore.index(s) for s in steps]
    assert order == sorted(order), "restore must stop the bot before mv, then confirm and restart"
    assert ".paper-import-" in restore and "Claude never removes it" in restore


def _number_tokens(text: str) -> list[str]:
    text = re.sub(r"https?://[^\s)\"']+", "", text)  # badge and link URLs
    return [t for t in re.findall(r"\$?\d+(?:,\d{3})*(?:\.\d+)?%?", text) if "$" in t or "%" in t]


def _json_numbers(obj):
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        yield float(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _json_numbers(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _json_numbers(v)


def _in_state(token: str, numbers: list[float]) -> bool:
    """Exact match only (a percentage is the stored fraction times 100); no loose rounding."""
    want = float(token.strip("$%").replace(",", ""))
    scale = 100 if token.endswith("%") else 1
    return any(abs(abs(n) * scale - want) < 1e-9 for n in numbers)


def test_readme_hero_and_no_invented_numbers():
    text = _read(README)
    first = next(l for l in text.splitlines() if l.strip())
    assert "docs/assets/repo-hero.svg" in first
    assert TAGLINE in text
    badges = re.findall(r"https://img\.shields\.io/badge/[^\s)\"']+", text)
    assert len(badges) >= 3
    for b in badges:
        assert "14B8A6" in b and "labelColor=0B1F33" in b, b
    joined = " ".join(badges)
    assert "paper_trading" in joined and "private" in joined
    count = re.search(r"badge/tests-(\d+)_passing", joined)
    assert count and int(count.group(1)) > 0
    corpus = _read(WHATS_NEXT)
    numbers = [n for p in STATE.glob("*.json") for n in _json_numbers(json.loads(_read(p)))]
    tokens = _number_tokens(text)
    assert tokens, "expected headline results"
    for tok in tokens:
        literal = re.search(rf"(?<![\d.]){re.escape(tok)}(?![\d])", corpus)
        assert literal or _in_state(tok, numbers), f"README number not sourced: {tok}"
    assert "docs/whats-next.md" in text


@pytest.mark.parametrize("path", KIT_DOCS, ids=lambda p: p.name)
def test_docs_never_link_claude_home(path):
    text = _read(path)
    assert "~/.claude" not in text
    assert "/Users/" not in text


def test_git_tracks_no_secrets():
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True,
                             check=True, timeout=30).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        pytest.skip("git not available")
    for f in out:
        assert not f.startswith("cryptobt/paper/"), f
        assert not f.endswith("dashboard.key"), f
        assert ".venv/" not in f and not f.startswith(".venv"), f
        assert "data_cache/" not in f and not f.startswith("cryptobt/reports/"), f


def test_backup_and_temp_folders_ignored():
    paths = ["cryptobt/paper.bak-20261127T000000Z/dashboard.key",
             "cryptobt/paper.failed-import/x",
             "cryptobt/.paper-import-abc/x",
             "cryptobt/paper/state.json"]
    for p in paths:
        try:
            r = subprocess.run(["git", "check-ignore", "-q", p], cwd=ROOT, capture_output=True,
                               timeout=30)
        except (OSError, subprocess.SubprocessError):
            pytest.skip("git not available")
        assert r.returncode == 0, f"{p} is not gitignored"
    out = subprocess.run(["git", "ls-files", "-ci", "--exclude-standard"], cwd=ROOT,
                         capture_output=True, text=True, timeout=30).stdout
    assert out.strip() == "", out


def test_requirements_lock_pins_core_deps():
    lock = (Path(__file__).resolve().parents[1] / "requirements.lock").read_text().splitlines()
    pinned = {l.split("==")[0].strip().lower() for l in lock if "==" in l}
    for name in ("pandas", "numpy", "scipy", "statsmodels", "scikit-learn", "torch", "requests"):
        assert name in pinned, name
    assert not any(l.lower().startswith("cryptobt") or " @ " in l or "file://" in l for l in lock)
