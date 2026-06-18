# gazelle-feed

Hourly GDELT → JSON data feed for the **Gazelle** iOS app's Map. A scheduled GitHub Action digests
live GDELT GKG data into the app's versioned contract (`MapStoryFeedDTO`, `schemaVersion: 1`) and
publishes it to GitHub Pages. No server, no database, no secrets.

This repo is intentionally **public** so GitHub Pages (free on public repos) can host the feed; the
app itself lives in a separate private repo and only *reads* this URL.

```
GitHub Actions (hourly cron)
  └─ digest.py:  last 4 GKG batches (≈60 min) ─▶ normalize ─▶ map-stories.v1.json
        └─ actions/deploy-pages ─▶ https://kanekenny0.github.io/gazelle-feed/map-stories.v1.json
                                         └─ the Gazelle app fetches this (local-first: cache + bg refresh)
```

## What `digest.py` does
1. Resolves the latest GKG batch from `lastupdate.txt` plus the 3 preceding 15-min batches (`--batches 4` = a full hour).
2. Parses each row: primary geolocation (lat/lng + `LocationType` 1–5), tone, themes, domain, URL, publish time, image.
3. Maps GKG's **FIPS 10-4** country code → **ISO 3166-1 alpha-2** via `fips_to_iso.json`.
4. De-dups by URL across batches, sorts by recency, caps at **≤500** stories.
5. Resolves a **real headline** per story from its `og:title` / `<title>` (concurrency-limited, domain/location fallback).
6. Emits the contract JSON: `schemaVersion`, `generatedAt`, `windowMinutes`, `attribution`, `stories[]`, `countryIntensity[]`.

> **Why titles are fetched, not "DOC-joined":** GKG has geolocation but no titles; GDELT's DOC 2.0 API is a
> *search* endpoint with no by-URL lookup, so a literal GKG⋈DOC-by-URL join isn't possible. Fetching each
> article's `og:title`/`<title>` is the reliable real-headline path. (Optional future enrichment: a DOC 2.0
> `artlist` pass can add `sourceCountry`/`language`, which GKG lacks — see the TODO in `digest.py`.)

## One-time setup
1. **Settings → Pages → Source: GitHub Actions**.
2. Push this repo. The workflow runs hourly and on-demand (Actions tab → *Run workflow*).
3. After the first successful run the feed is live at
   `https://kanekenny0.github.io/gazelle-feed/map-stories.v1.json`.
4. Point the app at it — in the Gazelle app's `AppDependencies.swift`, the map slice uses
   `URLSessionHTTPClient()` + that URL.

## Local testing
```bash
python3 digest.py --out /tmp/feed.json --no-titles --limit 25   # fast parse check
python3 digest.py --out /tmp/feed.json --batches 4              # full hour + real titles
```

## FIPS→ISO table
`fips_to_iso.json` was derived from the Natural Earth 110m dataset the app bundles
(`Gazelle/web/countries.js`, which carries both `FIPS_10_` and `ISO_A2`). Countries absent from the
110m set (small states/territories) resolve to a `null` `countryCode` — harmless for v1.

## Costs & caveats
- **Free** (public repo → unlimited Actions minutes + free Pages).
- Cron is best-effort (can be delayed) and public-repo schedules **auto-disable after 60 days of repo inactivity**.
- The job **won't publish an empty feed**: if GDELT returns nothing the sanity step fails and the last good feed stays live.
- GKG column indices and the FIPS table are GDELT-versioned — re-verify against the GKG 2.0 codebook if a field looks wrong.

## Data attribution
News data: **The GDELT Project** — https://www.gdeltproject.org/ (the attribution string travels inside every feed payload).
