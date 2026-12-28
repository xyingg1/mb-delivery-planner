import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from mb_planner import gps, server

TRIP = {"uid": "OPT-1|OPT-001", "truck": "T012", "date": "2026-02-04", "depart": 561,
        "stops": [{"dealer": "ccb-04", "lat": 3.087, "lon": 101.573}, {"dealer": "hss-04", "lat": 3.055, "lon": 101.656}]}


def test_formats_and_units():
    now = 1_800_000_000
    assert gps.parse_time("1700000000") == gps.parse_time(1700000000000) == gps.parse_time("2023-11-14T22:13:20Z") == 1700000000
    assert gps.parse_time(now + 9999, now) == now + 5
    key, f = gps.parse_osmand({"id": "K", "lat": "3.1", "lon": "101.6", "timestamp": "1700000000", "speed": "10", "accuracy": "8"})
    assert key == "K" and f["kmh"] == 18.5 and f["acc"] == 8
    key, f = gps.parse_osmand({"device_id": "K", "location": {"timestamp": "2023-11-14T22:13:20.000Z",
                               "coords": {"latitude": 3.1, "longitude": 101.6, "speed": 10, "accuracy": 5, "heading": -1}}})
    assert key == "K" and f["kmh"] == 36.0 and f["hdg"] is None
    for bad in ({"lat": 91, "lon": 0}, {"lat": "x", "lon": 1}, {"lat": 0, "lon": 0}, {"lat": float("nan"), "lon": 1}):
        with pytest.raises(gps.GpsError):
            gps.make_fix(**bad)


def test_store_survives_restart(tmp_path):
    st = gps.GpsStore(str(tmp_path))
    k = st.create(TRIP)["key"]
    t = time.time()
    fx = [gps.make_fix(3.1, 101.6, t - 20), gps.make_fix(3.11, 101.6, t - 10)]
    assert st.add(k.lower(), fx) == {"saved": 2}
    assert st.add(k, fx) == {"saved": 0}                                  # repeats ignored
    assert st.event(k, 0, "delivered") == {"saved": 1} and st.event(k, 0, "delivered") == {"saved": 0}
    with pytest.raises(gps.GpsError):
        st.event(k, 9, "delivered")
    with open(tmp_path / f"{k}.jsonl", "a") as f:
        f.write('{"fix": {"la')                                           # crash while writing
    again = gps.GpsStore(str(tmp_path)).live()["sessions"][0]
    assert len(again["fixes"]) == 2 and again["events"][0]["kind"] == "delivered" and again["trip"]["truck"] == "T012"
    part = st.live({k: 1})["sessions"][0]
    assert len(part["fixes"]) == 1 and "trip" not in part
    k2 = st.create(TRIP)["key"]                                           # pairing again closes the first phone
    with pytest.raises(gps.GpsError):
        st.add(k, [gps.make_fix(3.2, 101.6)])
    st.delete(k2)
    assert not os.path.exists(tmp_path / f"{k2}.jsonl")


def test_old_logs_are_deleted(tmp_path):
    st = gps.GpsStore(str(tmp_path))
    k = st.create(TRIP)["key"]
    st.s[k]["created"] -= (gps.KEEP_DAYS + 1) * 86400                    # also while the server keeps running
    assert st.live()["sessions"] == [] and not (tmp_path / f"{k}.jsonl").exists()
    p = tmp_path / f"{st.create(TRIP)['key']}.jsonl"
    old = time.time() - (gps.KEEP_DAYS + 1) * 86400
    os.utime(p, (old, old))
    assert gps.GpsStore(str(tmp_path)).s == {} and not p.exists()


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "GPS", gps.GpsStore(str(tmp_path)))
    monkeypatch.setattr(server, "PUBLIC_URL", "http://192.168.1.5:8000")
    h = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=h.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{h.server_port}"
    h.shutdown()


def call(url, body=None, headers=None, raw=None):
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers or {}), timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_phone_to_console(base):
    code, b = call(base + "/api/gps/session", {"trip": TRIP})
    s = json.loads(b)
    k = s["key"]
    assert code == 200 and json.loads(call(base + "/api/gps/live", {})[1])["phone_url"] == "http://192.168.1.5:8000"
    assert json.loads(call(base + "/api/gps/trip", {"key": k})[1])["trip"]["truck"] == "T012"
    now = time.time()
    assert call(base + "/api/gps/fix", {"key": k, "fixes": [{"lat": 3.07, "lon": 101.52, "ts": now - 30, "kmh": 40}]})[0] == 200
    assert call(base + f"/gps?id={k}&lat=3.08&lon=101.53&timestamp={int(now - 20)}&speed=20")[0] == 200
    assert call(base + "/gps", raw=f"id={k}&lat=3.085&lon=101.55&timestamp={int(now - 10)}".encode())[0] == 200
    js = {"device_id": k, "location": {"timestamp": int(now * 1000), "coords": {"latitude": 3.086, "longitude": 101.56}}}
    assert call(base + "/gps", js)[0] == 200
    fx = json.loads(call(base + "/api/gps/live", {})[1])["sessions"][0]["fixes"]
    assert [f["src"] for f in fx] == ["phone", "tracking app", "tracking app", "tracking app"]
    assert call(base + "/gps?id=WRONG&lat=3&lon=101")[0] == 400
    assert call(base + "/api/gps/fix", {"key": k, "fixes": [{"lat": 999, "lon": 1}]})[0] == 400
    assert call(base + "/api/gps/end", {"key": k})[0] == 200
    assert call(base + "/api/gps/trip", {"key": k})[0] == 400


@pytest.mark.parametrize("hdr", [{"Host": "192.168.1.5:8000"}, {"Host": "abc.trycloudflare.com"},
                                 {"X-Forwarded-For": "1.2.3.4"}, {"Origin": "https://evil.example"}])
def test_other_devices_reach_only_the_driver_page(base, hdr):
    for path in ("/", "/data.json", "/api/config", "/map/roads.json", "/vendor/leaflet/leaflet.js"):
        assert call(base + path, headers=hdr)[0] == 403, path
    for path in ("/api/plan", "/api/gps/live", "/api/gps/session", "/api/gps/delete", "/api/approve"):
        assert call(base + path, {}, headers=hdr)[0] == 403, path
    assert call(base + "/driver", headers=hdr)[0] == 200
    assert call(base + "/api/gps/trip", {"key": "NOPE"}, headers=hdr)[0] == 400
