"""Alert rules: circle / bbox (antimeridian-aware) / polygon regions."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from .model import SourceRecord, haversine_km


@dataclass
class Rule:
    name: str
    type: str = "earthquake"  # earthquake | tsunami_bulletin
    region: dict | None = None
    min_magnitude: float | None = None
    max_depth_km: float | None = None
    sources: list[str] | None = None
    require_verified: bool = False

    def matches_event(self, *, lat, lon, magnitude, depth_km, sources: set[str],
                      verified: bool) -> bool:
        if self.type != "earthquake":
            return False
        if self.sources and not (set(self.sources) & sources):
            return False
        if self.require_verified and not verified:
            return False
        if self.min_magnitude is not None and (magnitude is None
                                               or magnitude < self.min_magnitude):
            return False
        if self.max_depth_km is not None and depth_km is not None \
                and depth_km > self.max_depth_km:
            return False
        if self.region is not None:
            if lat is None or lon is None:
                return False
            return region_contains(self.region, lat, lon)
        return True

    def matches_bulletin(self, source: str) -> bool:
        return self.type == "tsunami_bulletin" and (
            not self.sources or source in self.sources)


def region_contains(region: dict, lat: float, lon: float) -> bool:
    kind = region.get("type")
    if kind == "circle":
        return haversine_km(region["lat"], region["lon"], lat, lon) <= region["radius_km"]
    if kind == "bbox":
        if not (region["min_lat"] <= lat <= region["max_lat"]):
            return False
        lo, hi = region["min_lon"], region["max_lon"]
        if lo <= hi:
            return lo <= lon <= hi
        return lon >= lo or lon <= hi  # crosses the antimeridian
    if kind == "polygon":
        pts = region["points"]  # [[lat, lon], ...]
        inside = False
        n = len(pts)
        for i in range(n):
            y1, x1 = pts[i]
            y2, x2 = pts[(i + 1) % n]
            if (y1 > lat) != (y2 > lat):
                x_cross = x1 + (lat - y1) * (x2 - x1) / (y2 - y1)
                if lon < x_cross:
                    inside = not inside
        return inside
    raise ValueError(f"unknown region type: {kind!r}")


def validate_rule(raw: dict) -> Rule:
    if not isinstance(raw, dict) or not raw.get("name"):
        raise ValueError(f"rule missing name: {raw!r}")
    rule = Rule(
        name=str(raw["name"]),
        type=raw.get("type", "earthquake"),
        region=raw.get("region"),
        min_magnitude=raw.get("min_magnitude"),
        max_depth_km=raw.get("max_depth_km"),
        sources=list(raw["sources"]) if raw.get("sources") else None,
        require_verified=bool(raw.get("require_verified", False)),
    )
    if rule.type not in ("earthquake", "tsunami_bulletin"):
        raise ValueError(f"rule {rule.name}: unknown type {rule.type!r}")
    if rule.region is not None:
        kind = rule.region.get("type")
        needed = {"circle": ("lat", "lon", "radius_km"),
                  "bbox": ("min_lat", "max_lat", "min_lon", "max_lon"),
                  "polygon": ("points",)}.get(kind)
        if needed is None:
            raise ValueError(f"rule {rule.name}: unknown region type {kind!r}")
        for key in needed:
            if key not in rule.region:
                raise ValueError(f"rule {rule.name}: region missing {key}")
    return rule


@dataclass
class QuietHours:
    start_min: int
    end_min: int
    tz: str = "UTC"

    @classmethod
    def parse(cls, text: str | None, tz: str = "UTC") -> QuietHours | None:
        if not text:
            return None
        try:
            start, end = str(text).split("-", 1)
            sh, sm = start.strip().split(":")
            eh, em = end.strip().split(":")
            return cls(int(sh) * 60 + int(sm), int(eh) * 60 + int(em), tz)
        except Exception as exc:
            raise ValueError(f"bad quiet_hours {text!r}, want 'HH:MM-HH:MM'") from exc

    def is_quiet(self, now: datetime) -> bool:
        local = now.astimezone(ZoneInfo(self.tz))
        minute = local.hour * 60 + local.minute
        if self.start_min <= self.end_min:
            return self.start_min <= minute < self.end_min
        return minute >= self.start_min or minute < self.end_min


@dataclass
class Config:
    database: str = "quake-watch.db"
    api_host: str = "127.0.0.1"
    api_port: int = 8765
    alert_max_age_hours: float = 2.0
    unconfirmed_after_hours: float = 2.0
    quiet_hours: QuietHours | None = None
    timezone: str = "UTC"
    rules: list[Rule] = field(default_factory=list)
    webhooks: list[dict] = field(default_factory=list)
    sources: dict = field(default_factory=dict)
    log_file: str | None = None

    @classmethod
    def load(cls, path: str) -> Config:
        import yaml
        with open(path) as fh:
            raw = yaml.safe_load(fh) or {}
        if not isinstance(raw, dict):
            raise TypeError("config must be a YAML mapping")
        tz = raw.get("timezone", "UTC")
        cfg = cls(
            database=raw.get("database", "quake-watch.db"),
            api_host=(raw.get("api") or {}).get("host", "127.0.0.1"),
            api_port=int((raw.get("api") or {}).get("port", 8765)),
            alert_max_age_hours=float(raw.get("alert_max_age_hours", 2)),
            unconfirmed_after_hours=float(raw.get("unconfirmed_after_hours", 2)),
            quiet_hours=QuietHours.parse(raw.get("quiet_hours"), tz),
            timezone=tz,
            rules=[validate_rule(r) for r in raw.get("rules") or []],
            webhooks=list(raw.get("webhooks") or []),
            sources=dict(raw.get("sources") or {}),
            log_file=raw.get("log_file"),
        )
        for hook in cfg.webhooks:
            if not hook.get("url"):
                raise ValueError(f"webhook missing url: {hook!r}")
        return cfg


def record_matches(rule: Rule, rec: SourceRecord) -> bool:
    return rule.matches_event(
        lat=rec.lat, lon=rec.lon, magnitude=rec.magnitude,
        depth_km=rec.depth_km, sources={rec.source}, verified=rec.verified)
