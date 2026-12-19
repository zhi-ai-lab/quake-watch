import json
from pathlib import Path

from quake_watch.sources import parsers

FIX = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIX / name).read_text())


def test_usgs():
    recs = parsers.parse_usgs(load("usgs.json"))
    assert recs and recs[0].source == "usgs" and recs[0].verified
    assert recs[0].magnitude is not None and recs[0].lat is not None


def test_geonet_deleted_filtered_by_status():
    recs = parsers.parse_geonet(load("geonet.json"))
    assert any(r.status == "deleted" for r in recs)


def test_ga_placeholder_and_magnitude():
    recs = parsers.parse_ga(load("ga.json"))
    assert recs and all(r.origin_time.year < 2100 for r in recs)
    assert recs[0].magnitude is not None


def test_gfz_rss():
    recs = parsers.parse_gfz_rss((FIX / "gfz_rss.xml").read_text())
    assert len(recs) == 1
    assert recs[0].source_id == "gfz2026zack" and recs[0].magnitude == 4.9
    assert recs[0].region == "Southeastern Afghanistan"


def test_emsc_message():
    msg = {"action": "create", "data": {"type": "Feature", "id": "20261218_0000312",
           "geometry": {"type": "Point", "coordinates": [-78.0596, 7.3185, -10.0]},
           "properties": {"time": "2026-12-18T23:39:17.0Z", "flynn_region": "PANAMA",
                          "lat": 7.3185, "lon": -78.0596, "depth": 10.0, "mag": 4.3,
                          "magtype": "m", "unid": "20261218_0000312",
                          "lastupdate": "2026-12-18T23:43:28.465155Z"}}}
    rec = parsers.parse_emsc_message(msg)
    assert rec and rec.magnitude == 4.3 and rec.region == "PANAMA"


def test_p2p_551_jst_converted():
    msg = {"code": 551, "id": "abc", "issue": {"type": "DetailScale",
           "time": "2026/12/19 08:30:06"},
           "earthquake": {"time": "2026/12/19 08:27:00",
                          "hypocenter": {"name": "福井県嶺北", "latitude": 35.9,
                                         "longitude": 136.6, "depth": 10,
                                         "magnitude": 2.4}}}
    rec = parsers.parse_p2p(msg)
    assert rec.status == "reviewed" and rec.verified
    assert rec.origin_time.hour == 23  # 08:27 JST = 23:27 UTC previous day
    assert parsers.parse_p2p({"code": 555}) is None  # areapeers ignored


def test_wolfx_jma_and_cenc():
    jma = {"type": "jma_eew", "EventID": "20261219001232", "Serial": 6,
           "AnnouncedTime": "2026/12/19 00:13:20", "OriginTime": "2026/12/19 00:12:20",
           "Hypocenter": "青森県東方沖", "Latitude": 41.0, "Longitude": 141.7,
           "Magnitude": 4.5, "Depth": 80, "isCancel": False}
    rec = parsers.parse_wolfx(jma)
    assert rec.source_id == "jma-20261219001232" and rec.magnitude == 4.5
    cenc = {"type": "cenc_eew", "EventID": "202612160254.0001",
            "ReportTime": "2026-12-16 02:54:10", "OriginTime": "2026-12-16 02:54:10",
            "HypoCenter": "新疆克孜勒苏州乌恰县", "Latitude": 39.673,
            "Longitude": 74.084, "Magnitude": 4.0, "Depth": 5}
    rec = parsers.parse_wolfx(cenc)
    assert rec.origin_time.hour == 18  # 02:54 CST = 18:54 UTC previous day


def test_wolfx_cenc_list():
    msg = {"No1": {"type": "reviewed", "EventID": "CD.1", "time": "2026-12-19 03:05:07",
                   "ReportTime": "2026-12-19 03:10:52", "location": "西藏那曲市巴青县",
                   "magnitude": "3.0", "depth": "10", "latitude": "32.31",
                   "longitude": "93.87"}}
    recs = parsers.parse_wolfx_list(msg)
    assert len(recs) == 1 and recs[0].magnitude == 3.0


def test_tsunami_atom():
    items = parsers.parse_tsunami_atom((FIX / "ptwc_atom.xml").read_text())
    assert len(items) == 1 and "GUGUAN" in items[0].title


def test_ga_times_are_aest_not_utc():
    data = {"features": [{"properties": {
        "event_id": "ga-test", "epicentral_time": "2026-12-19T08:54:42.407Z",
        "latitude": 43.99, "longitude": 147.53, "depth": 42.0, "mb": 7.1,
        "description": "Kuril Islands", "evaluation_status": "reviewed"}}]}
    rec = parsers.parse_ga(data)[0]
    assert rec.origin_time.hour == 22  # 08:54 AEST Dec 19 = 22:54 UTC Dec 18
    assert rec.origin_time.day == 18
