"""SQLite (WAL) storage: per-source records, merged events, alert outbox."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta

from .model import SourceRecord, iso, parse_time, utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS source_records (
  source TEXT NOT NULL, source_id TEXT NOT NULL, merged_id INTEGER,
  origin_time TEXT NOT NULL, lat REAL, lon REAL, depth_km REAL,
  magnitude REAL, mag_type TEXT, region TEXT, status TEXT, url TEXT,
  updated_at TEXT, raw TEXT, first_seen TEXT, last_seen TEXT,
  PRIMARY KEY (source, source_id));
CREATE TABLE IF NOT EXISTS merged_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  origin_time TEXT NOT NULL, lat REAL, lon REAL, depth_km REAL,
  magnitude REAL, region TEXT, verified INTEGER DEFAULT 0,
  alerted_rules TEXT DEFAULT '[]', created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL, rule_names TEXT NOT NULL, payload TEXT NOT NULL,
  created_at TEXT NOT NULL, suppressed INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS bulletins (
  source TEXT NOT NULL, source_id TEXT NOT NULL, title TEXT,
  updated_at TEXT, alerted INTEGER DEFAULT 0,
  PRIMARY KEY (source, source_id));
CREATE INDEX IF NOT EXISTS idx_records_origin ON source_records(origin_time);
CREATE INDEX IF NOT EXISTS idx_merged_origin ON merged_events(origin_time);
"""


class Store:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        self.lock = threading.Lock()

    # -- source records -------------------------------------------------
    def get_record(self, source: str, source_id: str) -> dict | None:
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM source_records WHERE source=? AND source_id=?",
                (source, source_id)).fetchone()
        return dict(row) if row else None

    def upsert_record(self, rec: SourceRecord, merged_id: int) -> None:
        now = iso(utcnow())
        with self.lock:
            self.conn.execute(
                """INSERT INTO source_records VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(source, source_id) DO UPDATE SET
                     merged_id=excluded.merged_id, origin_time=excluded.origin_time,
                     lat=excluded.lat, lon=excluded.lon, depth_km=excluded.depth_km,
                     magnitude=excluded.magnitude, mag_type=excluded.mag_type,
                     region=excluded.region, status=excluded.status, url=excluded.url,
                     updated_at=excluded.updated_at, raw=excluded.raw,
                     last_seen=excluded.last_seen""",
                (rec.source, rec.source_id, merged_id, iso(rec.origin_time), rec.lat,
                 rec.lon, rec.depth_km, rec.magnitude, rec.mag_type, rec.region,
                 rec.status, rec.url, iso(rec.updated_at),
                 json.dumps(rec.raw, default=str)[:20000], now, now))
            self.conn.commit()

    def records_for(self, merged_id: int) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM source_records WHERE merged_id=?", (merged_id,)).fetchall()
        return [dict(r) for r in rows]

    # -- merged events --------------------------------------------------
    def create_merged(self, rec: SourceRecord) -> int:
        now = iso(utcnow())
        with self.lock:
            cur = self.conn.execute(
                """INSERT INTO merged_events
                   (origin_time, lat, lon, depth_km, magnitude, region, verified,
                    created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                (iso(rec.origin_time), rec.lat, rec.lon, rec.depth_km, rec.magnitude,
                 rec.region, int(rec.verified), now, now))
            self.conn.commit()
            return int(cur.lastrowid)

    def update_merged(self, merged_id: int, **fields) -> None:
        fields["updated_at"] = iso(utcnow())
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.lock:
            self.conn.execute(f"UPDATE merged_events SET {cols} WHERE id=?",
                              (*fields.values(), merged_id))
            self.conn.commit()

    def get_merged(self, merged_id: int) -> dict | None:
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM merged_events WHERE id=?", (merged_id,)).fetchone()
        return dict(row) if row else None

    def recent_merged(self, since: datetime) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM merged_events WHERE origin_time>=? ORDER BY origin_time",
                (iso(since),)).fetchall()
        return [dict(r) for r in rows]

    def events_since(self, since: datetime, min_mag: float | None,
                     unconfirmed_after_h: float = 2.0) -> list[dict]:
        out = []
        for ev in self.recent_merged(since):
            if min_mag is not None and (ev["magnitude"] is None or ev["magnitude"] < min_mag):
                continue
            origin = parse_time(ev["origin_time"])
            ev = dict(ev)
            ev["verified"] = bool(ev["verified"])
            ev["unconfirmed"] = (not ev["verified"] and origin is not None
                                 and utcnow() - origin > timedelta(hours=unconfirmed_after_h))
            ev["alerted_rules"] = json.loads(ev["alerted_rules"] or "[]")
            ev["records"] = [
                {k: r[k] for k in ("source", "source_id", "origin_time", "lat", "lon",
                                   "depth_km", "magnitude", "mag_type", "region",
                                   "status", "url", "updated_at")}
                for r in self.records_for(ev["id"])]
            out.append(ev)
        return out

    # -- alerts / bulletins ---------------------------------------------
    def add_alert(self, kind: str, rule_names: list[str], payload: dict,
                  suppressed: bool = False) -> int:
        with self.lock:
            cur = self.conn.execute(
                "INSERT INTO alerts (kind, rule_names, payload, created_at, suppressed)"
                " VALUES (?,?,?,?,?)",
                (kind, json.dumps(rule_names), json.dumps(payload, default=str),
                 iso(utcnow()), int(suppressed)))
            self.conn.commit()
            return int(cur.lastrowid)

    def alerts_since(self, alert_id: int) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM alerts WHERE id>? AND suppressed=0 ORDER BY id",
                (alert_id,)).fetchall()
        return [{"id": r["id"], "kind": r["kind"],
                 "rule_names": json.loads(r["rule_names"]),
                 "payload": json.loads(r["payload"]),
                 "created_at": r["created_at"]} for r in rows]

    def bulletin_seen(self, source: str, source_id: str) -> bool:
        with self.lock:
            row = self.conn.execute(
                "SELECT 1 FROM bulletins WHERE source=? AND source_id=?",
                (source, source_id)).fetchone()
        return row is not None

    def add_bulletin(self, source: str, source_id: str, title: str,
                     updated_at: datetime, alerted: bool) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO bulletins VALUES (?,?,?,?,?)",
                (source, source_id, title, iso(updated_at), int(alerted)))
            self.conn.commit()

    # -- maintenance ------------------------------------------------------
    def prune(self, days: int = 30) -> int:
        cutoff = iso(datetime.now(UTC) - timedelta(days=days))
        with self.lock:
            n = self.conn.execute(
                "DELETE FROM source_records WHERE origin_time<?", (cutoff,)).rowcount
            self.conn.execute(
                "DELETE FROM merged_events WHERE origin_time<?", (cutoff,))
            self.conn.execute("DELETE FROM alerts WHERE created_at<?", (cutoff,))
            self.conn.execute("DELETE FROM bulletins WHERE updated_at<?", (cutoff,))
            self.conn.commit()
        return n

    def counts(self) -> dict:
        with self.lock:
            return {
                t: self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("source_records", "merged_events", "alerts", "bulletins")}
