#!/usr/bin/env python3
"""Derive one accent colour per rubrik from its cover art -> site/data/colors.json.

For each rubrik the most common covers are pooled (weighted by use), the
dominant saturated hue is picked in OKLCH, then stepped into a readable
lightness band for the light and the dark chart surface.

Usage: colors.py       (needs ImageMagick, same as harvest.py)
"""
import collections, json, math, re, shutil, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).parent / "site"  # the static site; data/ and img/ live inside it
NOISE = {"Podcast", "Podcast_Alles_Kurzfeed", "Allgemein", "Ankündigungen"}
IM = shutil.which("magick") or "convert"
NEUTRAL_HUE = 250  # grayscale covers fall back to a muted blue
L_LIGHT, L_DARK = 0.56, 0.64  # OKLCH lightness per surface (>=3:1 against both)


def lin(c): c /= 255; return c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4
def unlin(c): c = max(0, min(1, c)); return 12.92 * c if c <= .0031308 else 1.055 * c ** (1 / 2.4) - .055

def to_oklch(r, g, b):
    r, g, b = lin(r), lin(g), lin(b)
    l = (.4122214708 * r + .5363325363 * g + .0514459929 * b) ** (1 / 3)
    m = (.2119034982 * r + .6806995451 * g + .1073969566 * b) ** (1 / 3)
    s = (.0883024619 * r + .2817188376 * g + .6299787005 * b) ** (1 / 3)
    L = .2104542553 * l + .7936177850 * m - .0040720468 * s
    a = 1.9779984951 * l - 2.4285922050 * m + .4505937099 * s
    bb = .0259040371 * l + .7827717662 * m - .8086757660 * s
    return L, math.hypot(a, bb), math.degrees(math.atan2(bb, a)) % 360

def from_oklch(L, C, H):
    """Gamut-clamp by lowering chroma until the colour fits sRGB."""
    while True:
        a, b = C * math.cos(math.radians(H)), C * math.sin(math.radians(H))
        l, m, s = (L + .3963377774 * a + .2158037573 * b) ** 3, (L - .1055613458 * a - .0638541728 * b) ** 3, (L - .0894841775 * a - 1.2914855480 * b) ** 3
        rgb = (4.0767416621 * l - 3.3077115913 * m + .2309699292 * s,
               -1.2684380046 * l + 2.6097574011 * m - .3413193965 * s,
               -.0041960863 * l - .7034186147 * m + 1.7076147010 * s)
        if all(-.0005 <= c <= 1.0005 for c in rgb) or C < .005:
            return "#%02x%02x%02x" % tuple(round(unlin(c) * 255) for c in rgb)
        C -= .004


def pixels(path):
    out = subprocess.run([IM, str(path) + "[0]", "-resize", "24x24!", "-depth", "8", "txt:-"], capture_output=True, text=True, check=True).stdout
    return [tuple(map(int, m)) for m in re.findall(r"\(\s*(\d+),\s*(\d+),\s*(\d+)", out)]


def dominant(weighted_paths):
    bins = collections.defaultdict(lambda: [0.0, 0.0, 0.0, 0.0])  # weight, sumC, sumcos, sumsin
    total = 0.0
    for path, wt in weighted_paths:
        try:
            px = pixels(path)
        except Exception:
            continue
        for r, g, b in px:
            L, C, H = to_oklch(r, g, b)
            if C < .05 or L > .95 or L < .15:
                continue
            w = wt * C * C
            k = int(H // 15)
            e = bins[k]
            e[0] += w; e[1] += w * C; e[2] += w * math.cos(math.radians(H)); e[3] += w * math.sin(math.radians(H))
            total += w
    if not bins or total < 1e-3:
        return None
    # smooth over neighbouring hue bins so a hue split across a boundary still wins
    best = max(range(24), key=lambda k: sum(bins[(k + d) % 24][0] for d in (-1, 0, 1) if (k + d) % 24 in bins))
    ks = [(best + d) % 24 for d in (-1, 0, 1) if (best + d) % 24 in bins]
    w = sum(bins[k][0] for k in ks)
    C = sum(bins[k][1] for k in ks) / w
    H = math.degrees(math.atan2(sum(bins[k][3] for k in ks), sum(bins[k][2] for k in ks))) % 360
    return C, H


def main():
    if not shutil.which(IM):  # without it every cover is silently skipped and all rubriks fall back to blue
        sys.exit(f"colors.py: ImageMagick ({IM}) not found, refusing to overwrite colors.json")
    eps = json.load(open(ROOT / "data" / "episodes.json"))
    imgs = collections.defaultdict(collections.Counter)
    n = collections.Counter()
    for e in eps:
        for s in e["series"]:
            if s in NOISE:
                continue
            n[s] += 1
            if e.get("thumb"):
                imgs[s][e["thumb"]] += 1
    res = {}
    for s in n:
        top = imgs[s].most_common(12)
        d = dominant([(ROOT / p, c) for p, c in top])
        src = "cover"
        if d is None:
            d, src = (0.12, NEUTRAL_HUE), "fallback"
        C, H = d
        C = max(.11, min(.17, C))
        res[s] = {"light": from_oklch(L_LIGHT, C, H), "dark": from_oklch(L_DARK, C, H), "hue": round(H), "source": src}
    if len(res) >= 3 and all(r["source"] == "fallback" for r in res.values()):
        sys.exit("colors.py: no cover could be read, refusing to overwrite colors.json with the fallback colour")
    (ROOT / "data" / "colors.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    for s, _ in n.most_common(12):
        print(f"{s:24} {res[s]['light']} {res[s]['dark']} h={res[s]['hue']} {res[s]['source']}")


if __name__ == "__main__":
    main()
