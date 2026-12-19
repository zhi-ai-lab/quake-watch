"""Pure parsers: raw payload -> SourceRecord / TsunamiBulletin. Unit-tested."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta, timezone

from ..model import SourceRecord, TsunamiBulletin, parse_time

JST = timezone(timedelta(hours=9))
CST = timezone(timedelta(hours=8))
# GA WFS timestamps are labelled Z but are actually AEST (UTC+10):
# verified 2026-12-19 against the CENC/USGS origin time of the Kuril M7 event.
AEST = timezone(timedelta(hours=10))


def _f(value):
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _local_time(text, tz) -> datetime | None:
    dt = parse_time(text)
    if dt is None:
        return None
    # parse_time assumes UTC; these feeds report naive local time.
    return dt.replace(tzinfo=tz).astimezone(UTC)


# ---------------------------------------------------------------- USGS
def parse_usgs(data: dict) -> list[SourceRecord]:
    out = []
    for feat in data.get("features") or []:
        p = feat.get("properties") or {}
        coords = (feat.get("geometry") or {}).get("coordinates") or [None, None, None]
        origin = parse_time(p.get("time"))
        if origin is None or not feat.get("id"):
            continue
        out.append(SourceRecord(
            source="usgs", source_id=str(feat["id"]), origin_time=origin,
            lon=_f(coords[0]), lat=_f(coords[1]),
            depth_km=_f(coords[2]) if len(coords) > 2 else None,
            magnitude=_f(p.get("mag")), mag_type=p.get("magType"),
            region=p.get("place"),
            status="deleted" if p.get("status") == "deleted" else (
                "reviewed" if p.get("status") == "reviewed" else "preliminary"),
            url=p.get("url"), updated_at=parse_time(p.get("updated")), raw=feat))
    return out


# ---------------------------------------------------------------- GeoNet
def parse_geonet(data: dict) -> list[SourceRecord]:
    out = []
    for feat in data.get("features") or []:
        p = feat.get("properties") or {}
        coords = (feat.get("geometry") or {}).get("coordinates") or [None, None]
        origin = parse_time(p.get("time"))
        if origin is None or not p.get("publicID"):
            continue
        quality = str(p.get("quality") or "").lower()
        out.append(SourceRecord(
            source="geonet", source_id=str(p["publicID"]), origin_time=origin,
            lon=_f(coords[0]), lat=_f(coords[1]), depth_km=_f(p.get("depth")),
            magnitude=_f(p.get("magnitude")), region=p.get("locality"),
            status="deleted" if quality == "deleted" else (
                "reviewed" if quality == "best" else "preliminary"),
            url=f"https://www.geonet.org.nz/earthquake/{p['publicID']}",
            raw=feat))
    return out


# ---------------------------------------------------------------- GA (Australia)
def parse_ga(data: dict) -> list[SourceRecord]:
    out = []
    for feat in data.get("features") or []:
        p = feat.get("properties") or {}
        origin = _local_time(p.get("epicentral_time"), AEST)
        if origin is None or origin.year >= 2100:  # placeholder rows
            continue
        mag = next((_f(p.get(k)) for k in ("mw", "mww", "ms", "mb", "mla", "md")
                    if p.get(k) is not None), None)
        mag_type = next((k for k in ("mw", "mww", "ms", "mb", "mla", "md")
                         if p.get(k) is not None), None)
        out.append(SourceRecord(
            source="ga", source_id=str(p.get("event_id") or p.get("earthquake_id")),
            origin_time=origin, lat=_f(p.get("latitude")), lon=_f(p.get("longitude")),
            depth_km=_f(p.get("depth")), magnitude=mag, mag_type=mag_type,
            region=p.get("description"),
            status="reviewed" if p.get("evaluation_status") == "reviewed" else "preliminary",
            url=f"https://earthquakes.ga.gov.au/event/{p.get('event_id')}"
            if p.get("event_id") else None,
            updated_at=_local_time(p.get("event_modification_time"), AEST), raw=feat))
    return out


# ---------------------------------------------------------------- GFZ RSS
_GFZ_DESC = re.compile(
    r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(-?[\d.]+)\s+(-?[\d.]+)\s+([\d.]+)\s*km\s*(\w*)")
_GFZ_TITLE = re.compile(r"M\s*([\d.]+),\s*(.*)")


def parse_gfz_rss(text: str) -> list[SourceRecord]:
    out = []
    root = ET.fromstring(text)
    for item in root.iter("item"):
        title = item.findtext("title") or ""
        desc = item.findtext("description") or ""
        link = item.findtext("link") or ""
        m_desc, m_title = _GFZ_DESC.search(desc), _GFZ_TITLE.search(title)
        if not m_desc:
            continue
        origin = parse_time(m_desc.group(1))
        event_id = link.rsplit("id=", 1)[-1] if "id=" in link else link
        out.append(SourceRecord(
            source="gfz", source_id=event_id, origin_time=origin,
            lat=_f(m_desc.group(2)), lon=_f(m_desc.group(3)),
            depth_km=_f(m_desc.group(4)),
            magnitude=_f(m_title.group(1)) if m_title else None,
            region=m_title.group(2).strip() if m_title else None,
            status="reviewed" if m_desc.group(5) == "M" else "preliminary",
            url=link or None, raw={"title": title, "description": desc}))
    return out


# ---------------------------------------------------------------- EMSC
def parse_emsc_feature(feat: dict) -> SourceRecord | None:
    p = feat.get("properties") or {}
    coords = (feat.get("geometry") or {}).get("coordinates") or [None, None]
    origin = parse_time(p.get("time"))
    source_id = p.get("unid") or feat.get("id")
    if origin is None or not source_id:
        return None
    return SourceRecord(
        source="emsc", source_id=str(source_id), origin_time=origin,
        lat=_f(p.get("lat")) if p.get("lat") is not None else _f(coords[1]),
        lon=_f(p.get("lon")) if p.get("lon") is not None else _f(coords[0]),
        depth_km=_f(p.get("depth")), magnitude=_f(p.get("mag")),
        mag_type=p.get("magtype"), region=p.get("flynn_region"),
        status="preliminary",
        url=f"https://www.emsc-csem.org/Earthquake/earthquake.php?id={source_id}",
        updated_at=parse_time(p.get("lastupdate")), raw=feat)


def parse_emsc_message(msg: dict) -> SourceRecord | None:
    """SeismicPortal standing-order push: {action, data: Feature} (tolerant)."""
    data = msg.get("data") or msg
    if isinstance(data, dict) and data.get("type") == "Feature":
        return parse_emsc_feature(data)
    return None


# ---------------------------------------------------------------- P2P地震情報
def parse_p2p(msg: dict) -> SourceRecord | TsunamiBulletin | None:
    code = msg.get("code")
    if code == 551:  # JMA earthquake information
        eq = msg.get("earthquake") or {}
        hypo = eq.get("hypocenter") or {}
        origin = _local_time(eq.get("time"), JST)
        if origin is None:
            return None
        return SourceRecord(
            source="p2p", source_id=str(msg.get("id") or origin.isoformat()),
            origin_time=origin, lat=_f(hypo.get("latitude")),
            lon=_f(hypo.get("longitude")), depth_km=_f(hypo.get("depth")),
            magnitude=_f(hypo.get("magnitude")), mag_type="Mj",
            region=hypo.get("name"),
            status="reviewed" if (msg.get("issue") or {}).get("type") == "DetailScale"
            else "preliminary",
            updated_at=_local_time((msg.get("issue") or {}).get("time"), JST),
            raw=msg)
    if code == 556:  # EEW content
        eq = msg.get("earthquake") or {}
        hypo = eq.get("hypocenter") or {}
        origin = _local_time(eq.get("originTime") or eq.get("time"), JST)
        if origin is None or not hypo:
            return None
        return SourceRecord(
            source="p2p", source_id=f"eew-{msg.get('id') or origin.isoformat()}",
            origin_time=origin, lat=_f(hypo.get("latitude")),
            lon=_f(hypo.get("longitude")), depth_km=_f(hypo.get("depth")),
            magnitude=_f(hypo.get("magnitude")), mag_type="Mj",
            region=hypo.get("name"), status="preliminary", raw=msg)
    if code == 552:  # JMA tsunami forecast
        updated = _local_time((msg.get("issue") or {}).get("time") or msg.get("time"), JST)
        if updated is None:
            return None
        return TsunamiBulletin(
            source="p2p", source_id=str(msg.get("id") or updated.isoformat()),
            title="JMA tsunami forecast (P2P地震情報)", updated_at=updated, raw=msg)
    return None  # 554 detection chime, 555 areapeers, 561 user reports: ignore


# ---------------------------------------------------------------- Wolfx
def parse_wolfx(msg: dict) -> SourceRecord | None:
    kind = msg.get("type")
    if kind == "jma_eew" or ("EventID" in msg and "Hypocenter" in msg):
        origin = _local_time(msg.get("OriginTime"), JST)
        if origin is None or msg.get("isCancel"):
            return None
        return SourceRecord(
            source="wolfx", source_id=f"jma-{msg.get('EventID')}",
            origin_time=origin, lat=_f(msg.get("Latitude")),
            lon=_f(msg.get("Longitude")), depth_km=_f(msg.get("Depth")),
            magnitude=_f(msg.get("Magnitude") or msg.get("Magunitude")),
            mag_type="Mj", region=msg.get("Hypocenter"), status="preliminary",
            updated_at=_local_time(msg.get("AnnouncedTime"), JST), raw=msg)
    if kind == "cenc_eew" or ("EventID" in msg and "HypoCenter" in msg):
        origin = _local_time(msg.get("OriginTime"), CST)
        if origin is None:
            return None
        return SourceRecord(
            source="wolfx", source_id=f"cenc-{msg.get('EventID')}",
            origin_time=origin, lat=_f(msg.get("Latitude")),
            lon=_f(msg.get("Longitude")), depth_km=_f(msg.get("Depth")),
            magnitude=_f(msg.get("Magnitude")), region=msg.get("HypoCenter"),
            status="preliminary",
            updated_at=_local_time(msg.get("ReportTime"), CST), raw=msg)
    if kind in ("jma_eqlist", "cenc_eqlist"):
        return None  # list snapshots handled by parse_wolfx_list
    return None


def parse_wolfx_list(msg: dict) -> list[SourceRecord]:
    """cenc_eqlist snapshot: {No1: {...}, No2: {...}} (times UTC+8)."""
    out = []
    for value in msg.values():
        if not isinstance(value, dict) or "EventID" not in value:
            continue
        origin = _local_time(value.get("time"), CST)
        if origin is None:
            continue
        out.append(SourceRecord(
            source="wolfx", source_id=f"cenc-{value['EventID']}",
            origin_time=origin, lat=_f(value.get("latitude")),
            lon=_f(value.get("longitude")), depth_km=_f(value.get("depth")),
            magnitude=_f(value.get("magnitude")), region=value.get("location"),
            status="reviewed" if value.get("type") == "reviewed" else "preliminary",
            updated_at=_local_time(value.get("ReportTime"), CST), raw=value))
    return out


# ---------------------------------------------------------------- PTWC / NTWC Atom
_ATOM = {"a": "http://www.w3.org/2005/Atom"}


def parse_tsunami_atom(text: str, source: str = "ptwc") -> list[TsunamiBulletin]:
    out = []
    root = ET.fromstring(text)
    feed_title = (root.findtext("a:title", default="", namespaces=_ATOM) or "").strip()
    for entry in root.findall("a:entry", _ATOM):
        title = (entry.findtext("a:title", default="", namespaces=_ATOM) or "").strip()
        updated = parse_time(entry.findtext("a:updated", namespaces=_ATOM))
        entry_id = (entry.findtext("a:id", default="", namespaces=_ATOM) or "").strip()
        summary = (entry.findtext("a:summary", default="", namespaces=_ATOM) or "").strip()
        link = None
        for link_el in entry.findall("a:link", _ATOM):
            if link_el.get("rel") in (None, "alternate"):
                link = link_el.get("href")
        if updated is None:
            continue
        out.append(TsunamiBulletin(
            source=source, source_id=entry_id or f"{title}-{updated.isoformat()}",
            title=f"{feed_title}: {title}".strip(": "), updated_at=updated,
            summary=summary[:2000], url=link, raw={"title": title}))
    return out


# ---------------------------------------------------------------- BoM RSS (opt-in)
def parse_bom_rss(text: str) -> list[TsunamiBulletin]:
    out = []
    root = ET.fromstring(text)
    for item in root.iter("item"):
        title = item.findtext("title") or ""
        if "tsunami" not in title.lower():
            continue
        updated = parse_time(item.findtext("pubDate")) or _rfc822(item.findtext("pubDate"))
        if updated is None:
            continue
        out.append(TsunamiBulletin(
            source="bom", source_id=item.findtext("guid") or title,
            title=title.strip(), updated_at=updated,
            summary=(item.findtext("description") or "")[:2000],
            url=item.findtext("link"), raw={"title": title}))
    return out


def _rfc822(text):
    if not text:
        return None
    from email.utils import parsedate_to_datetime
    try:
        return parsedate_to_datetime(text).astimezone(UTC)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- Taiwan CWA (optional)
def parse_cwa(data: dict) -> list[SourceRecord]:
    out = []
    records = (data.get("records") or {}).get("Earthquake") or []
    for eq in records:
        info = eq.get("EarthquakeInfo") or {}
        epi = info.get("Epicenter") or {}
        origin = parse_time(info.get("OriginTime"))
        if origin is None:
            continue
        out.append(SourceRecord(
            source="cwa", source_id=str(eq.get("EarthquakeNo") or origin.isoformat()),
            origin_time=origin, lat=_f(epi.get("EpicenterLatitude")),
            lon=_f(epi.get("EpicenterLongitude")),
            depth_km=_f(info.get("FocalDepth")),
            magnitude=_f((info.get("EarthquakeMagnitude") or {}).get("MagnitudeValue")),
            region=epi.get("Location"), status="reviewed",
            url=eq.get("Web"), raw=eq))
    return out
