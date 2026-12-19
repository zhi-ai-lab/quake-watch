"""Local HTTP API on 127.0.0.1: /api/events, /api/health, /api/alerts."""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

from .model import iso, parse_time, utcnow


async def serve_api(host: str, port: int, store, health, config) -> asyncio.Server:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            request = await asyncio.wait_for(reader.readline(), timeout=10)
            while True:  # drain headers
                line = await asyncio.wait_for(reader.readline(), timeout=10)
                if line in (b"\r\n", b"\n", b""):
                    break
            parts = request.decode("latin-1").split()
            path = parts[1] if len(parts) > 1 else "/"
            status, body = route(path, store, health, config)
        except Exception as exc:  # noqa: BLE001
            status, body = 500, {"error": str(exc)}
        payload = json.dumps(body, default=str).encode()
        writer.write(b"HTTP/1.1 %d OK\r\nContent-Type: application/json\r\n"
                     b"Content-Length: %d\r\nConnection: close\r\n\r\n"
                     % (status, len(payload)) + payload)
        await writer.drain()
        writer.close()

    return await asyncio.start_server(handle, host, port)


def route(path: str, store, health, config) -> tuple[int, dict]:
    parsed = urlparse(path)
    query = parse_qs(parsed.query)
    if parsed.path == "/api/health":
        return 200, {"time": iso(utcnow()), "counts": store.counts(),
                     "sources": [h.to_dict() for h in health.health.values()]}
    if parsed.path == "/api/events":
        since = parse_time((query.get("since") or [None])[0]) \
            or utcnow() - timedelta(hours=24)
        min_mag = (query.get("min_mag") or [None])[0]
        events = store.events_since(
            since, float(min_mag) if min_mag else None,
            config.unconfirmed_after_hours)
        return 200, {"events": events}
    if parsed.path == "/api/alerts":
        since_id = int((query.get("since_id") or ["0"])[0])
        return 200, {"alerts": store.alerts_since(since_id)}
    return 404, {"error": "not found", "routes": ["/api/health", "/api/events",
                                                  "/api/alerts"]}
