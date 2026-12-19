"""Cross-source merge: ±90 s, 150 km (250 km for M>=7), magnitude within 1.0."""
from __future__ import annotations

from datetime import timedelta

from .model import SOURCE_PRIORITY, SourceRecord, haversine_km, parse_time
from .store import Store


def find_merged(store: Store, rec: SourceRecord) -> int | None:
    if rec.lat is None or rec.lon is None:
        return None
    radius = 250.0 if (rec.magnitude or 0) >= 7 else 150.0
    best, best_dist = None, None
    for ev in store.recent_merged(rec.origin_time - timedelta(seconds=90)):
        origin = parse_time(ev["origin_time"])
        if origin is None or abs((origin - rec.origin_time).total_seconds()) > 90:
            continue
        if ev["lat"] is None or ev["lon"] is None:
            continue
        dist = haversine_km(ev["lat"], ev["lon"], rec.lat, rec.lon)
        if dist > radius:
            continue
        if (rec.magnitude is not None and ev["magnitude"] is not None
                and abs(rec.magnitude - ev["magnitude"]) > 1.0):
            continue
        if best_dist is None or dist < best_dist:
            best, best_dist = ev["id"], dist
    return best


def refresh_merged(store: Store, merged_id: int) -> dict:
    """Recompute representative fields + verified from per-source records."""
    records = [r for r in store.records_for(merged_id) if r["status"] != "deleted"]
    if not records:
        return store.get_merged(merged_id) or {}
    records.sort(key=lambda r: SOURCE_PRIORITY.get(r["source"], 0), reverse=True)
    rep = records[0]
    verified = any(
        r["source"] == "usgs" or (r["status"] == "reviewed"
                                  and r["source"] in ("ga", "geonet", "p2p", "wolfx"))
        for r in records)
    store.update_merged(
        merged_id, origin_time=rep["origin_time"], lat=rep["lat"], lon=rep["lon"],
        depth_km=rep["depth_km"], magnitude=rep["magnitude"], region=rep["region"],
        verified=int(verified))
    return store.get_merged(merged_id) or {}
