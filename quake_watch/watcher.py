"""Ingest pipeline: record -> merge -> rules -> alert (outbox + webhook)."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta

from . import webhook as webhook_mod
from .merge import find_merged, refresh_merged
from .model import SourceRecord, TsunamiBulletin, haversine_km, iso, utcnow
from .rules import Config
from .store import Store

log = logging.getLogger("quake_watch")


class Watcher:
    def __init__(self, config: Config, store: Store):
        self.config = config
        self.store = store

    # ------------------------------------------------------------------
    async def emit(self, item) -> None:
        if isinstance(item, TsunamiBulletin):
            await self.ingest_bulletin(item)
        elif isinstance(item, SourceRecord):
            await self.ingest_record(item)

    def _fresh(self, when) -> bool:
        return utcnow() - when <= timedelta(hours=self.config.alert_max_age_hours)

    async def ingest_record(self, rec: SourceRecord) -> None:
        existing = self.store.get_record(rec.source, rec.source_id)
        if existing:
            old_fp = (existing["status"], existing["magnitude"], existing["lat"],
                      existing["lon"], existing["depth_km"])
            if old_fp == rec.fingerprint():
                return  # unchanged duplicate
            merged_id = existing["merged_id"]
            self.store.upsert_record(rec, merged_id)
            ev = refresh_merged(self.store, merged_id)
            alerted = json.loads(ev.get("alerted_rules") or "[]")
            if rec.status == "deleted" and alerted:
                await self._alert("retraction", alerted, ev)
            elif alerted and self._material(existing, rec):
                await self._alert("update", alerted, ev)
            elif not alerted:
                await self._maybe_alert_new(ev, rec)
            return
        merged_id = find_merged(self.store, rec)
        is_new = merged_id is None
        if is_new:
            merged_id = self.store.create_merged(rec)
        self.store.upsert_record(rec, merged_id)
        ev = refresh_merged(self.store, merged_id)
        if rec.status == "deleted":
            return
        alerted = json.loads(ev.get("alerted_rules") or "[]")
        if not alerted:
            await self._maybe_alert_new(ev, rec)

    @staticmethod
    def _material(old: dict, rec: SourceRecord) -> bool:
        if old["magnitude"] is not None and rec.magnitude is not None \
                and abs(old["magnitude"] - rec.magnitude) >= 0.3:
            return True
        if None not in (old["lat"], old["lon"], rec.lat, rec.lon):
            return haversine_km(old["lat"], old["lon"], rec.lat, rec.lon) >= 50
        return False

    async def _maybe_alert_new(self, ev: dict, rec: SourceRecord) -> None:
        from .model import parse_time
        origin = parse_time(ev["origin_time"])
        if origin is None or not self._fresh(origin):
            return
        sources = {r["source"] for r in self.store.records_for(ev["id"])}
        matched = [rule.name for rule in self.config.rules
                   if rule.matches_event(
                       lat=ev["lat"], lon=ev["lon"], magnitude=ev["magnitude"],
                       depth_km=ev["depth_km"], sources=sources,
                       verified=bool(ev["verified"]))]
        if matched:
            self.store.update_merged(ev["id"], alerted_rules=json.dumps(matched))
            await self._alert("new", matched, self.store.get_merged(ev["id"]))

    async def ingest_bulletin(self, bulletin: TsunamiBulletin) -> None:
        if self.store.bulletin_seen(bulletin.source, bulletin.source_id):
            return
        matched = [rule.name for rule in self.config.rules
                   if rule.matches_bulletin(bulletin.source)]
        alert = bool(matched) and self._fresh(bulletin.updated_at)
        self.store.add_bulletin(bulletin.source, bulletin.source_id,
                                bulletin.title, bulletin.updated_at, alert)
        if alert:
            payload = {"kind": "tsunami", "rules": matched,
                       "bulletin": bulletin.to_dict(), "sent_at": iso(utcnow())}
            await self._dispatch("tsunami", matched, payload, quiet_exempt=True)

    # ------------------------------------------------------------------
    async def _alert(self, kind: str, rule_names: list[str], ev: dict) -> None:
        payload = {
            "kind": kind, "rules": rule_names, "sent_at": iso(utcnow()),
            "event": {k: ev.get(k) for k in
                      ("id", "origin_time", "lat", "lon", "depth_km",
                       "magnitude", "region")},
            "verified": bool(ev.get("verified")),
            "records": [
                {k: r[k] for k in ("source", "source_id", "origin_time", "lat",
                                   "lon", "depth_km", "magnitude", "mag_type",
                                   "region", "status", "url")}
                for r in self.store.records_for(ev["id"])],
        }
        await self._dispatch(kind, rule_names, payload, quiet_exempt=False)

    async def _dispatch(self, kind, rule_names, payload, quiet_exempt: bool) -> None:
        suppressed = bool(self.config.quiet_hours
                          and self.config.quiet_hours.is_quiet(utcnow())
                          and not quiet_exempt)
        alert_id = self.store.add_alert(kind, rule_names, payload, suppressed)
        payload["alert_id"] = alert_id
        log.info("alert #%d %s rules=%s suppressed=%s",
                 alert_id, kind, rule_names, suppressed)
        if suppressed:
            return
        for hook in self.config.webhooks:
            ok = await asyncio.to_thread(
                webhook_mod.deliver, hook["url"], payload,
                webhook_mod.secret_for(hook))
            log.info("webhook %s -> %s", hook["url"], "ok" if ok else "FAILED")
