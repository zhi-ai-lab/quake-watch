# quake-watch

Self-hosted earthquake and tsunami alert watcher that you run on your own Linux machine or VM.
Each person runs and configures their own copy. There are no subscribers and no central server.
It is designed so that a personal AI assistant can install it, keep it healthy, and get woken
by a webhook only when an event matches the owner's own rules.

> **Status:** implemented (v0.1.0, 2026-12-19). All sources below are wired
> up; see "Verified live" and "Limitations" for what was actually observed.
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

No free source gives second-level alerts worldwide. The fastest free global catalogues publish about
3–6 minutes after origin. Second-level data exists only for regional early warning (Japan, China) via
unofficial relays. Latencies below were measured on 18–19 Dec 2026 from small samples (one ~17-minute
WebSocket session plus catalogue history); the running watcher should log each source's first-arrival
time for about a week before priorities are fixed.

| Source | Type | Role | Measured latency (origin → available) | Limits / terms |
| --- | --- | --- | --- | --- |
| P2P地震情報 `wss://api.p2pquake.net/v2/ws` | WebSocket push | Primary, Japan (JMA relay: EEW, quake info, tsunami) | EEW ~29 s (1 case, M7.1 Kuril); JMA quake info ~3 min; relay adds ~1 s | Max 2 WS per IP; REST `/history` 60/min, `/jma` 10/min. Free, commercial OK. Unofficial, no guarantee, no redundant servers. |
| Wolfx `all_eew` WebSocket | WebSocket push | Backup for Japan; China (CENC quake info + EEW) | JMA reports same second as P2P; CENC domestic median ~5.7 min, overseas large quakes 20–30 min | Unofficial. Commercial use OK, but redistributing JMA EEW as a standalone feed needs permission. No Taiwan feed currently. |
| GFZ GEOFON FDSN/RSS | Poll every 60 s | Fast global | Median ~6.0 min (40 events M≥4.5) | Official FAQ: at most 1 query/min, faster polling can get the IP blocked. CC BY 4.0. |
| Geoscience Australia WFS (`earthquakes.ga.gov.au/geoserver/earthquakes/wfs?service=WFS&request=GetFeature&typeNames=earthquakes:earthquakes_seven_days&outputFormat=application/json`) | Poll every 60 s | Fast global + Australia | Median ~5.2 min (37 events M≥4.5), but one M5.0 was still missing after 20 min | Undocumented endpoint; filter placeholder rows dated 2100. Rate limit unknown. |
| EMSC SeismicPortal `wss://www.seismicportal.eu/standing_order/websocket` | WebSocket push | Global supplement | Push arrives 2–3 s after EMSC's update, but events were created 8.5–22 min after origin | Also pushes updates to old events (filter by origin time). CC BY 4.0. |
| GeoNet NZ `https://api.geonet.org.nz/` | Poll every 60 s | New Zealand | Automatic solutions ~1–3 min | Filter `quality=deleted`. CC BY 3.0 NZ. |
| Taiwan CWA open data | Poll every 60 s, optional | Taiwan | Reports 2.4–9.3 min | Needs a free authorisation key (env var). |
| USGS GeoJSON feeds / FDSN `https://earthquake.usgs.gov/fdsnws/event/1/` | Poll every 60 s | Verification only | Median ~20.3 min outside the US (matches USGS's own figure) | Public domain. |
| PTWC / NTWC Atom/CAP | Poll every 60 s | Official tsunami bulletins | ~11–14 min | Relay bulletin conclusions only. |
| BoM / JATWC state warning RSS (e.g. `IDZ00054.warnings_nsw.xml`) | Poll every 2–5 min, **opt-in** | Official Australian tsunami warnings | ~12 min (1 sample) | Personal, non-commercial use only, with attribution. |

Not used: USGS ShakeAlert (licence required); Indonesia BMKG (old endpoint dead, new JSON lacks publish
time, 60 req/min/IP); Philippines PHIVOLCS (no API). Australia has no earthquake early warning system.

### Scheduling

The 1-second loop is local only: check connections, process received messages, and decide which poller
is due. No source is requested every second. WebSockets (P2P, Wolfx, EMSC) stay connected with
exponential-backoff reconnects.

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

- Within a source, dedupe by its event ID. Across sources, merge when origin time is within ±90 s, epicentres within 150 km (250 km for M≥7) and magnitudes within 1.0.
- Keep every per-source record under one merged event.
- Mark `verified` once USGS, or a reviewed GA / GeoNet / JMA record, matches. Mark `unconfirmed` if nothing official matches within a configurable window (default 2 h).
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

## Install

```bash
git clone https://github.com/zhi-ai-lab/quake-watch && cd quake-watch
python3 -m venv .venv && . .venv/bin/activate && pip install .
cp config.example.yaml config.yaml   # edit your rules
export QUAKE_WATCH_WEBHOOK_SECRET=...   # only if webhooks are configured; never commit this
quake-watch check-config && quake-watch test-alert
quake-watch run
```

Run it as a service with `deploy/quake-watch.service` (systemd; adjust the
paths), or `scripts/run-forever.sh` where systemd is unavailable.
`config.yaml`, the SQLite database and logs are git-ignored and stay local.

Local API (127.0.0.1 only): `GET /api/health` (per-source state, lag, last
error), `GET /api/events?since=<ISO8601>&min_mag=<float>`,
`GET /api/alerts?since_id=<id>` (alert outbox, for polling assistants).

Only events fresher than `alert_max_age_hours` (default 2) alert, so the
first start does not replay backfill. Everything is still stored for
30 days. `quiet_hours` suppresses earthquake alerts (tsunami bulletins
always alert); suppressed alerts are recorded but not dispatched.

## Notification with Muse

On the owner's Muse VM the watcher runs under `scripts/run-forever.sh`
supervised by a Muse **hook** (`quake-watch-alerts`, polls every 60 s):
the hook checks `/api/health` (restarting the watcher if it is down — the
hook environment carries the VM's proxy setup, which a systemd unit does
not), then checks `/api/alerts?since_id=<last seen>` and wakes the agent
only when a rule matched. The agent relays magnitude, place, depth, local
time and verified/preliminary status to the owner in the main chat.
End-to-end verified 2026-12-19 with `quake-watch test-alert` (one clearly
labelled synthetic alert). Any other assistant framework can do the same
outbox poll, or receive the HMAC-signed webhook instead.

## Verified live (2026-12-19, Sydney)

- Pollers GFZ RSS, GA WFS, GeoNet, USGS, PTWC, NTWC: all `ok`, real events
  stored (219 source records / 197 merged events in the first minutes).
- WebSockets P2P地震情報, Wolfx `all_eew`, EMSC SeismicPortal: connected
  (Wolfx heartbeat/messages received; no Japan/EMSC event happened to fire
  during the smoke window, so event parsing for those is fixture-tested,
  not live-event-verified).
- A real M7.1 Kuril Islands event (2026-12-18 12:54 UTC) was merged across
  USGS/GFZ/GA and matched `big-pacific`; a fresh PTWC tsunami information
  statement matched `tsunami`. Webhook HMAC verified by a local listener.
- `pytest` 17 passed, `ruff` clean.

## Limitations

- GFZ FDSN text endpoint returned 502 during development, so GFZ uses the
  RSS bulletin (`geofon.gfz.de/eqinfo/list.php?fmt=rss`, ≤1 query/min).
- GA WFS timestamps are labelled `Z` but are actually AEST (UTC+10);
  verified against USGS/CENC origin times and corrected in the parser.
- Taiwan CWA needs a free `CWA_API_KEY`; without it the source is
  `disabled` (parser is fixture-shaped, not live-verified).
- BoM is opt-in (`sources.bom.enabled`) and off by default.
- EEW (P2P code 556 / Wolfx) parsing is tolerant but only fixture-tested;
  no EEW fired during the smoke test.
- Alert latency is bounded by the sources (see table) plus, for the Muse
  hook path, up to ~60 s of poll interval. Not an official warning system.

## For AI assistants

See `AGENTS.md`: installing, editing rules from the owner's plain-language
request, checking `/api/health`, verifying webhook signatures, and how to
word an alert to the owner.

## Repository layout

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
