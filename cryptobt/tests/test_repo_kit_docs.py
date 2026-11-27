"""Repo-kit docs and brand assets. Only the committed files are checked; nothing
is rendered or fetched here."""
import re
import struct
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
