#!/usr/bin/env python3
"""Generate the archive logo: a 4x4 grid of squares in the series colours (colors.json),
the bottom-right 2x2 merged into one accent square carrying an "A".
Favicon: letter-free 3x3 grid. Apple touch icon: the 4x4 grid with the A.
Writes site/favicon.svg and site/apple-touch-icon.png (needs ImageMagick for the PNG)."""
import colorsys, json, shutil, subprocess
from pathlib import Path

ROOT = Path(__file__).parent / "site"
ACCENT = "#c2410c"  # --acc of the site

def hue(h):
    return colorsys.rgb_to_hsv(*[int(h[i:i+2], 16)/255 for i in (1, 3, 5)])[0]

cols = sorted({v["light"] for v in json.loads((ROOT / "data/colors.json").read_text()).values()}, key=hue)
N, CELL, GAP = 4, 20, 4
S = N*CELL + (N+1)*GAP          # 100
BIG = 2*CELL + GAP              # merged square, 44
B0 = GAP + 2*(CELL+GAP)         # its origin, 52

def svg(bg=None):
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {S} {S}">']
    if bg: o.append(f'<rect width="{S}" height="{S}" fill="{bg}"/>')
    k = 0
    for r in range(N):
        for c in range(N):
            if r >= 2 and c >= 2: continue
            col = cols[k * 5 % len(cols)]; k += 1   # stride 5 scatters neighbouring hues
            o.append(f'<rect x="{GAP+c*(CELL+GAP)}" y="{GAP+r*(CELL+GAP)}" width="{CELL}" height="{CELL}" rx="2.5" fill="{col}"/>')
    o.append(f'<rect x="{B0}" y="{B0}" width="{BIG}" height="{BIG}" rx="2.5" fill="{ACCENT}"/>')
    x0, x1, xm = B0+9, B0+BIG-9, B0+BIG/2
    y0, y1 = B0+8, B0+BIG-8
    yb = y0 + (y1-y0)*.62
    f = lambda y: x0 + (xm-x0)*(y-y1)/(y0-y1)   # left edge x at height y
    o.append(f'<path d="M{x0} {y1}L{xm} {y0}L{x1} {y1}M{f(yb):.1f} {yb:.1f}H{2*xm-f(yb):.1f}" fill="none" stroke="#fff" stroke-width="5.5" stroke-linejoin="miter"/>')
    o.append("</svg>")
    return "".join(o)

def fav(merged=False, n=3, gap=5, cell=26):
    """Letter-free favicon: n x n grid, tight gaps so it survives 16px."""
    size = n*cell + (n+1)*gap
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}">']
    k = 0
    for r in range(n):
        for c in range(n):
            x, y = gap+c*(cell+gap), gap+r*(cell+gap)
            if merged and r >= 1 and c >= 1:
                if (r, c) == (1, 1):
                    o.append(f'<rect x="{x}" y="{y}" width="{2*cell+gap}" height="{2*cell+gap}" rx="3" fill="{ACCENT}"/>')
                continue
            o.append(f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="3" fill="{cols[k*5 % len(cols)]}"/>'); k += 1
    o.append("</svg>")
    return "".join(o)

(ROOT / "favicon.svg").write_text(fav())
if shutil.which("magick"):
    tmp = ROOT / ".apple.svg"; tmp.write_text(svg(bg="#fafaf7"))
    subprocess.run(["magick", "-background", "none", "-density", "600", str(tmp), "-resize", "180x180", str(ROOT / "apple-touch-icon.png")], check=True)
    tmp.unlink()
