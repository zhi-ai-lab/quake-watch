"""CLI: quake-watch run | check-config | test-alert."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import timedelta
from logging.handlers import RotatingFileHandler

from . import webhook as webhook_mod
from .api import serve_api
from .model import iso, utcnow
from .rules import Config
from .sources.runtime import SourceSet, default_pollers, websocket_sources
from .store import Store
from .watcher import Watcher

log = logging.getLogger("quake_watch")


def setup_logging(config: Config) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if config.log_file:
        handlers.append(RotatingFileHandler(
            config.log_file, maxBytes=5_000_000, backupCount=3))
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")


async def run_watcher(config: Config) -> None:
    store = Store(config.database)
    watcher = Watcher(config, store)
    health = SourceSet()
    pollers = default_pollers(config)
    for poller in pollers:
        health.get(poller.name, "poller")
    if not os.environ.get("CWA_API_KEY"):
        h = health.get("cwa", "poller")
        h.state, h.last_error = "disabled", "CWA_API_KEY not set (optional source)"
    if not (config.sources.get("bom") or {}).get("enabled"):
        h = health.get("bom", "poller")
        h.state, h.last_error = "disabled", "opt-in only (BoM personal-use terms)"
    server = await serve_api(config.api_host, config.api_port, store, health, config)
    log.info("api on http://%s:%d  rules=%s", config.api_host, config.api_port,
             [r.name for r in config.rules])
    tasks = websocket_sources(health, watcher.emit)
    last_prune = utcnow()
    try:
        while True:  # 1-second local tick; pollers fire only when due
            now = asyncio.get_event_loop().time()
            for poller in pollers:
                if now >= poller.next_due:
                    poller.next_due = now + poller.interval
                    asyncio.create_task(
                        poller.poll(health.get(poller.name, "poller"), watcher.emit))
            if utcnow() - last_prune > timedelta(days=1):
                removed = store.prune(30)
                log.info("pruned %d records older than 30 days", removed)
                last_prune = utcnow()
            await asyncio.sleep(1)
    finally:
        for task in tasks:
            task.cancel()
        server.close()


def synthetic_payload() -> dict:
    now = utcnow()
    return {
        "kind": "new", "rules": ["test-alert"], "sent_at": iso(now),
        "test": True,
        "event": {"id": None, "origin_time": iso(now), "lat": -33.87,
                  "lon": 151.21, "depth_km": 10.0, "magnitude": 5.0,
                  "region": "TEST EVENT - synthetic, not a real earthquake"},
        "verified": False,
        "records": [{"source": "test", "source_id": "synthetic-1",
                     "origin_time": iso(now), "lat": -33.87, "lon": 151.21,
                     "depth_km": 10.0, "magnitude": 5.0, "mag_type": "M",
                     "region": "TEST EVENT", "status": "preliminary",
                     "url": None}],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quake-watch")
    parser.add_argument("--config", default="config.yaml")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run")
    sub.add_parser("check-config")
    sub.add_parser("test-alert")
    args = parser.parse_args(argv)
    try:
        config = Config.load(args.config)
    except Exception as exc:  # noqa: BLE001
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    setup_logging(config)
    if args.command == "check-config":
        print(f"config OK: {len(config.rules)} rules "
              f"{[r.name for r in config.rules]}, "
              f"{len(config.webhooks)} webhooks, db={config.database}, "
              f"api={config.api_host}:{config.api_port}")
        for hook in config.webhooks:
            env = hook.get("secret_env")
            if env and not os.environ.get(env):
                print(f"warning: {env} is not set; webhooks will be unsigned")
        return 0
    if args.command == "test-alert":
        store = Store(config.database)
        payload = synthetic_payload()
        alert_id = store.add_alert("new", ["test-alert"], payload)
        payload["alert_id"] = alert_id
        print(f"test alert #{alert_id} written to outbox")
        ok = True
        for hook in config.webhooks:
            delivered = webhook_mod.deliver(
                hook["url"], payload, webhook_mod.secret_for(hook))
            print(f"webhook {hook['url']}: {'ok' if delivered else 'FAILED'}")
            ok = ok and delivered
        return 0 if ok else 1
    try:
        asyncio.run(run_watcher(config))
    except KeyboardInterrupt:
        log.info("stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
