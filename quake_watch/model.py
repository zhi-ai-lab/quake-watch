"""Normalised event model shared by every source."""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z") if dt else None


def parse_time(value) -> datetime | None:
    """Parse ISO8601 / epoch-ms / 'YYYY/MM/DD HH:MM:SS' (assumed UTC unless offset)."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, UTC)
    text = str(value).strip()
    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=UTC)
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians((lon2 - lon1 + 540) % 360 - 180)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# Higher wins when choosing the representative record of a merged event.
SOURCE_PRIORITY = {
    "usgs": 90, "ga": 80, "geonet": 80, "p2p": 75, "wolfx": 70,
    "gfz": 60, "emsc": 50, "cwa": 50, "ptwc": 40, "bom": 40,
}
# Sources whose reviewed record marks a merged event verified (per spec).
VERIFYING_SOURCES = {"usgs", "ga", "geonet", "p2p", "wolfx"}


@dataclass
class SourceRecord:
    source: str
    source_id: str
    origin_time: datetime
    lat: float | None = None
    lon: float | None = None
    depth_km: float | None = None
    magnitude: float | None = None
    mag_type: str | None = None
    region: str | None = None
    status: str = "preliminary"  # preliminary | reviewed | deleted
    url: str | None = None
    updated_at: datetime | None = None
    raw: dict = field(default_factory=dict)

    @property
    def verified(self) -> bool:
        if self.source == "usgs":
            return self.status != "deleted"
        return self.source in VERIFYING_SOURCES and self.status == "reviewed"

    def fingerprint(self) -> tuple:
        return (self.status, self.magnitude, self.lat, self.lon, self.depth_km)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["origin_time"] = iso(self.origin_time)
        d["updated_at"] = iso(self.updated_at)
        d["verified"] = self.verified
        d.pop("raw", None)
        return d


@dataclass
class TsunamiBulletin:
    source: str
    source_id: str
    title: str
    updated_at: datetime
    summary: str = ""
    url: str | None = None
    lat: float | None = None
    lon: float | None = None
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["updated_at"] = iso(self.updated_at)
        d.pop("raw", None)
        return d
