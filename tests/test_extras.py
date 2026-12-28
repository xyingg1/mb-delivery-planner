"""Tolls, fair sharing, whole-day planning and delivery confirmation."""
import base64
from collections import Counter
from datetime import date

import pytest

from mb_planner import server
from mb_planner.data import load_network
from mb_planner.gps import GpsStore
from mb_planner.plan import build_plan
from mb_planner.proofs import ProofError, ProofStore
from mb_planner.sharing import _history, recent_trips
from mb_planner.tolls import leg_toll, load_table
from mb_planner.travel import build_travel

PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n" + b"0" * 60).decode()
JPG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + b"0" * 60).decode()
TRIP = {"truck": "T012", "date": "2026-02-04", "carrier": "LP-B", "stops": [
    {"name": "HSS Kinrara", "lat": 3.0, "lon": 101.6, "cars": ["E 200"]}, {"name": "CCB Cheras", "lat": 3.1, "lon": 101.7, "cars": ["C 200"]}]}


def test_toll_estimate_and_price_table(tmp_path):
    assert leg_toll("A", "B", 9.9, {}) == 0
    assert leg_toll("A", "B", 100, {}) == pytest.approx(21.76)
    f = tmp_path / "t.csv"
    f.write_text("from_id,to_id,toll_rm\nD2,hss-08,31.50\nD2,ccb-07,\n")
    t = load_table(str(f))
    assert t == {("D2", "hss-08"): 31.5, ("hss-08", "D2"): 31.5} and leg_toll("hss-08", "D2", 100, t) == 31.5


def test_tolls_never_change_the_plan_cost():
    p = server.api_plan({"date": "2026-02-04", "depot": "D2"})
    assert p["metrics"]["total_cost_rm"] == 1423.42 and p["tolls"]["plan_rm"] > 0 and not p["tolls"]["included_in_cost"]
    assert p["fair_share"] is None


def test_fair_sharing_stays_within_five_percent_and_valid():
    net = load_network(); tr = build_travel(net)
    for d, dep in (("2026-02-04", "D2"), ("2025-06-10", "D4"), ("2025-03-12", "D1"), ("2025-09-15", "D8")):
        day = date.fromisoformat(d)
        a = build_plan(net, day, dep, travel=tr)
        if not a["trips"]:
            continue
        b = build_plan(net, day, dep, travel=tr, fair_recent=recent_trips(day, dep))
        assert b["metrics"]["hard_violations"] == 0 and b["metrics"]["assigned_orders"] == a["metrics"]["assigned_orders"]
        assert b["metrics"]["total_cost_rm"] <= a["metrics"]["total_cost_rm"] * 1.05 + 0.01


def test_fair_history_covers_every_trip_and_spreads_work():
    n = Counter(t for ts in _history().values() for t in ts)
    assert sum(n.values()) == 3754 and len(n) == 28 and n["T012"] == 343


def test_whole_day_matches_single_depot_plans():
    day = server.api_day({"date": "2024-02-06"})["plans"]
    assert len(day) >= 4
    for p in day:
        q = server.api_plan({"date": "2024-02-06", "depot": p["scenario"]["depot_id"]})
        assert q["metrics"] == p["metrics"] and [t["truck_id"] for t in q["trips"]] == [t["truck_id"] for t in p["trips"]]


def test_delivery_needs_name_and_signature_and_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "GPS", GpsStore(str(tmp_path / "g")))
    monkeypatch.setattr(server, "PROOFS", ProofStore(str(tmp_path / "p")))
    k = server.GPS.create(TRIP)["key"]
    call = server.PHONE_ROUTES["/api/gps/proof"]
    for bad in ({"name": "", "sign": PNG}, {"name": "Aina"}, {"name": "Aina", "sign": "data:text/html;base64,AAAA"},
                {"name": "Aina", "sign": PNG, "photo": "nonsense"}):
        with pytest.raises(ProofError):
            call({"key": k, "stop": 0, **bad})
    with pytest.raises(server.BadRequest):
        server.PHONE_ROUTES["/api/gps/event"]({"key": k, "stop": 0, "kind": "delivered"})
    r = call({"key": k, "stop": 0, "name": "  Aina  Rahman ", "sign": PNG, "photo": JPG, "note": "ok"})
    assert r["name"] == "Aina Rahman" and r["has_photo"] and "sign" not in r
    with pytest.raises(ProofError):
        call({"key": k, "stop": 0, "name": "Someone else", "sign": PNG})
    s = server.GPS.live()["sessions"][0]
    assert s["events"][0]["kind"] == "delivered" and s["events"][0]["by"] == "Aina Rahman"
    server.GPS.delete(k)                                           # positions go, the proof stays
    again = ProofStore(str(tmp_path / "p"))
    assert again.get(again.list()[0]["id"])["sign"] == PNG
    with pytest.raises(ProofError):
        again.get("../../etc/passwd")


def test_closed_trip_cannot_be_signed(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "GPS", GpsStore(str(tmp_path / "g")))
    monkeypatch.setattr(server, "PROOFS", ProofStore(str(tmp_path / "p")))
    k = server.GPS.create(TRIP)["key"]; server.GPS.end(k)
    with pytest.raises(ValueError):
        server.PHONE_ROUTES["/api/gps/proof"]({"key": k, "stop": 0, "name": "Aina", "sign": PNG})


def test_waiting_a_day_saves_and_the_agreed_move_plans_cleanly(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AUDIT", str(tmp_path))
    p = server.api_plan({"date": "2026-02-04", "depot": "D3"})
    tip = server.api_combine({"plan": p})["trips"]["T003"]
    assert tip["next_date"] == "2026-02-06" and tip["saving_rm"] > 1000
    ids = [o for t in p["trips"] for s in t["stops"] for o in s["order_ids"]]
    q = {"depot": "D3", "moves": {o: tip["next_date"] for o in ids}}
    before = server.api_plan({"date": "2026-02-06", "depot": "D3"})
    after = server.api_plan({"date": "2026-02-06", **q})
    left = server.api_plan({"date": "2026-02-04", **q})
    assert left["metrics"]["requested_orders"] == 0 and after["metrics"]["assigned_orders"] == before["metrics"]["assigned_orders"] + 1
    saved = p["metrics"]["total_cost_rm"] + before["metrics"]["total_cost_rm"] - after["metrics"]["total_cost_rm"]
    assert saved == pytest.approx(tip["saving_rm"], abs=0.02) and after["metrics"]["hard_violations"] == 0
    assert server.api_approve({"plan": after})["approved"]
    assert server.api_combine({"plan": after})["trips"][after["trips"][0]["truck_id"]] is None      # not moved twice
    with pytest.raises(server.BadRequest):
        server.api_plan({"date": "2026-02-03", "depot": "D3", "moves": {ids[0]: "2026-02-03"}})


def test_urgent_cars_are_never_asked_to_wait():
    from mb_planner.combine import suggest
    net = server.NET
    o = next(o for o in net.orders if o.priority == 1)
    assert suggest(net, server.TRAVEL, o.day, o.depot_id, [o.order_id], 9999) is None


def _fake_google(url, body, headers):
    from datetime import datetime
    from mb_planner.travel import haversine_km
    assert datetime.fromisoformat(body["departureTime"]).timestamp() > datetime.now().timestamp()     # Google refuses past times
    p = [w["waypoint"]["location"]["latLng"] for w in body["origins"]]
    km = lambda i, j: haversine_km(p[i]["latitude"], p[i]["longitude"], p[j]["latitude"], p[j]["longitude"]) * 1.4
    return [{"originIndex": i, "destinationIndex": j, "distanceMeters": int(1000 * km(i, j)), "duration": f"{int(80 * km(i, j))}s",
             "condition": "ROUTE_EXISTS"} for i in range(len(p)) for j in range(len(p))]


def test_plan_with_live_traffic_can_be_approved_and_recovered(tmp_path, monkeypatch):
    from mb_planner import live
    monkeypatch.setattr(server, "AUDIT", str(tmp_path))
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "k")
    monkeypatch.setattr(live.google_legs, "__defaults__", (None, _fake_google))
    monkeypatch.setattr(live, "metmy_speed_factors", lambda *a, **k: ({"ccb-05": 0.85}, "metmy_forecast"))
    p = server.api_plan({"date": "2026-02-04", "depot": "D2", "live": True})
    assert p["data_provenance"]["traffic"].startswith("google_routes_traffic_aware (expected traffic for Wednesday")
    assert p["metrics"]["hard_violations"] == 0 and server.api_check({"plan": p})["hard_violations"] == 0
    assert server.api_approve({"plan": p})["approved"]
    assert server.api_delay({"plan": p, "trip_id": p["trips"][0]["trip_id"], "stop": 1, "minutes": 60})["updated_stops"]


def test_google_error_text_reaches_the_planner():
    import io
    from datetime import datetime
    from urllib.error import HTTPError
    from mb_planner.live import google_legs
    def post(*a):
        raise HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b'{"error":{"message":"Routes API has not been used in project 1"}}'))
    legs, prov = google_legs(server.TRAVEL, ["D2", "hss-04"], datetime(2026, 2, 4, 8), api_key="k", post=post)
    assert not legs and "Routes API has not been used" in prov
