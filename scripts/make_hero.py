#!/usr/bin/env python3
"""Build the README hero and the GitHub social preview as self-contained SVGs.

Every glyph is converted to an outline path with fontTools, so the files need
no fonts, no <text>, no <style> and no external links, and they render the same
on GitHub as they do locally. Advance widths come from hmtx and pair kerning
from the GPOS 'kern' feature.

Run once by hand; the SVGs (and the PNGs rendered from them with headless
Chrome) are committed:

    .venv/bin/python scripts/make_hero.py [--fonts DIR] [--out DIR]

The output is deterministic: a re-run with the same fonts gives identical files.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

REPO = Path(__file__).resolve().parents[1]
DEFAULT_FONTS = Path("~/.claude/brand/fonts").expanduser()
DEFAULT_OUT = REPO / "docs" / "assets"

# Ledger to Logic palette. Tints are opacity on these hexes, never new colours.
NAVY = "#0B1F33"
TEAL = "#14B8A6"
AMBER = "#F59E0B"
PAPER = "#F8FAFC"

TITLE = "Crypto Strategy Lab"
SUBLINE = "Paper trading on live Coinbase prices. No real orders."
STEPS = ["Live prices", "Strategy signal", "Paper fills", "You approve go-live"]
TOOLS = "Python · pandas · Coinbase public data · launchd"

FONT_FILES = {
    "regular": "Inter-Regular.ttf",
    "medium": "Inter-Medium.ttf",
    "semibold": "Inter-SemiBold.ttf",
    "mono": "JetBrainsMono-Regular.ttf",
}


def _xadv(value) -> int:
    return (getattr(value, "XAdvance", 0) or 0) if value is not None else 0


def num(v: float) -> str:
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


class Font:
    """Glyph outlines, advances and GPOS pair kerning for one static TTF."""

    def __init__(self, path: Path):
        self.tt = TTFont(path)
        self.upem = self.tt["head"].unitsPerEm
        self.cmap = self.tt.getBestCmap()
        self.glyphs = self.tt.getGlyphSet()
        self.hmtx = self.tt["hmtx"]
        self._pair_subtables = self._kern_pair_subtables()

    def _kern_pair_subtables(self) -> list:
        if "GPOS" not in self.tt:
            return []
        gpos = self.tt["GPOS"].table
        indices: list[int] = []
        for rec in gpos.FeatureList.FeatureRecord:
            if rec.FeatureTag == "kern":
                for i in rec.Feature.LookupListIndex:
                    if i not in indices:
                        indices.append(i)
        subtables = []
        for i in sorted(indices):
            lookup = gpos.LookupList.Lookup[i]
            for st in lookup.SubTable:
                if lookup.LookupType == 9:
                    st = st.ExtSubTable
                if getattr(st, "LookupType", lookup.LookupType) == 2:
                    subtables.append(st)
        return subtables

    def kern(self, left: str, right: str) -> int:
        """First PairPos subtable covering the left glyph decides, as HarfBuzz does."""
        for st in self._pair_subtables:
            cov = st.Coverage.glyphs
            if left not in cov:
                continue
            if st.Format == 1:
                for rec in st.PairSet[cov.index(left)].PairValueRecord:
                    if rec.SecondGlyph == right:
                        return _xadv(rec.Value1)
                continue  # format 1 only applies when the pair is listed
            c1 = st.ClassDef1.classDefs.get(left, 0)
            c2 = st.ClassDef2.classDefs.get(right, 0)
            return _xadv(st.Class1Record[c1].Class2Record[c2].Value1)
        return 0

    def glyph_names(self, text: str) -> list[str]:
        return [self.cmap[ord(ch)] for ch in text]

    def layout(self, text: str, size: float, tracking: float = 0.0):
        """Return [(glyph, x_offset_px)] and the total advance in px."""
        scale = size / self.upem
        names = self.glyph_names(text)
        x = 0.0
        placed = []
        for i, g in enumerate(names):
            placed.append((g, x))
            adv = self.hmtx[g][0]
            if i + 1 < len(names):
                adv += self.kern(g, names[i + 1])
                x += adv * scale + tracking
            else:
                x += adv * scale
        return placed, x

    def path(self, text: str, size: float, x: float, baseline: float,
             anchor: str = "start", tracking: float = 0.0) -> tuple[str, float]:
        placed, width = self.layout(text, size, tracking)
        if anchor == "middle":
            x -= width / 2
        elif anchor == "end":
            x -= width
        scale = size / self.upem
        pen = SVGPathPen(self.glyphs, ntos=num)
        for g, dx in placed:
            tpen = TransformPen(pen, (scale, 0, 0, -scale, x + dx, baseline))
            self.glyphs[g].draw(tpen)
        return pen.getCommands(), width


@dataclass
class Spec:
    name: str
    title: str
    width: int
    height: int
    title_size: float
    title_tracking: float
    title_x: float
    title_y: float
    title_anchor: str
    sub_size: float
    sub_x: float
    sub_y: float
    sub_anchor: str
    flow_y: float
    nodes: tuple[float, float, float, float]
    ring_r: float
    inner_r: float
    amber_r: float
    ring_w: float
    inner_w: float
    line_w: float
    chevron: tuple[float, float]  # half-length along the line, half-height
    check_w: float
    label_size: float
    label_y: float
    tools_size: float
    tools_y: float


def text_group(font: Font, text: str, size: float, x: float, y: float,
               anchor: str = "start", tracking: float = 0.0,
               opacity: float | None = None) -> str:
    d, _ = font.path(text, size, x, y, anchor, tracking)
    op = f' fill-opacity="{num(opacity)}"' if opacity is not None else ""
    return f'  <g aria-label="{text}" fill="{NAVY}"{op}><path d="{d}"/></g>'


def centred_nodes(spec: Spec, font: Font) -> tuple[float, ...]:
    """Shift the flow so its labelled extent (nodes and labels) sits centred;
    the long last label would otherwise pull it off to the right."""
    lefts, rights = [], []
    for cx, label in zip(spec.nodes, STEPS):
        half = max(font.layout(label, spec.label_size)[1] / 2, spec.amber_r)
        lefts.append(cx - half)
        rights.append(cx + half)
    shift = round((spec.width - min(lefts) - max(rights)) / 2)
    return tuple(cx + shift for cx in spec.nodes)


def build(spec: Spec, fonts: dict[str, Font]) -> str:
    W, H = spec.width, spec.height
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
        f'viewBox="0 0 {W} {H}" role="img" aria-labelledby="t">',
        f'  <title id="t">{spec.title}</title>',
        f'  <rect width="{W}" height="{H}" fill="{PAPER}"/>',
        # Letterhead: navy rule, teal line, short amber end-cap.
        f'  <rect width="{W}" height="6" fill="{NAVY}"/>',
        f'  <rect y="6" width="{W}" height="2" fill="{TEAL}"/>',
        f'  <rect id="rule-end-cap" x="{W - 164}" y="6" width="72" height="2" fill="{AMBER}"/>',
        text_group(fonts["semibold"], TITLE, spec.title_size, spec.title_x, spec.title_y,
                   spec.title_anchor, spec.title_tracking),
        text_group(fonts["regular"], SUBLINE, spec.sub_size, spec.sub_x, spec.sub_y,
                   spec.sub_anchor, opacity=0.8),
    ]

    cy = spec.flow_y
    n = centred_nodes(spec, fonts["medium"])
    radii = (spec.ring_r, spec.ring_r, spec.ring_r, spec.amber_r)
    cl, ch = spec.chevron
    flow = [f'  <g fill="none" stroke="{TEAL}" stroke-linecap="round" stroke-linejoin="round">']
    for i in range(3):
        x1 = n[i] + radii[i]
        x2 = n[i + 1] - radii[i + 1]
        mid = (x1 + x2) / 2
        flow.append(f'    <line x1="{num(x1)}" y1="{num(cy)}" x2="{num(x2)}" y2="{num(cy)}" '
                    f'stroke-width="{num(spec.line_w)}"/>')
        flow.append(f'    <path d="M{num(mid - cl)},{num(cy - ch)} L{num(mid + cl)},{num(cy)} '
                    f'L{num(mid - cl)},{num(cy + ch)}" stroke-width="{num(spec.line_w)}"/>')
    # 1: open ring. 2 and 3: double rings.
    flow.append(f'    <circle cx="{num(n[0])}" cy="{num(cy)}" r="{num(spec.ring_r)}" '
                f'stroke-width="{num(spec.ring_w)}"/>')
    for cx in n[1:3]:
        flow.append(f'    <circle cx="{num(cx)}" cy="{num(cy)}" r="{num(spec.ring_r)}" '
                    f'stroke-width="{num(spec.ring_w)}"/>')
        flow.append(f'    <circle cx="{num(cx)}" cy="{num(cy)}" r="{num(spec.inner_r)}" '
                    f'stroke-width="{num(spec.inner_w)}"/>')
    flow.append("  </g>")
    out += flow

    # 4: the human approval, amber with a navy check.
    k = spec.amber_r / 32  # check geometry is drawn for r=32 and scaled
    ax = n[3]
    out.append(f'  <circle id="approval-node" cx="{num(ax)}" cy="{num(cy)}" '
               f'r="{num(spec.amber_r)}" fill="{AMBER}"/>')
    out.append(f'  <path id="approval-check" d="M{num(ax - 13.8 * k)},{num(cy + 0.7 * k)} '
               f'l{num(9.5 * k)},{num(10.9 * k)} {num(21.1 * k)},{num(-22.5 * k)}" fill="none" '
               f'stroke="{NAVY}" stroke-width="{num(spec.check_w)}" stroke-linecap="round" '
               f'stroke-linejoin="round"/>')

    for cx, label in zip(n, STEPS):
        out.append(text_group(fonts["medium"], label, spec.label_size, cx, spec.label_y, "middle"))

    out.append(text_group(fonts["mono"], TOOLS, spec.tools_size, W / 2, spec.tools_y,
                          "middle", opacity=0.7))
    out.append("</svg>")
    return "\n".join(out) + "\n"


HERO = Spec(
    name="repo-hero.svg", title="Crypto Strategy Lab — repository hero",
    width=1280, height=400,
    title_size=44, title_tracking=-0.5, title_x=64, title_y=72, title_anchor="start",
    sub_size=22, sub_x=64, sub_y=114, sub_anchor="start",
    flow_y=232, nodes=(250, 510, 770, 1030),
    ring_r=28, inner_r=14, amber_r=32, ring_w=2.5, inner_w=2, line_w=2.25,
    chevron=(5, 7.2), check_w=4,
    label_size=22, label_y=300, tools_size=22, tools_y=360,
)

PREVIEW = Spec(
    name="social-preview.svg", title="Crypto Strategy Lab — social preview",
    width=1280, height=640,
    title_size=56, title_tracking=-0.6, title_x=640, title_y=164, title_anchor="middle",
    sub_size=28, sub_x=640, sub_y=222, sub_anchor="middle",
    flow_y=358, nodes=(220, 500, 780, 1060),
    ring_r=36, inner_r=18, amber_r=42, ring_w=2.75, inner_w=2.25, line_w=2.5,
    chevron=(6, 8.7), check_w=5.25,
    label_size=28, label_y=442, tools_size=28, tools_y=518,
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fonts", type=Path, default=DEFAULT_FONTS,
                    help="directory holding the Inter and JetBrains Mono TTFs")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory")
    args = ap.parse_args(argv)

    fonts = {k: Font(args.fonts.expanduser() / f) for k, f in FONT_FILES.items()}
    args.out.mkdir(parents=True, exist_ok=True)
    for spec in (HERO, PREVIEW):
        path = args.out / spec.name
        path.write_text(build(spec, fonts), encoding="utf-8")
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
