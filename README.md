# quake-watch

Self-hosted earthquake and tsunami alert watcher that you run on your own Linux machine or VM.
Each person runs and configures their own copy. There are no subscribers and no central server.
It is designed so that a personal AI assistant can install it, keep it healthy, and get woken
by a webhook only when an event matches the owner's own rules.

> **Status:** specification only. No code yet. This README is the build spec.
>
> **Not an official warning system.** Earthquakes cannot be predicted. Always follow your national
> warning agency. Data sources below give no delivery guarantee.

## Design goals

- **No AI at runtime.** The watcher is a plain script. It makes zero LLM calls and costs no AI quota.
  An assistant is only involved after a webhook fires.
- **Fast sources alert, slow sources verify.** Push feeds (WebSocket) trigger alerts within seconds.
  Official catalogues (USGS, national agencies) confirm, correct or retract them later.
- **1-second internal tick.** Each poller still respects its own source's rate limit and update cadence;
  never hit a rate-limited API every second.
- **Your rules, your copy.** Alert rules live in a local config file.
- **30 days of history** in local SQLite, pruned automatically.
- **No secrets or personal data in the repo.** Webhook secrets come from environment variables.

## Data sources

| Source | Type | Role | Notes |
| --- | --- | --- | --- |
| EMSC SeismicPortal `wss://www.seismicportal.eu/standing_order/websocket` | WebSocket push | Fast, global | Near real-time. CC BY 4.0, attribute EMSC. |
| P2P地震情報 `wss://api.p2pquake.net/v2/ws` | WebSocket push | Fast, Japan (JMA relay incl. Earthquake Early Warning, tsunami) | Free, no registration. Max 2 WS connections per IP. REST: `/history` 60 req/min, `/jma` 10 req/min. Spec says no guarantee and not recommended as a sole warning system. |
| USGS GeoJSON feeds `https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php` | Poll (feeds update ~1/min) | Verification, global | Non-US events are published ~20 min after origin on average (USGS's own figure). |
| USGS FDSN `https://earthquake.usgs.gov/fdsnws/event/1/` | Query API | Backfill / verification | Public domain. |
| GeoNet NZ `https://api.geonet.org.nz/` | Poll + CAP feed | Verification, New Zealand | CC BY 3.0 NZ. |
| Geoscience Australia WFS (`earthquakes.ga.gov.au/geoserver/earthquakes/wfs?service=WFS&request=GetFeature&typeNames=earthquakes:earthquakes_seven_days&outputFormat=application/json`) | Poll | Verification, Australia | Undocumented endpoint. Filter out placeholder rows dated 2100. |
| PTWC Atom/CAP feeds | Poll | Official tsunami bulletins, Pacific/Indian Ocean | |
| BoM state warning RSS (e.g. `IDZ00054.warnings_nsw.xml`) | Poll, **opt-in** | Official Australian tsunami warnings | Personal, non-commercial use only, with attribution. |

Not used: USGS ShakeAlert (requires a licence). Australia currently has no earthquake early warning system.
Other candidate push relays (e.g. Wolfx, CWA Taiwan, BMKG Indonesia, GFZ GEOFON) may be added as optional sources
once their terms and latency are verified.

## Architecture

Single Python 3.11+ asyncio process, minimal dependencies (`websockets` or `aiohttp`, stdlib `sqlite3`).

```
WebSocket sources ─┐
                   ├─► normalise ─► dedupe/merge ─► rule match ─► webhook (HMAC) 
Pollers (1s tick) ─┘                     │
                                         └─► SQLite (30-day retention) ─► local HTTP API
```

### Event model

`source, source_id, origin_time (UTC), lat, lon, depth_km, magnitude, mag_type, region,
status (preliminary|reviewed|deleted), verified (bool), updated_at, raw`

### Dedupe and verification

- Merge records from different sources when origin time is within ±60 s, distance ≤ 100 km and magnitudes are close.
- Keep every per-source record under one merged event.
- Mark `verified` once USGS or the responsible official agency (GA, GeoNet, JMA) confirms.
- Send an **update** alert when magnitude or location changes materially, and a **retraction** if the event is deleted.

### Config (`config.example.yaml`)

```yaml
rules:
  - name: near-home            # use a generic example location in the repo
    region: { type: circle, lat: -33.87, lon: 151.21, radius_km: 300 }
    min_magnitude: 4.0
    max_depth_km: 70
    sources: [emsc, usgs, ga]
    require_verified: false
  - name: big-pacific
    region: { type: bbox, min_lat: -60, max_lat: 60, min_lon: 100, max_lon: -70 }
    min_magnitude: 7.0
  - name: tsunami
    type: tsunami_bulletin
    sources: [ptwc]            # add bom only if you accept its personal-use terms
quiet_hours: null              # optional, e.g. "23:00-07:00" (still alerts on tsunami bulletins)
webhooks:
  - url: http://127.0.0.1:9000/hook
    secret_env: QUAKE_WATCH_WEBHOOK_SECRET
```

Regions: circle, bbox, or polygon. Longitude ranges may cross the antimeridian.

### Outputs

- **Webhook:** `POST` JSON (`kind: new|update|retraction|tsunami`, merged event, matched rule names,
  per-source records). Header `X-Quake-Watch-Signature: sha256=<hex HMAC of body>`. Retries with backoff.
- **Local HTTP (127.0.0.1 only):**
  - `GET /api/events?since=<ISO8601>&min_mag=<float>`
  - `GET /api/health` → per-source connection state, last message time, lag.
- **CLI:** `quake-watch run`, `quake-watch check-config`, `quake-watch test-alert` (sends a synthetic matching event).

### Reliability

- WebSocket reconnect with exponential backoff and jitter.
- Conditional requests / ETags where supported; a User-Agent naming this repo (no personal info).
- WAL-mode SQLite; daily prune of rows older than 30 days.
- Logs to stdout and a rotating file. Low CPU when idle.

## Install (target)

```bash
git clone https://github.com/zhi-ai-lab/quake-watch && cd quake-watch
python3 -m venv .venv && . .venv/bin/activate && pip install .
cp config.example.yaml config.yaml   # edit your rules
export QUAKE_WATCH_WEBHOOK_SECRET=...   # never commit this
quake-watch check-config && quake-watch test-alert
quake-watch run
```

Run it as a service with `deploy/quake-watch.service` (systemd), or `scripts/run-forever.sh` where systemd is unavailable.

## For AI assistants

`AGENTS.md` (to be written) will cover: installing, editing rules from the owner's plain-language request,
checking `/api/health`, verifying webhook signatures, and how to word an alert to the owner
(magnitude, place, depth, local time, verified or preliminary, link to the official page).

## Repository layout (target)

```
quake_watch/        sources/, model.py, merge.py, rules.py, store.py, webhook.py, api.py, cli.py
tests/              parser fixtures, merge, rules, retention, HMAC
deploy/             quake-watch.service
scripts/            run-forever.sh
config.example.yaml
AGENTS.md
.github/workflows/  ruff + pytest + gitleaks
```

## Licence and attribution

Code: MIT. Data belongs to each provider; keep their attribution (EMSC CC BY 4.0, GeoNet CC BY 3.0 NZ,
USGS public domain, P2P地震情報 / JMA, Geoscience Australia, BoM personal-use terms).
