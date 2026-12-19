import asyncio
from datetime import timedelta

import pytest

from quake_watch.merge import find_merged
from quake_watch.model import SourceRecord, utcnow
from quake_watch.rules import Config, QuietHours, region_contains, validate_rule
from quake_watch.store import Store
from quake_watch.watcher import Watcher
from quake_watch.webhook import sign, verify


def test_regions():
    assert region_contains({"type": "circle", "lat": -33.87, "lon": 151.21,
                            "radius_km": 300}, -33.9, 151.2)
    assert not region_contains({"type": "circle", "lat": -33.87, "lon": 151.21,
                                "radius_km": 300}, 35.0, 140.0)
    bbox = {"type": "bbox", "min_lat": -60, "max_lat": 60,
            "min_lon": 100, "max_lon": -70}  # antimeridian
    assert region_contains(bbox, 0, 170) and region_contains(bbox, 0, -170)
    assert not region_contains(bbox, 0, 0)
    poly = {"type": "polygon", "points": [[0, 0], [0, 10], [10, 10], [10, 0]]}
    assert region_contains(poly, 5, 5) and not region_contains(poly, 20, 5)


def test_quiet_hours_wrap():
    q = QuietHours.parse("23:00-07:00", "Australia/Sydney")
    from datetime import datetime
    from zoneinfo import ZoneInfo
    assert q.is_quiet(datetime(2026, 12, 19, 2, 0, tzinfo=ZoneInfo("Australia/Sydney")))
    assert not q.is_quiet(datetime(2026, 12, 19, 12, 0, tzinfo=ZoneInfo("Australia/Sydney")))


def test_rule_validation():
    with pytest.raises(ValueError):
        validate_rule({"name": "x", "region": {"type": "nope"}})


def rec(source="emsc", sid="1", mag=5.0, lat=-33.9, lon=151.2, when=None, **kw):
    return SourceRecord(source=source, source_id=sid, origin_time=when or utcnow(),
                        lat=lat, lon=lon, depth_km=10, magnitude=mag,
                        region="test", **kw)


def test_merge_window():
    store = Store(":memory:")
    first = rec()
    merged_id = store.create_merged(first)
    store.upsert_record(first, merged_id)
    near = rec(source="usgs", sid="2", mag=5.4,
               when=first.origin_time + timedelta(seconds=30))
    assert find_merged(store, near) == merged_id
    far = rec(source="usgs", sid="3", lat=0, lon=0)
    assert find_merged(store, far) is None
    diff_mag = rec(source="usgs", sid="4", mag=7.5)
    assert find_merged(store, diff_mag) is None


def test_retention_prune():
    store = Store(":memory:")
    old = rec(when=utcnow() - timedelta(days=40))
    merged_id = store.create_merged(old)
    store.upsert_record(old, merged_id)
    assert store.prune(30) == 1
    assert store.counts()["source_records"] == 0


def test_hmac():
    body = b'{"kind":"new"}'
    assert verify(body, "s3cret", sign(body, "s3cret"))
    assert not verify(body, "wrong", sign(body, "s3cret"))


def test_watcher_alerts_once_and_updates(tmp_path):
    cfg = Config(rules=[validate_rule(
        {"name": "near-home",
         "region": {"type": "circle", "lat": -33.87, "lon": 151.21,
                    "radius_km": 300},
         "min_magnitude": 4.0})])
    store = Store(str(tmp_path / "t.db"))
    watcher = Watcher(cfg, store)
    asyncio.run(watcher.emit(rec()))
    asyncio.run(watcher.emit(rec()))  # duplicate: no second alert
    alerts = store.alerts_since(0)
    assert len(alerts) == 1 and alerts[0]["kind"] == "new"
    asyncio.run(watcher.emit(rec(mag=5.6)))  # material change
    alerts = store.alerts_since(0)
    assert [a["kind"] for a in alerts] == ["new", "update"]
    # old backfill event: stored, not alerted
    asyncio.run(watcher.emit(rec(sid="old", when=utcnow() - timedelta(days=3))))
    assert len(store.alerts_since(0)) == 2
