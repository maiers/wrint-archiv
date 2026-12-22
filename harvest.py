#!/usr/bin/env python3
"""Harvest WRINT episodes from archive.org and wrint.de into site/data/episodes.json.

Usage: harvest.py          update mode (reuses audio/cover info from the last run)
       harvest.py --full   re-fetch everything
"""
import html, json, re, shutil, subprocess, sys, time, urllib.parse, urllib.request
from collections import Counter
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SITE = Path(__file__).parent / "site"
OUT = SITE / "data"
UA = {"User-Agent": "wrint-archive-browser/0.1"}


def get(url, retries=4):
    for i in range(retries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return json.load(r), r.headers
        except Exception as e:
            if i == retries - 1:
                raise
            time.sleep(2 * (i + 1))


def strip_html(s):
    s = re.sub(r"<(br|/p|/li)\s*/?>", "\n", s or "", flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\n{3,}", "\n\n", html.unescape(s)).strip()


def as_list(v):
    return v if isinstance(v, list) else ([v] if v else [])


def archive_items():
    q = urllib.parse.urlencode({
        "q": 'creator:"Holger Klein" AND mediatype:audio', "rows": 10000, "output": "json",
        "fl[]": ["identifier", "title", "creator", "date", "publicdate", "description", "subtitle", "collection"],
    }, doseq=True)
    d, _ = get("https://archive.org/advancedsearch.php?" + q)
    return d["response"]["docs"]


def audio_file(ident):
    d, _ = get(f"https://archive.org/metadata/{ident}")
    mp3 = [f for f in d.get("files", []) if f.get("format", "").endswith("MP3") and not f["name"].endswith("_spectrogram.png")]
    # prefer original over derivative
    mp3.sort(key=lambda f: f.get("source") != "original")
    imgs = [f for f in d.get("files", []) if f.get("format") in ("JPEG", "PNG") and f.get("source") == "original"]  # derivative PNGs are auto-made waveforms
    imgs.sort(key=lambda f: f["format"] != "JPEG")
    thumb = (imgs[0]["name"], imgs[0].get("md5")) if imgs else None
    if not mp3:  # fall back to other audio containers (e.g. .oga on some old items)
        mp3 = [f for f in d.get("files", []) if f["name"].lower().endswith((".oga", ".ogg", ".opus", ".m4a", ".flac"))]
        mp3.sort(key=lambda f: f.get("source") != "original")
    if not mp3:
        return None, None, None, None
    f = mp3[0]
    return f["name"], int(f.get("size") or 0), float(f["length"]) if f.get("length", "").replace(".", "", 1).isdigit() else None, thumb


IMG = SITE / "img"

# wrint.de categories that are really one series; merged when building episodes
SERIES_ALIAS = {}  # e.g. {"Wein": "Flaschen"}; empty on purpose: rely on the tags wrint.de uses

# hand-curated corrections for items the automatic matching cannot know about
MANUAL = {
    "nsfw001-aufbruch-ins-ungewisse": {  # Tim Pritlove's "Not Safe For Work", 2009, Holger Klein as co-host
        "title": "NSFW001 Aufbruch ins Ungewisse", "series": ["Not Safe For Work"],
        "wp": "https://not-safe-for-work.de/nsfw001-aufbruch-ins-ungewisse/",
    },
}


def merge_series(cats):
    out = []
    for c in cats:
        c = SERIES_ALIAS.get(c, c)
        if c not in out:
            out.append(c)
    return out
IM = shutil.which("magick") or shutil.which("convert") or "convert"  # ImageMagick 7 / 6


def cache_image(ident, name, md5):
    """Download one cover per unique md5, shrink to 160px JPEG, return relative path."""
    if not md5:
        return None
    rel = f"img/{md5[:12]}.jpg"
    dest = SITE / rel
    if dest.exists():
        return rel
    IMG.mkdir(exist_ok=True)
    tmp = IMG / f"{md5[:12]}.src"
    try:
        req = urllib.request.Request(f"https://archive.org/download/{ident}/{urllib.parse.quote(name)}", headers=UA)
        with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        cmd = [IM, str(tmp) + "[0]", "-resize", "160x160^", "-gravity", "center", "-extent", "160x160", "-quality", "80", str(dest)]
        subprocess.run(cmd, check=True, capture_output=True)
    except Exception as e:
        print("image failed", ident, e, file=sys.stderr)
        rel = None
    finally:
        tmp.unlink(missing_ok=True)
    return rel


def wp_posts():
    cats = {}
    page = 1
    while True:
        try:
            d, _ = get(f"https://wrint.de/wp-json/wp/v2/categories?per_page=100&page={page}&_fields=id,name")
        except Exception:
            break
        for c in d:
            cats[c["id"]] = html.unescape(c["name"])
        if len(d) < 100:
            break
        page += 1
    posts, page = [], 1
    while True:
        try:
            d, h = get(f"https://wrint.de/wp-json/wp/v2/posts?per_page=100&page={page}&_fields=id,date,link,title,categories,excerpt")
        except Exception:
            break
        for p in d:
            posts.append({
                "wpId": p["id"], "link": p["link"], "date": p["date"][:10],
                "title": html.unescape(p["title"]["rendered"]),
                "cats": [cats.get(c, str(c)) for c in p["categories"]],
                "excerpt": strip_html(p["excerpt"]["rendered"]),
            })
        if page >= int(h.get("X-WP-TotalPages", 1)):
            break
        page += 1
    return posts


def norm(t):
    t = re.sub(r"^(wr\s*\d+|\d{4}-\d{2}-\d{2})\s*", "", t.lower())
    t = re.sub(r"\((mit|und|feat)[^)]*\)", "", t)  # "(Mit Toby Baier)" suffixes
    t = t.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    t = re.sub(r"^mam\s*(\d+)", r"makro am mikro \1", t)  # MaM21 = Makro am Mikro 21
    return re.sub(r"[^a-z0-9]+", "", t)


def ep_num(d):
    """Episode number from the title ("WR1387 ...", "1049 ...") or the identifier ("wr1631_...", "holgi23-wr1714-...")."""
    m = (re.match(r"\s*WR\s*0*(\d+)", d.get("title", ""), re.I)
         or re.match(r"\s*0*(\d{1,4})\s+\S", d.get("title", ""))
         or re.search(r"(?:^|[-_])wr0*(\d+)(?=[-_]|$)", d["identifier"], re.I))
    return int(m.group(1)) if m else None


def norm_words(t):
    t = t.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def numerals(t):
    """Roman (up to 39) and arabic numerals in a title, e.g. 'Ferngespräche XXII' -> {'xxii'}."""
    toks = norm_words(re.sub(r"\([^)]*\)", "", t)).split()
    return {w for w in toks if re.fullmatch(r"(?:x{0,3})(?:ix|iv|v?i{0,3})", w) or re.fullmatch(r"\d{1,4}", w)}


def fuzzy_match(title, cands):
    """Best post (from [(normalized title, post)]) for a title, or None. Different numerals never match."""
    from difflib import SequenceMatcher
    key = norm(title)
    nums = numerals(title)
    best, score = None, 0.0
    for k, p in cands:
        pn = numerals(p["title"])
        if nums and pn and nums != pn:
            continue
        if len(key) >= 8 and len(k) >= 8 and (re.search(re.escape(key) + r"(?!\d)", k) or re.search(re.escape(k) + r"(?!\d)", key)):
            r = 0.9 + 0.1 * min(len(key), len(k)) / max(len(key), len(k))
        else:
            r = SequenceMatcher(None, key, k).ratio()
        if r > score:
            best, score = p, r
    return best if score >= 0.85 else None


def file_info(d):
    """Expensive per-item lookup: audio file + cover, cover cached locally by md5."""
    fn, size, length, thumb = audio_file(d["identifier"])
    return {"fn": fn, "size": size, "length": length, "thumb": thumb}


# fields the page never reads; the page loads list.json (no descriptions) first and desc.json after it
PAGE_UNUSED = {"desc", "subtitle", "bytes", "guess"}


def write_site_split(eps):
    slim = [{k: v for k, v in e.items() if k not in PAGE_UNUSED} for e in eps]
    (OUT / "list.json").write_text(json.dumps(slim, ensure_ascii=False, separators=(",", ":")))
    (OUT / "desc.json").write_text(json.dumps({e["id"]: e["desc"] for e in eps if e.get("desc")},
                                              ensure_ascii=False, separators=(",", ":")))


def main():
    full = "--full" in sys.argv
    OUT.mkdir(exist_ok=True)
    docs = sorted(archive_items(), key=lambda d: d["identifier"])  # fixed order: greedy matching must not depend on the API's
    print("archive items:", len(docs), file=sys.stderr)

    # update mode: reuse audio/cover info for items already harvested completely
    prev = {}
    prev_file = OUT / "episodes.json"
    if not full and prev_file.exists():
        try:
            prev = {e["id"]: e for e in json.loads(prev_file.read_text())}
        except Exception:
            prev = {}
    reuse = {i: e for i, e in prev.items() if e.get("audio")}  # no cover is a valid state; --full re-checks
    todo = [d for d in docs if d["identifier"] not in reuse]
    print(f"mode={'full' if full or not prev else 'update'} reused={len(docs) - len(todo)} fetching={len(todo)}", file=sys.stderr)

    with ThreadPoolExecutor(8) as ex:
        fetched = dict(zip((d["identifier"] for d in todo), ex.map(file_info, todo)))
    firsts = {}
    for d in todo:
        th = fetched[d["identifier"]]["thumb"]
        if th and th[1]:
            firsts.setdefault(th[1], (d["identifier"], th[0]))
    with ThreadPoolExecutor(8) as ex:
        paths = dict(zip(firsts, ex.map(lambda k: cache_image(*firsts[k], k), firsts)))
    print("new covers:", len(firsts), file=sys.stderr)
    info = {}
    for d in docs:
        i = d["identifier"]
        if i in reuse:
            r = reuse[i]
            info[i] = (r["audio"], r["bytes"], r["secs"], r["thumb"])
        else:
            f = fetched[i]
            audio = f"https://archive.org/download/{i}/{urllib.parse.quote(f['fn'])}" if f["fn"] else None
            info[i] = (audio, f["size"], f["length"], paths.get(f["thumb"][1]) if f["thumb"] else None)
    posts = wp_posts()
    print("wp posts:", len(posts), file=sys.stderr)
    by_title = {}
    for p in posts:
        by_title.setdefault(norm(p["title"]), p)

    def title_of(d):
        return d.get("title", "")

    matched_post = {}
    for d in docs:
        p = by_title.get(norm(title_of(d)))
        if p:
            matched_post[d["identifier"]] = p
    used = {p["wpId"] for p in matched_post.values()}
    cands = [(norm(p["title"]), p) for p in posts if p["wpId"] not in used]
    for d in docs:
        if d["identifier"] not in matched_post:
            p = fuzzy_match(title_of(d), [c for c in cands if c[1]["wpId"] not in used])
            if p:
                matched_post[d["identifier"]] = p
                used.add(p["wpId"])

    # pass 3: numbered episodes still unmatched -> look for an unused post in the date window
    # between the neighbouring (reliably dated) episode numbers, sharing a keyword
    STOP = {"der", "die", "das", "und", "mit", "von", "ein", "eine", "im", "in", "zu", "den", "dem", "des", "wr"}

    def words(t):
        t = norm_words(t)
        return {w for w in t.split() if len(w) >= 3 and w not in STOP}

    def real_date(d):
        v = (d.get("date") or "")[:10]
        return v if len(v) == 10 and not v.endswith("-01-01") else None

    reliable = {}
    for d in docs:
        num0 = ep_num(d)
        if num0 is None:
            continue
        p = matched_post.get(d["identifier"])
        dt = p["date"] if p else real_date(d)
        if dt:
            reliable[num0] = dt
    rnums = sorted(reliable)
    slug_posts = {}
    for p in posts:
        sm = re.search(r"/wr0*(\d+)[-/]", p["link"])
        if sm:
            slug_posts.setdefault(int(sm.group(1)), []).append(p)
    approx = {}
    from bisect import bisect_left
    for d in docs:
        i = d["identifier"]
        n = ep_num(d)
        if i in matched_post or n is None:
            continue
        ew = words(re.sub(r"^wr\s*\d+\s*", "", d.get("title", ""), flags=re.I))
        # number in the post slug (wr1052-...) + a shared keyword; posts may be shared with a duplicate upload
        cand = [p for p in slug_posts.get(n, []) if any(a.startswith(b) or b.startswith(a) for a in ew for b in words(p["title"]))]
        if len(cand) == 1:
            matched_post[i] = cand[0]
            used.add(cand[0]["wpId"])
            continue
        k = bisect_left(rnums, n)
        j = k + 1 if k < len(rnums) and rnums[k] == n else k  # first reliable number above n
        lo = reliable[rnums[k - 1]] if k > 0 else None
        hi = reliable[rnums[j]] if j < len(rnums) else None
        if not lo or not hi:
            continue
        best = []
        for p in posts:
            if p["wpId"] in used or not (lo <= p["date"] <= hi):
                continue
            if set(p["cats"]) <= {"Allgemein", "Ankündigungen"}:
                continue
            pw = words(p["title"])
            if any(a.startswith(b) or b.startswith(a) for a in ew for b in pw):
                best.append(p)
        if len(best) == 1:
            matched_post[i] = best[0]
            used.add(best[0]["wpId"])
        else:
            approx[i] = lo  # unknown date: use the previous episode's date, flagged

    # upgrade pass: prefer the numbered episode post (slug "wr067-...") over teaser/announcement posts
    def slug_num(p):
        sm = re.search(r"/wr0*(\d+)[-/]", p["link"])
        return int(sm.group(1)) if sm else None

    owners = {}
    for d in docs:
        p = matched_post.get(d["identifier"])
        if p:
            owners.setdefault(p["wpId"], set()).add(ep_num(d))
    upgraded = 0
    for d in docs:
        i, n = d["identifier"], ep_num(d)
        p = matched_post.get(i)
        if p is None or n is None or slug_num(p) == n:
            continue
        ew = words(re.sub(r"^wr\s*\d+\s*", "", d.get("title", ""), flags=re.I))
        nums = numerals(d.get("title", ""))
        cand = [q for q in slug_posts.get(n, [])
                if owners.get(q["wpId"], {n}) <= {n}  # unclaimed, or claimed only by a same-number duplicate
                and not (nums and numerals(q["title"]) and nums != numerals(q["title"]))
                and any(a.startswith(b) or b.startswith(a) for a in ew for b in words(q["title"]))]
        if len(cand) == 1:
            matched_post[i] = cand[0]
            owners.setdefault(cand[0]["wpId"], set()).add(n)
            upgraded += 1
    used = {p["wpId"] for p in matched_post.values()}
    print("upgraded to numbered post:", upgraded, file=sys.stderr)
    print("matched to wp:", len(matched_post), file=sys.stderr)

    eps = []
    for d in docs:
        audio, size, length, thumb = info[d["identifier"]]
        title = d.get("title", "")
        num = ep_num(d)
        clean = re.sub(r"^\s*(WR\s*\d+|\d{1,4}(?=\s)|\d{4}-\d{2}-\d{2})\s*[:\-–]?\s*", "", title, flags=re.I) or title
        creators = [c.strip() for c in ",".join(as_list(d.get("creator"))).split(",") if c.strip()]
        guests = [c for c in creators if c != "Holger Klein"]
        post = matched_post.get(d["identifier"])
        date = (d.get("date") or d.get("publicdate") or "")[:10]
        if post:
            date = post["date"] or date
        elif d["identifier"] in approx:
            date = approx[d["identifier"]]
        e = {
            "id": d["identifier"], "num": num, "title": clean, "date": date,
            "guests": guests, "series": merge_series((post or {}).get("cats", [])),
            "subtitle": d.get("subtitle", ""),
            "desc": strip_html("\n".join(as_list(d.get("description")))),
            "audio": audio,
            "bytes": size, "secs": length,
            "thumb": thumb,
            "wp": (post or {}).get("link"),
        }
        if not post and d["identifier"] in approx:
            e["approx"] = True
        if d["identifier"] in MANUAL:
            e.update(MANUAL[d["identifier"]])
            e.pop("approx", None)
        eps.append(e)
    # collapse duplicate uploads: same number + agreeing title (or same wrint.de post) + similar length
    from difflib import SequenceMatcher

    def same_episode(a, b):
        if a["num"] is None or a["num"] != b["num"]:
            return False
        if a["secs"] and b["secs"] and abs(a["secs"] - b["secs"]) / max(a["secs"], b["secs"]) > 0.2:
            return False
        if a["wp"] and a["wp"] == b["wp"]:
            return True
        na, nb = norm(a["title"]), norm(b["title"])
        if len(na) >= 6 and len(nb) >= 6 and (na in nb or nb in na):
            return True
        return SequenceMatcher(None, na, nb).ratio() >= 0.8

    groups = {}
    for e in eps:
        groups.setdefault(e["num"], []).append(e) if e["num"] is not None else None
    parent = {e["id"]: e["id"] for e in eps}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for items in groups.values():
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                if same_episode(a, b):
                    parent[find(a["id"])] = find(b["id"])
    clusters = {}
    for e in eps:
        clusters.setdefault(find(e["id"]), []).append(e)
    merged = []
    for items in clusters.values():
        if len(items) == 1:
            merged.append(items[0])
            continue
        items.sort(key=lambda e: (bool(e["audio"]), bool(e["thumb"]), bool(e["wp"]), e["bytes"] or 0, e["id"]), reverse=True)  # id: deterministic on ties
        rep, others = items[0], items[1:]
        for o in others:
            rep["guests"] = rep["guests"] + [g for g in o["guests"] if g not in rep["guests"]]
            rep["series"] = rep["series"] + [x for x in o["series"] if x not in rep["series"]]
            if len(o["desc"]) > len(rep["desc"]):
                rep["desc"] = o["desc"]
            rep["wp"] = rep["wp"] or o["wp"]
        rep["alt"] = [{"id": o["id"], "audio": o["audio"], "bytes": o["bytes"], "secs": o["secs"]} for o in others]
        merged.append(rep)
    print(f"collapsed duplicates: {len(eps)} -> {len(merged)}", file=sys.stderr)
    eps = merged

    # series vs tags: the wrint.de categories mix shows ("Flaschen") with topics ("Wein", "Astronomie").
    # A show is whatever a distinct cover artwork stands for; every other category becomes a tag.
    NOISE = {"Podcast", "Podcast_Alles_Kurzfeed", "Allgemein", "Ankündigungen"}
    TITLE_RULES = [(re.compile(r"^(b\s+)?ortsgespr"), "Ortsgespräche"),
                   (re.compile(r"^(b\s+)?fer(n)?gespr"), "Ferngespräche"),
                   (re.compile(r"^flaschen\b"), "Flaschen"),
                   (re.compile(r"^holger ruft an\b"), "Holger ruft an"),
                   (re.compile(r"wrintheit"), "Wrintheit")]

    def cats_of(e):
        return merge_series([x for x in e["series"] if x not in NOISE])

    by_cover = {}
    for e in eps:
        if e["thumb"]:
            by_cover.setdefault(e["thumb"], []).append(e)
    cover_show = {}
    for t, items in by_cover.items():
        c = Counter(x for e in items for x in cats_of(e))
        top = c.most_common(2)
        # a cover names a show if one category covers >=90% of its (>=3) episodes, without a tie
        if len(items) >= 3 and top and top[0][1] / len(items) >= 0.9 and (len(top) == 1 or top[1][1] < top[0][1]):
            cover_show[t] = top[0][0]
    shows = set(cover_show.values())

    def first_pass(e):
        if e["thumb"] in cover_show:
            return cover_show[e["thumb"]]
        c = [x for x in cats_of(e) if x in shows]
        return c[0] if len(c) == 1 else None

    resolved = {e["id"]: first_pass(e) for e in eps}
    size = Counter(v for v in resolved.values() if v)
    guest_seen = {}
    for e in eps:
        if resolved[e["id"]]:
            for g in e["guests"]:
                guest_seen.setdefault(g, Counter())[resolved[e["id"]]] += 1
    by_guest = {g: c.most_common(1)[0][0] for g, c in guest_seen.items()
                if sum(c.values()) >= 5 and c.most_common(1)[0][1] / sum(c.values()) >= 0.9}
    guessed = 0
    for e in eps:
        show = resolved[e["id"]]
        if not show:
            c = [x for x in cats_of(e) if x in shows]
            if c:  # several shows among the categories: the guest decides, else the most specific (smallest) show
                show = next((by_guest[g] for g in e["guests"] if by_guest.get(g) in c), None) or min(c, key=lambda x: size[x])
            else:
                t = norm_words(e["title"])
                show = (next((name for rx, name in TITLE_RULES if rx.search(t)), None)
                        or next((by_guest[g] for g in e["guests"] if g in by_guest), None))
                if show:
                    e["guess"] = True
                    guessed += 1
        e["tags"] = [x for x in cats_of(e) if x != show]
        e["series"] = [show] if show else []
        if e["id"] in MANUAL and "series" in MANUAL[e["id"]]:  # hand-set series win over the classification
            e["series"] = list(MANUAL[e["id"]]["series"])
    print(f"shows from covers: {len(shows)} | cover-less/ambiguous resolved by rule or guest: {guessed} | "
          f"no show: {sum(1 for e in eps if not e['series'])}", file=sys.stderr)

    keep = {e["thumb"] for e in eps if e["thumb"]}
    for f in IMG.glob("*.jpg"):
        if f"img/{f.name}" not in keep:
            f.unlink()
    eps.sort(key=lambda e: (e["date"], e["num"] or 0, e["id"]), reverse=True)
    (OUT / "episodes.json").write_text(json.dumps(eps, ensure_ascii=False, separators=(",", ":")))
    write_site_split(eps)

    # gap report
    nums = {e["num"] for e in eps if e["num"] is not None}
    missing = sorted(set(range(min(nums), max(nums) + 1)) - nums)
    wp_only = [p for p in posts if p["wpId"] not in used]
    # when this scan ran (shown in the page footer); written on every run, even if nothing else changed
    (OUT / "meta.json").write_text(json.dumps({"scannedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                               "episodes": len(eps), "mode": "full" if full else "update"}, indent=1))
    (OUT / "gaps.json").write_text(json.dumps({"missingNumbers": missing, "wpOnly": wp_only}, ensure_ascii=False, indent=1))
    print(f"episodes={len(eps)} noAudio={sum(1 for e in eps if not e['audio'])} "
          f"withWP={sum(1 for e in eps if e['wp'])} missingNums={len(missing)} wpOnly={len(wp_only)}", file=sys.stderr)


if __name__ == "__main__":
    main()
