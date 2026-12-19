#!/usr/bin/env bash
# Run quake-watch without systemd: restart on crash with backoff.
set -u
cd "$(dirname "$0")/.." || exit 1
delay=2
while true; do
  .venv/bin/quake-watch --config "${QUAKE_WATCH_CONFIG:-config.yaml}" run
  echo "quake-watch exited ($?), restarting in ${delay}s" >&2
  sleep "$delay"
  delay=$(( delay < 60 ? delay * 2 : 60 ))
done
