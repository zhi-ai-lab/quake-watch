"""Source runners: WebSocket push with backoff, 60 s pollers on a 1 s tick."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime

from ..model import iso, utcnow
from . import parsers

log = logging.getLogger("quake_watch.sources")
USER_AGENT = "quake-watch/0.1 (+https://github.com/zhi-ai-lab/quake-watch)"


@dataclass
class Health:
    name: str
    kind: str  # websocket | poller
    state: str = "starting"  # starting|connected|ok|error|disabled
    last_message_at: datetime | None = None
    last_event_origin: datetime | None = None
    last_error: str | None = None
    messages: int = 0
    events: int = 0

    def to_dict(self) -> dict:
        lag = None
        if self.last_event_origin:
            lag = round((utcnow() - self.last_event_origin).total_seconds())
        return {"name": self.name, "kind": self.kind, "state": self.state,
                "last_message_at": iso(self.last_message_at),
                "last_event_origin": iso(self.last_event_origin),
                "lag_seconds": lag, "last_error": self.last_error,
                "messages": self.messages, "events": self.events}


@dataclass
class SourceSet:
    health: dict[str, Health] = field(default_factory=dict)

    def get(self, name: str, kind: str) -> Health:
        return self.health.setdefault(name, Health(name, kind))


def _fetch(url: str, etag: str | None) -> tuple[int, str | None, str | None]:
    headers = {"User-Agent": USER_AGENT}
    if etag:
        headers["If-None-Match"] = etag
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.headers.get("ETag"), resp.read().decode(
                "utf-8", "replace")
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return 304, etag, None
        raise


class Poller:
    """One HTTP source polled at most every `interval` seconds."""

    def __init__(self, name: str, url: str, parse, interval: float = 60.0):
        self.name, self.url, self.parse, self.interval = name, url, parse, interval
        self.etag: str | None = None
        self.next_due = 0.0

    async def poll(self, health: Health, emit) -> None:
        try:
            status, self.etag, body = await asyncio.to_thread(
                _fetch, self.url, self.etag)
            health.last_message_at = utcnow()
            health.messages += 1
            if status == 304 or body is None:
                health.state = "ok"
                return
            items = self.parse(body)
            health.state = "ok"
            health.last_error = None
            for item in items:
                health.events += 1
                origin = getattr(item, "origin_time", None) or getattr(
                    item, "updated_at", None)
                if origin and (health.last_event_origin is None
                               or origin > health.last_event_origin):
                    health.last_event_origin = origin
                await emit(item)
        except Exception as exc:  # noqa: BLE001 - a dead source must not kill the watcher
            health.state = "error"
            health.last_error = f"{type(exc).__name__}: {exc}"
            log.warning("poller %s failed: %s", self.name, exc)


def default_pollers(config) -> list[Poller]:
    pollers = [
        Poller("gfz", "https://geofon.gfz.de/eqinfo/list.php?fmt=rss",
               parsers.parse_gfz_rss),
        Poller("ga",
               "https://earthquakes.ga.gov.au/geoserver/earthquakes/wfs"
               "?service=WFS&request=GetFeature"
               "&typeNames=earthquakes:earthquakes_seven_days"
               "&outputFormat=application/json&count=200",
               lambda body: parsers.parse_ga(json.loads(body))),
        Poller("geonet", "https://api.geonet.org.nz/quake?MMI=3",
               lambda body: parsers.parse_geonet(json.loads(body))),
        Poller("usgs",
               "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_day.geojson",
               lambda body: parsers.parse_usgs(json.loads(body))),
        Poller("ptwc", "https://www.tsunami.gov/events/xml/PHEBAtom.xml",
               lambda body: parsers.parse_tsunami_atom(body, "ptwc")),
        Poller("ntwc", "https://www.tsunami.gov/events/xml/PAAQAtom.xml",
               lambda body: parsers.parse_tsunami_atom(body, "ntwc")),
    ]
    cwa_key = os.environ.get("CWA_API_KEY")
    if cwa_key:
        pollers.append(Poller(
            "cwa",
            "https://opendata.cwa.gov.tw/api/v1/rest/datastore/E-A0015-001"
            f"?Authorization={cwa_key}&limit=10",
            lambda body: parsers.parse_cwa(json.loads(body))))
    bom = (config.sources.get("bom") or {})
    if bom.get("enabled"):
        pollers.append(Poller(
            "bom",
            bom.get("url", "https://www.bom.gov.au/fwo/IDZ00054.warnings_nsw.xml"),
            parsers.parse_bom_rss, interval=180.0))
    return pollers


async def websocket_source(name: str, url: str, handle, health: Health, emit) -> None:
    """Connect, dispatch messages, reconnect with exponential backoff + jitter."""
    import websockets
    delay = 1.0
    while True:
        try:
            async with websockets.connect(
                    url, additional_headers={"User-Agent": USER_AGENT},
                    ping_interval=30, ping_timeout=20,
                    open_timeout=30) as ws:
                health.state = "connected"
                health.last_error = None
                delay = 1.0
                log.info("%s connected", name)
                async for raw in ws:
                    health.messages += 1
                    health.last_message_at = utcnow()
                    try:
                        msg = json.loads(raw)
                    except (ValueError, TypeError):
                        continue
                    for item in handle(msg) or []:
                        health.events += 1
                        origin = getattr(item, "origin_time", None)
                        if origin and (health.last_event_origin is None
                                       or origin > health.last_event_origin):
                            health.last_event_origin = origin
                        await emit(item)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            health.state = "error"
            health.last_error = f"{type(exc).__name__}: {exc}"
            log.warning("%s disconnected: %s (retry in %.0fs)", name, exc, delay)
            await asyncio.sleep(delay + random.uniform(0, delay * 0.3))
            delay = min(delay * 2, 120.0)


def websocket_sources(health: SourceSet, emit) -> list[asyncio.Task]:
    def one(item):
        return [item] if item is not None else []

    def wolfx(msg):
        items = []
        single = parsers.parse_wolfx(msg)
        if single:
            items.append(single)
        items.extend(parsers.parse_wolfx_list(msg))
        return items

    specs = [
        ("p2p", "wss://api.p2pquake.net/v2/ws",
         lambda msg: one(parsers.parse_p2p(msg))),
        ("wolfx", "wss://ws-api.wolfx.jp/all_eew", wolfx),
        ("emsc", "wss://www.seismicportal.eu/standing_order/websocket",
         lambda msg: one(parsers.parse_emsc_message(msg))),
    ]
    return [asyncio.create_task(
        websocket_source(name, url, handle, health.get(name, "websocket"), emit),
        name=f"ws-{name}") for name, url, handle in specs]
