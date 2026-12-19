# AGENTS.md — for AI assistants operating quake-watch

quake-watch is a plain Python script. It makes **zero LLM calls** at runtime.
You (the assistant) install it, keep it healthy, edit its rules from the
owner's plain-language requests, and relay alerts when woken.

## Install

```bash
git clone https://github.com/zhi-ai-lab/quake-watch && cd quake-watch
python3 -m venv .venv && . .venv/bin/activate && pip install .
cp config.example.yaml config.yaml   # then edit rules (see below)
export QUAKE_WATCH_WEBHOOK_SECRET=...   # only if webhooks are configured
quake-watch check-config
quake-watch test-alert
quake-watch run        # or the systemd unit in deploy/, or scripts/run-forever.sh
```

Never commit `config.yaml`, the database, logs, or any secret. Secrets come
from environment variables only (`secret_env` in config names the variable).

## Editing rules from plain language

Rules live in `config.yaml` under `rules:`. Translate the owner's request,
then run `quake-watch check-config` and restart the service.

- "Alert me for anything M5+ within 500 km of home" → a `circle` region
  around the owner's coordinates (ask if you don't know them; never guess a
  home address into the repo — `config.yaml` is local and git-ignored).
- "Only verified events" → `require_verified: true`.
- "No alerts at night unless tsunami" → `quiet_hours: "23:00-07:00"` plus
  the owner's `timezone:` (tsunami bulletins always alert).
- Regions: `circle` (lat/lon/radius_km), `bbox` (min/max lat/lon; a bbox
  with min_lon > max_lon crosses the antimeridian), `polygon` (points).
- Optional filters: `min_magnitude`, `max_depth_km`, `sources`
  (p2p, wolfx, emsc, gfz, ga, geonet, usgs, cwa, ptwc, ntwc, bom).
- Tsunami rules use `type: tsunami_bulletin` and `sources: [ptwc]`
  (add `bom` only if the owner accepts BoM's personal-use terms and sets
  `sources.bom.enabled: true`).

## Health checks

```bash
curl -s http://127.0.0.1:8765/api/health   # per-source state, lag, last error
curl -s "http://127.0.0.1:8765/api/events?min_mag=5"   # last 24 h by default
curl -s "http://127.0.0.1:8765/api/alerts?since_id=0"  # alert outbox
```

A source in `error` state with a recent `last_message_at` is usually a
transient disconnect; WebSocket sources reconnect with backoff. `disabled`
is expected for `cwa` (no `CWA_API_KEY`) and `bom` (opt-in). If the API
itself does not answer, restart the service and check its logs.

## Waking the assistant (notification)

Two paths, either or both:

1. **Webhook**: configure `webhooks:` with a URL your assistant framework
   listens on. Payloads are JSON with `kind: new|update|retraction|tsunami`.
   Verify `X-Quake-Watch-Signature: sha256=<hex HMAC-SHA256 of the raw body>`
   against the shared secret before trusting a payload.
2. **Poll the outbox**: a lightweight periodic check of
   `GET /api/alerts?since_id=<last seen id>`; wake the assistant only when
   new alerts appear. This needs no listening port and no secret, and is
   what Muse hooks do (see README "Notification with Muse").

## Wording an alert to the owner

Lead with magnitude, place, depth, and local time. Say whether it is
**verified** (official catalogue) or **preliminary** (fast feed, may be
revised or retracted). Include the official link from the per-source
records when present. For tsunami bulletins, relay the bulletin title and
conclusion only — never add your own tsunami assessment. This is not an
official warning system; tell the owner to follow their national agency.

Example: "M7.1, Kuril Islands, depth 42 km, 23:54 Sydney time. Verified
(USGS/GA). Tsunami bulletin may follow — check official warnings."
