#!/usr/bin/env python3
"""Generate podcast RSS feeds from site/data/episodes.json -> site/feeds/.

One feed per show/series (full history; topic tags are not feeds, they go into <category>) plus feeds/alle.xml (newest 200 of everything),
and feeds/index.json mapping rubrik -> feed file for the web UI.

Usage: feeds.py [--base https://<owner>.github.io/<repo>]   (or env SITE_URL)

The base URL is only needed for the feed's own address (atom:link rel=self) and
for the cover images; without it those are left out / use archive.org.
"""
import argparse, collections, email.utils, html, json, os, re, sys, unicodedata, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent
SITE = ROOT / "site"
OUT = SITE / "feeds"
COVERS = SITE / "data" / "feed-covers.json"
NOISE = {"Podcast", "Podcast_Alles_Kurzfeed", "Allgemein", "Ankündigungen"}
AUTHOR = "Holger Klein"
UA = {"User-Agent": "wrint-archive-feeds/0.1"}
ALL_LIMIT = 200
MIME = {"mp3": "audio/mpeg", "oga": "audio/ogg", "ogg": "audio/ogg", "opus": "audio/ogg", "m4a": "audio/mp4", "flac": "audio/flac"}


def slug(s):
    s = unicodedata.normalize("NFKD", s.replace("ß", "ss")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "feed"


_bad = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
def x(s):  # escape for XML text/attributes
    return html.escape(_bad.sub("", s or ""), quote=True)
def cdata(s):
    return "<![CDATA[" + _bad.sub("", s or "").replace("]]>", "]]]]><![CDATA[>") + "]]>"


def img_of(e):
    return e.get("img") or e.get("thumb")


def cover_for(rubrik, eps, cache):
    """Original (large) cover of the rubrik's most used image, looked up once on archive.org."""
    if rubrik in cache:
        return cache[rubrik]
    use = collections.Counter(img_of(e) for e in eps if img_of(e))
    url = None
    for rel, _ in use.most_common(3):
        key = Path(rel).stem  # first 12 hex chars of the md5
        ep = next(e for e in eps if img_of(e) == rel)
        try:
            req = urllib.request.Request(f"https://archive.org/metadata/{ep['id']}", headers=UA)
            with urllib.request.urlopen(req, timeout=60) as r:
                files = json.load(r).get("files", [])
        except Exception as ex:
            print("cover lookup failed", rubrik, ex, file=sys.stderr)
            continue
        for f in files:
            if f.get("format") in ("JPEG", "PNG") and (f.get("md5") or "").startswith(key):
                url = f"https://archive.org/download/{ep['id']}/{urllib.parse.quote(f['name'])}"
                break
        if url:
            break
    cache[rubrik] = url
    return url


def item_xml(e):
    sr = [s for s in e["series"] if s not in NOISE]
    parts = []
    if e.get("subtitle"):
        parts.append(f"<p><strong>{html.escape(e['subtitle'])}</strong></p>")
    if e.get("desc"):
        parts += [f"<p>{html.escape(p).replace(chr(10), '<br>')}</p>" for p in re.split(r"\n{2,}", e["desc"])]
    if e["guests"]:
        parts.append(f"<p>Mit: {html.escape(', '.join(e['guests']))}</p>")
    link = e.get("wp") or f"https://archive.org/details/{e['id']}"
    parts.append(f'<p><a href="{x(link)}">Zur Folge</a></p>')
    desc = "".join(parts)
    d = datetime.strptime(e["date"], "%Y-%m-%d").replace(hour=12, tzinfo=timezone.utc)
    d = datetime.fromtimestamp(d.timestamp() + (e.get("num") or 0) % 3600, timezone.utc)  # keeps same-day episodes in number order
    ext = e["audio"].rsplit(".", 1)[-1].lower()
    title = (f"WR{e['num']} " if e.get("num") is not None else "") + e["title"]
    o = ["<item>", f"<title>{x(title)}</title>", f"<link>{x(link)}</link>",
         f'<guid isPermaLink="false">{x(e["id"])}</guid>',
         f"<pubDate>{email.utils.format_datetime(d)}</pubDate>",
         f"<description>{cdata(desc)}</description>",
         f'<enclosure url="{x(e["audio"])}" length="{e.get("bytes") or 0}" type="{MIME.get(ext, "audio/mpeg")}"/>',
         f"<itunes:author>{x(AUTHOR)}</itunes:author>", "<itunes:explicit>false</itunes:explicit>"]
    if e.get("secs"):
        o.append(f"<itunes:duration>{int(e['secs'])}</itunes:duration>")
    if e.get("num") is not None:
        o.append(f"<itunes:episode>{e['num']}</itunes:episode>")
    for c in sr[:1] + [t for t in e.get("tags", []) if t not in NOISE]:  # the show first, then its topic tags
        o.append(f"<category>{x(c)}</category>")
    o.append("</item>")
    return "\n".join(o)


def feed_xml(title, desc, eps, cover, base, fname):
    now = email.utils.format_datetime(datetime.now(timezone.utc))
    o = ['<?xml version="1.0" encoding="UTF-8"?>',
         '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:atom="http://www.w3.org/2005/Atom">',
         "<channel>", f"<title>{x(title)}</title>",
         f"<link>{x(base + '/' if base else 'https://wrint.de/')}</link>",
         f"<description>{cdata(desc)}</description>", "<language>de</language>",
         "<copyright>CC BY-NC-SA 3.0 DE</copyright>", f"<lastBuildDate>{now}</lastBuildDate>",
         "<generator>wrint-archive feeds.py</generator>"]
    if base:
        o.append(f'<atom:link href="{x(base)}/feeds/{x(fname)}" rel="self" type="application/rss+xml"/>')
    o += [f"<itunes:author>{x(AUTHOR)}</itunes:author>", "<itunes:type>episodic</itunes:type>",
          "<itunes:explicit>false</itunes:explicit>", '<itunes:category text="Society &amp; Culture"/>']
    if cover:
        o += [f'<itunes:image href="{x(cover)}"/>', f"<image><url>{x(cover)}</url><title>{x(title)}</title><link>{x(base or 'https://wrint.de/')}</link></image>"]
    o += [item_xml(e) for e in eps]
    o += ["</channel>", "</rss>"]
    return "\n".join(o) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.environ.get("SITE_URL", ""))
    base = ap.parse_args().base.rstrip("/")
    eps = [e for e in json.load(open(SITE / "data" / "episodes.json")) if e.get("audio")]
    cache = json.load(open(COVERS)) if COVERS.exists() else {}
    by = collections.defaultdict(list)
    for e in eps:
        for s in e["series"]:
            if s not in NOISE:
                by[s].append(e)
    cache = {k: v for k, v in cache.items() if k in by or k == "*"}  # forget covers of rubriks that no longer exist
    OUT.mkdir(exist_ok=True)
    for f in OUT.glob("*.xml"):
        f.unlink()
    index = {}
    tail = "Inoffizielles Archiv nach archive.org, ohne Verbindung zu WRINT. Inhalte unter CC BY-NC-SA 3.0 DE."
    for rubrik, items in by.items():
        fn = slug(rubrik) + ".xml"
        items.sort(key=lambda e: (e["date"], e.get("num") or 0), reverse=True)
        cover = cover_for(rubrik, items, cache)
        (OUT / fn).write_text(feed_xml(f"WRINT {rubrik} (inoffiziell)", f"Alle Folgen der Rubrik {rubrik} von Holger Kleins WRINT. {tail}", items, cover, base, fn))
        index[rubrik] = {"file": "feeds/" + fn, "count": len(items)}
    newest = sorted(eps, key=lambda e: (e["date"], e.get("num") or 0), reverse=True)[:ALL_LIMIT]
    (OUT / "alle.xml").write_text(feed_xml("WRINT Archiv (inoffiziell)", f"Die neuesten {ALL_LIMIT} Folgen von Holger Kleins WRINT. {tail}", newest, cover_for("*", newest, cache), base, "alle.xml"))
    index["*"] = {"file": "feeds/alle.xml", "count": len(newest)}
    (OUT / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1))
    COVERS.write_text(json.dumps(cache, ensure_ascii=False, indent=1))
    print(len(index) - 1, "rubrik feeds +", "alle.xml")


if __name__ == "__main__":
    main()
