#!/usr/bin/env python3
"""Digest the latest GDELT GKG batch into the Gazelle map-stories contract (schemaVersion 1).

Stdlib-only (no pip deps). GKG gives geolocation + tone + themes + domain + URL but NO article
titles, so real headlines are resolved by fetching each article's og:title / <title> (GDELT's
DOC 2.0 API has no by-URL lookup, so a literal GKG⋈DOC join isn't possible — see pipeline/README.md).

Usage:
    python3 pipeline/digest.py --out _site/map-stories.v1.json
    python3 pipeline/digest.py --out /tmp/test.json --limit 25 --no-titles   # fast local test
"""
import argparse
import csv
import hashlib
import html
import io
import json
import os
import re
import sys
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen

GKG_LASTUPDATE = "http://data.gdeltproject.org/gdeltv2/lastupdate.txt"
ATTRIBUTION = "Data: The GDELT Project — https://www.gdeltproject.org/"
MAX_STORIES = 500
WINDOW_MINUTES = 15            # each GKG batch covers ~15 minutes of news
UA = "Mozilla/5.0 (compatible; GazelleBot/1.0; +https://github.com/)"

# GKG 2.0 columns (0-based). NOTE: verify against the GKG 2.0 codebook if a field looks wrong.
C_DATE, C_DOMAIN, C_URL, C_THEMES, C_LOCS, C_TONE, C_IMG = 1, 3, 4, 8, 10, 15, 18

_HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(_HERE, "fips_to_iso.json"), encoding="utf-8") as _f:
    FIPS_TO_ISO = json.load(_f)

try:
    csv.field_size_limit(sys.maxsize)          # GKG rows have huge fields (themes, GCAM)
except OverflowError:
    csv.field_size_limit(2 ** 31 - 1)


def http_get(url, timeout=30, limit=None):
    req = Request(url, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
    with urlopen(req, timeout=timeout) as resp:
        return resp.read(limit) if limit else resp.read()


def latest_gkg_url():
    text = http_get(GKG_LASTUPDATE, timeout=30).decode("utf-8", "replace")
    for line in text.splitlines():
        parts = line.split()
        if parts and parts[-1].endswith(".gkg.csv.zip"):
            return parts[-1]
    raise RuntimeError("no .gkg.csv.zip URL in lastupdate.txt")


def recent_gkg_urls(batches):
    """The latest GKG batch URL plus the preceding ones (15-min steps), newest first.
    GDELT batches are stamped at :00/:15/:30/:45, so `batches=4` covers a full hour."""
    latest = latest_gkg_url()
    base = latest.rsplit("/", 1)[0]
    stamp = re.search(r"(\d{14})\.gkg\.csv\.zip", latest).group(1)
    newest = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    return [
        "%s/%s.gkg.csv.zip" % (base, (newest - timedelta(minutes=15 * i)).strftime("%Y%m%d%H%M%S"))
        for i in range(max(1, batches))
    ]


def primary_location(field):
    """First V2Locations entry with a usable lat/lng. Format: Type#Name#FIPS#ADM1#ADM2#Lat#Lng#..."""
    for loc in field.split(";"):
        p = loc.split("#")
        if len(p) < 7:
            continue
        try:
            lat, lng = float(p[5]), float(p[6])
        except ValueError:
            continue
        if lat == 0.0 and lng == 0.0:          # GDELT uses 0,0 for unknown — skip
            continue
        kind = int(p[0]) if (p[0].isdigit() and 1 <= int(p[0]) <= 5) else 4
        return {"type": kind, "name": p[1], "fips": p[2], "adm1": (p[3] or None), "lat": lat, "lng": lng}
    return None


def to_iso8601(yyyymmddhhmmss):
    dt = datetime.strptime(yyyymmddhhmmss, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


_OG_RE = re.compile(rb'<meta[^>]+(?:property|name)=["\'](?:og:title|twitter:title)["\'][^>]+content=["\']([^"\']+)', re.I)
_TITLE_RE = re.compile(rb"<title[^>]*>(.*?)</title>", re.I | re.S)


def fetch_title(url):
    """Best-effort real headline from og:title / <title>. Returns None on any failure."""
    try:
        raw = http_get(url, timeout=6, limit=80000)
    except Exception:
        return None
    m = _OG_RE.search(raw) or _TITLE_RE.search(raw)
    if not m:
        return None
    text = html.unescape(m.group(1).decode("utf-8", "replace"))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:200] or None


def parse_gkg(raw_csv):
    reader = csv.reader(io.StringIO(raw_csv), delimiter="\t", quoting=csv.QUOTE_NONE)
    seen, stories = set(), []
    for row in reader:
        if len(row) <= C_IMG:
            continue
        url = row[C_URL].strip()
        if not url or url in seen:
            continue
        loc = primary_location(row[C_LOCS])
        if not loc:
            continue
        try:
            published = to_iso8601(row[C_DATE])
        except ValueError:
            continue
        seen.add(url)
        try:
            tone = round(float(row[C_TONE].split(",")[0]), 2)
        except (ValueError, IndexError):
            tone = None
        themes = []
        for t in row[C_THEMES].split(";"):
            name = t.split(",")[0].strip()
            if name and name not in themes:
                themes.append(name)
            if len(themes) >= 6:
                break
        domain = row[C_DOMAIN].strip()
        stories.append({
            "id": hashlib.sha1(url.encode("utf-8")).hexdigest()[:10],
            "title": loc["name"] or domain,          # provisional — replaced by the real <title> below
            "url": url,
            "domain": domain,
            "sourceCountry": None,
            "language": None,
            "imageURL": (row[C_IMG].strip() or None),
            "publishedAt": published,
            "latitude": loc["lat"],
            "longitude": loc["lng"],
            "locationName": loc["name"],
            "locationType": loc["type"],
            "countryCode": FIPS_TO_ISO.get(loc["fips"]),
            "adm1Code": loc["adm1"],
            "tone": tone,
            "themes": themes,
            "mentionCount": None,
        })
    return stories


def country_intensity(stories):
    agg = defaultdict(lambda: {"count": 0, "tone_sum": 0.0, "tone_n": 0})
    for s in stories:
        cc = s["countryCode"]
        if not cc:
            continue
        a = agg[cc]
        a["count"] += 1
        if s["tone"] is not None:
            a["tone_sum"] += s["tone"]
            a["tone_n"] += 1
    max_count = max((a["count"] for a in agg.values()), default=1)
    return [
        {
            "countryCode": cc,
            "countryName": None,
            "storyCount": a["count"],
            "avgTone": round(a["tone_sum"] / a["tone_n"], 2) if a["tone_n"] else None,
            "intensity": round(a["count"] / max_count, 3),
        }
        for cc, a in sorted(agg.items())
    ]


def build(limit=None, with_titles=True, batches=1):
    # Aggregate the last `batches` 15-min GKG batches into one window, deduped by URL (newest wins).
    seen, stories = set(), []
    for url in recent_gkg_urls(batches):
        try:
            zf = zipfile.ZipFile(io.BytesIO(http_get(url, timeout=120)))
            raw_csv = zf.read(zf.namelist()[0]).decode("utf-8", "replace")
        except Exception as exc:
            sys.stderr.write("skip batch %s: %s\n" % (url, exc))
            continue
        for s in parse_gkg(raw_csv):
            if s["url"] in seen:
                continue
            seen.add(s["url"])
            stories.append(s)
    stories.sort(key=lambda s: s["publishedAt"], reverse=True)
    stories = stories[: (limit or MAX_STORIES)]
    if with_titles and stories:
        with ThreadPoolExecutor(max_workers=24) as ex:
            titles = list(ex.map(fetch_title, [s["url"] for s in stories]))
        for s, t in zip(stories, titles):
            if t:
                s["title"] = t
    return {
        "schemaVersion": 1,
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "windowMinutes": WINDOW_MINUTES * max(1, batches),
        "attribution": ATTRIBUTION,
        "stories": stories,
        "countryIntensity": country_intensity(stories),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--batches", type=int, default=1,
                    help="number of trailing 15-min GKG batches to aggregate (4 = a full hour)")
    ap.add_argument("--limit", type=int, default=None, help="cap stories (for testing)")
    ap.add_argument("--no-titles", action="store_true", help="skip <title> fetching (fast test)")
    args = ap.parse_args()

    feed = build(limit=args.limit, with_titles=not args.no_titles, batches=args.batches)
    out_dir = os.path.dirname(os.path.abspath(args.out))
    os.makedirs(out_dir, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(feed, f, ensure_ascii=False)
    titled = sum(1 for s in feed["stories"] if s["title"] != (s["locationName"] or s["domain"]))
    print("wrote %s — %d stories (%d with fetched titles), %d countries"
          % (args.out, len(feed["stories"]), titled, len(feed["countryIntensity"])))


if __name__ == "__main__":
    main()
