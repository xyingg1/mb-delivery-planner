import copy
import json
import os
import random
import threading
import urllib.request
from dataclasses import replace
from datetime import date

import pytest

from mb_planner import disruption as D
from mb_planner.data import DATA_DIR, check_inputs, load_network, load_orders_csv
from mb_planner.live import apply_legs, google_legs, parse_google_matrix, parse_metmy, metmy_speed_factors, road_route, parse_osrm_table, osrm_legs, decode_polyline, google_route
from mb_planner.plan import build_plan, plan_day
from mb_planner.scenarios import run_scenarios
from mb_planner.travel import build_travel
from mb_planner.validate import check_plan

HERE = os.path.dirname(os.path.abspath(__file__))
TEAM = os.path.join(HERE, "team_outputs")
DAY = date(2026, 2, 4)


@pytest.fixture(scope="module")
def net():
    return load_network()


@pytest.fixture(scope="module")
def travel(net):
    return build_travel(net)


@pytest.fixture(scope="module")
def team_plan(net, travel):
    return build_plan(net, DAY, "D2", travel=travel, max_stops=4, min_buffer=0)  # team settings: 4 stops, no buffer rule


@pytest.fixture(scope="module")
def best_plan(net, travel):
    return build_plan(net, DAY, "D2", travel=travel)


# ---------- reproduces the team's outputs ----------

def test_inputs_clean(net):
    assert net.issues == []
    assert len(net.orders) == 6974 and len(net.trucks) == 84 and len(net.dealers) == 28


def test_reproduces_team_optimised_plan(team_plan):
    team = json.load(open(os.path.join(TEAM, "D2_optimised_plan.json")))
    m, tm = team_plan["metrics"], team["metrics"]
    for k in ("requested_orders", "assigned_orders", "trucks_used", "dealers_served", "total_distance_km", "total_cost_rm"):
        assert m[k] == tm[k], k
    assert team_plan["solver"][0]["candidate_routes"] == team["solver"][0]["candidate_routes"] == 600
    assert team_plan["solver"][0]["solver_optimal"]
    ours = [(t["truck_id"], [s["dealer_id"] for s in t["stops"]]) for t in team_plan["trips"]]
    theirs = [(t["truck_id"], [s["dealer_id"] for s in t["stops"]]) for t in team["trips"]]
    assert sorted(ours) == sorted(theirs)


def test_reproduces_team_pricing(team_plan):
    team = json.load(open(os.path.join(TEAM, "D2_optimised_plan.json")))["pricing_comparison"]
    pc = team_plan["pricing_comparison"]
    for k in ("routing_savings_rm", "routing_savings_pct", "tariff_change_rm", "total_zone_to_optimised_rm"):
        assert pc[k] == team[k], k
    for k in ("zone_tariff_reference", "per_km_reference", "per_km_optimised"):
        assert pc[k]["cost_rm"] == team[k]["cost_rm"], k


def test_keeps_team_schema(team_plan):
    team = json.load(open(os.path.join(TEAM, "D2_optimised_plan.json")))
    assert set(team) <= set(team_plan)
    assert set(team["trips"][0]) <= set(team_plan["trips"][0])
    assert set(team["trips"][0]["stops"][0]) <= set(team_plan["trips"][0]["stops"][0])
    assert set(team["metrics"]) <= set(team_plan["metrics"])


def test_no_stop_limit_is_cheaper(team_plan, best_plan):
    assert best_plan["metrics"]["total_cost_rm"] == 1423.42
    assert best_plan["metrics"]["trucks_used"] == 1
    assert best_plan["metrics"]["total_cost_rm"] < team_plan["metrics"]["total_cost_rm"]
    assert best_plan["metrics"]["min_delay_buffer_minutes"] >= 30


def test_explanation_present(best_plan):
    assert any("Independent check: every rule passed" in s for s in best_plan["explanation"])


# ---------- independent checker catches mistakes ----------

@pytest.mark.parametrize("mutate,code", [
    (lambda p: p["trips"][0]["stops"][0].update(service_start="2026-02-04T07:00:00"), "early"),
    (lambda p: p["trips"][0]["stops"][-1].update(service_start="2026-02-04T23:00:00"), "late"),
    (lambda p: p["trips"][0]["cost"].update(total_rm=1.0), "cost_mismatch"),
    (lambda p: p["trips"][0].update(total_distance_km=1.0), "distance_mismatch"),
    (lambda p: p["trips"].append(copy.deepcopy(p["trips"][0])), "truck_reused"),
    (lambda p: p["trips"][0]["stops"].pop(), "order_missing"),
    (lambda p: p["trips"][0].update(truck_id="T001"), "wrong_depot"),
    (lambda p: p["trips"][0].update(departure_time="2026-02-04T08:00:00"), "loading_time"),
])
def test_checker_catches(net, travel, best_plan, mutate, code):
    p = copy.deepcopy(best_plan)
    mutate(p)
    codes = {v["code"] for v in check_plan(p, net, travel)["violations"]}
    assert code in codes


def test_checker_catches_overload(net, travel, best_plan):
    p = copy.deepcopy(best_plan)
    p["trips"][0]["truck_id"] = "T008"           # D2 closed carrier with 5 slots; route has 6 cars
    codes = {v["code"] for v in check_plan(p, net, travel)["violations"]}
    assert "over_units" in codes


# ---------- robustness ----------

def test_impossible_order_is_reported_not_crashed(net, travel):
    o = net.orders_on(DAY, "D2")
    bad = replace(o[0], order_id="BAD1", win_start=7 * 60, win_end=7 * 60 + 10)  # window before cars are ready
    p = build_plan(net, DAY, "D2", orders=o + [bad], travel=travel)
    un = {u["order_id"]: u for u in p["unassigned_orders"]}
    assert "BAD1" in un and un["BAD1"]["reason"] and un["BAD1"]["recommended_action"]
    assert p["metrics"]["assigned_orders"] == 6 and p["metrics"]["hard_violations"] == 0


def test_no_trucks_left(net, travel):
    ex = tuple(t.truck_id for t in net.trucks_at("D2"))
    p = build_plan(net, DAY, "D2", travel=travel, exclude_trucks=ex)
    assert p["metrics"]["assigned_orders"] == 0 and len(p["unassigned_orders"]) == 6


def test_dealer_daily_limit(net, travel):
    o = net.orders_on(DAY, "D2")
    lim = net.dealers["hss-05"].daily_limit
    extra = [replace(o[1], order_id=f"X{i}") for i in range(lim + 2)]   # hss-05 orders
    plans = plan_day(net, DAY, travel, orders=o + extra, depots=["D2"])
    p = plans["D2"]
    deferred = [u for u in p["unassigned_orders"] if "daily limit" in u["reason"]]
    planned_hss05 = sum(len(s["order_ids"]) for t in p["trips"] for s in t["stops"] if s["dealer_id"] == "hss-05")
    assert planned_hss05 <= lim and deferred
    assert p["metrics"]["hard_violations"] == 0


def test_closed_carrier_rule(net, travel):
    p = build_plan(net, DAY, "D2", travel=travel, closed_models=["AMG"])
    rule_cars = {o.order_id for o in net.orders_on(DAY, "D2") if "AMG" in o.model}
    for t in p["trips"]:
        if any(oid in rule_cars for s in t["stops"] for oid in s["order_ids"]):
            assert t["truck_type"] == "closed_car_carrier"
    assert p["metrics"]["hard_violations"] == 0


def test_input_checks(net):
    o = net.orders_on(DAY, "D2")
    bad = [o[0], o[0], replace(o[1], order_id="Z1", dealer_id="nope"), replace(o[2], order_id="Z2", win_end=0)]
    codes = {i["code"] for i in check_inputs(net, bad)}
    assert {"duplicate_order", "unknown_dealer", "bad_window"} <= codes


# ---------- every day in the history (sample here; full run in replay) ----------

def test_random_days_all_rules(net, travel):
    rng = random.Random(1)
    for day in rng.sample(net.days(), 40):
        for dep, p in plan_day(net, day, travel).items():
            m, ref = p["metrics"], p["pricing_comparison"]["per_km_reference"]
            assert m["hard_violations"] == 0, (day, dep, p["validation"]["violations"])
            assert ref["hard_violations"] == 0
            assert m["assigned_orders"] >= ref["assigned_orders"]
            assert m["total_cost_rm"] <= ref["cost_rm"] + 0.01
            assert all(s["solver_optimal"] for s in p["solver"])


def test_scenarios(net, travel):
    sc = run_scenarios(net, travel, DATA_DIR)
    assert len(sc) >= 10
    for s in sc:
        assert s["summary"]["optimised"]["hard_violations"] == 0, s["id"]
        assert s["summary"]["saving_rm"] >= -0.01, s["id"]


# ---------- monitoring and recovery ----------

def test_team_traffic_replay_matches(net, travel, team_plan):
    team = json.load(open(os.path.join(TEAM, "traffic_replay_result.json")))
    r = D.delay_replay(team_plan, net, travel, "OPT-001", 1, 30, "2026-02-04T08:30:00")
    assert r["status"] == team["status"] == "no_window_violations_detected"
    assert set(team) <= set(r)
    assert r["approval_required"] and not r["applied"]


def test_delay_recovery_reduces_lateness(net, travel, best_plan):
    r = D.delay_replay(best_plan, net, travel, "OPT-001", 2, 60)
    keep = next(o for o in r["recovery_options"] if o["option"] == "keep_and_notify")
    rec = r["recovery_options"][0]
    assert rec["late_orders"] <= keep["late_orders"]
    assert r["dealer_notifications"]


def test_breakdown_before_departure(net, travel, best_plan):
    r = D.breakdown(best_plan, net, travel, "OPT-001", "2026-02-04T08:00:00")
    assert r["recommended_option"] == "replan_on_free_trucks"
    assert r["recovery_options"][0]["late_orders"] == 0


def test_breakdown_en_route(net, travel, best_plan):
    r = D.breakdown(best_plan, net, travel, "OPT-001", "2026-02-04T10:30:00")
    assert r["recovery_options"] and r["approval_required"]


def test_live_status_alerts(net, travel, best_plan):
    s = D.live_status(best_plan, net, travel, "2026-02-04T10:00:00", {"OPT-001": (3, 40)})
    assert s["alerts"]


def test_weather_event(net, travel, best_plan):
    r = D.travel_event(best_plan, net, travel, "weather", ["D2", "hss-05"], 0.6)
    assert r["replanned_metrics"]["hard_violations"] == 0


# ---------- live adapters fail safe ----------

def test_google_without_key(travel, monkeypatch):
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    legs, prov = google_legs(travel, ["D2", "hss-04"], None)
    assert legs == {} and "no GOOGLE_MAPS_API_KEY" in prov


def test_google_network_error(travel):
    def boom(*a, **k):
        raise OSError("offline")
    legs, prov = google_legs(travel, ["D2", "hss-04"], __import__("datetime").datetime(2026, 2, 4, 8), api_key="x", post=boom)
    assert legs == {} and "unavailable" in prov


def test_google_parse_and_apply(travel):
    reply = [{"originIndex": 0, "destinationIndex": 1, "distanceMeters": 21000, "duration": "1500s", "condition": "ROUTE_EXISTS"},
             {"originIndex": 1, "destinationIndex": 0, "distanceMeters": 20500, "duration": "1400s"},
             {"originIndex": 0, "destinationIndex": 0, "duration": "0s"}]
    legs = parse_google_matrix(reply, ["D2", "hss-04"])
    t2 = apply_legs(travel, legs)
    assert t2.minutes("D2", "hss-04") == 25.0 and t2.km("D2", "hss-04") == 21.0
    assert travel.minutes("D2", "hss-04") != 25.0      # original untouched


def test_weather_parse_and_fail_safe():
    recs = [{"location": {"location_name": "Kinrara"}, "morning_forecast": "Tiada hujan", "afternoon_forecast": "Ribut petir di beberapa tempat"},
            {"location": {"location_name": "Cheras"}, "morning_forecast": "Tiada hujan", "afternoon_forecast": "Tiada hujan"}]
    f = parse_metmy(recs, {"hss-04": "Kinrara", "ccb-05": "Cheras"})
    assert f == {"hss-04": 0.7}

    def boom(url):
        raise TimeoutError()
    f, prov = metmy_speed_factors(DAY, {"hss-04": "Kinrara"}, get=boom)
    assert f == {} and "unavailable" in prov


# ---------- local server ----------

def test_server_end_to_end():
    from http.server import ThreadingHTTPServer
    from mb_planner.server import Handler
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{httpd.server_port}"

    def post(path, body):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    try:
        with urllib.request.urlopen(base + "/api/health", timeout=10) as r:
            assert json.loads(r.read())["ok"]
        code, plan = post("/api/plan", {"date": "2026-02-04", "depot": "D2"})
        assert code == 200 and plan["metrics"]["total_cost_rm"] == 1423.42
        code, r = post("/api/delay", {"plan": plan, "trip_id": "OPT-001", "stop": 2, "minutes": 60})
        assert code == 200 and r["recovery_options"]
        code, r = post("/api/check", {"plan": plan})
        assert code == 200 and r["hard_violations"] == 0
        code, r = post("/api/plan", {"date": "2026-02-04", "depot": "D99"})
        assert code == 400
        csv_text = open(os.path.join(DATA_DIR, "demo_D2_2026-02-04.csv"), encoding="utf-8-sig").read()
        code, p2 = post("/api/plan", {"date": "2026-02-04", "depot": "D2", "orders_csv": csv_text, "max_stops": 4})
        assert code == 200 and p2["metrics"]["total_cost_rm"] == 2636.31
        code, r = post("/api/plan", {"date": "2026-02-04", "depot": "D2", "orders_csv": "a,b\n1,2"})
        assert code == 400 and "missing columns" in r["error"]
        with urllib.request.urlopen(base + "/api/config", timeout=10) as r:
            assert json.loads(r.read())["map_styles"]
        with urllib.request.urlopen(base + "/vendor/leaflet/leaflet.js", timeout=10) as r:
            assert r.status == 200
        for bad in ("/vendor/../../mb_planner/server.py", "/vendor/%2e%2e/%2e%2e/data/orders.csv"):
            try:
                urllib.request.urlopen(base + bad, timeout=10)
                assert False, bad
            except urllib.error.HTTPError as e:
                assert e.code == 404
        code, r = post("/api/road", {"points": [[3.066, 101.518]]})
        assert code == 400
        code, r = post("/api/road", {"points": [[3.066, 101.518], [3.055, 101.656]]})
        assert code == 200 and ("coords" in r)
    finally:
        httpd.shutdown()


def test_osrm_route_and_fail_safe():
    reply = {"code": "Ok", "routes": [{"distance": 21500, "duration": 1500,
             "geometry": {"coordinates": [[101.518, 3.066], [101.60, 3.06], [101.656, 3.055]]}}]}
    r = road_route([[3.066, 101.518], [3.055, 101.656]], get=lambda url: reply)
    assert r["km"] == 21.5 and r["minutes"] == 25.0 and r["coords"][0] == [3.066, 101.518]

    def boom(url):
        raise OSError("offline")
    assert road_route([[3.0, 101.0], [3.1, 101.1]], get=boom) is None


def test_osrm_table(travel):
    reply = {"code": "Ok", "distances": [[0, 21000], [20000, 0]], "durations": [[0, 1200], [1260, 0]]}
    legs, prov = osrm_legs(travel, ["D2", "hss-04"], get=lambda url: reply)
    assert legs[("D2", "hss-04")] == (21.0, 20.0) and prov == "osrm_road_network"
    legs, prov = osrm_legs(travel, ["D2", "hss-04"], get=lambda url: (_ for _ in ()).throw(OSError()))
    assert legs == {} and "unavailable" in prov


def test_plan_lists_cars(best_plan):
    s = best_plan["trips"][0]["stops"][0]
    assert s["cars"] and {"order_id", "model", "weight_kg", "volume_m3"} <= set(s["cars"][0])


def test_google_polyline_and_route(monkeypatch):
    # Google's documented example polyline
    pts = decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@")
    assert pts == [[38.5, -120.2], [40.7, -120.95], [43.252, -126.453]]
    reply = {"routes": [{"distanceMeters": 78120, "duration": "5400s", "polyline": {"encodedPolyline": "_p~iF~ps|U_ulLnnqC"}}]}
    seen = {}

    def post(url, body, headers):
        seen.update(body=body, headers=headers)
        return reply
    r = google_route([[3.066, 101.518], [3.05, 101.6], [3.066, 101.518]], api_key="k", post=post)
    assert r["km"] == 78.12 and r["minutes"] == 90.0 and r["source"] == "google_routes"
    assert len(seen["body"]["intermediates"]) == 1 and seen["headers"]["X-Goog-Api-Key"] == "k"
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    assert google_route([[3.0, 101.0], [3.1, 101.1]]) is None
    assert google_route([[3.0, 101.0], [3.1, 101.1]], api_key="k", post=lambda *a: (_ for _ in ()).throw(OSError())) is None


def test_order_dates_accept_iso_and_reject_unreadable(tmp_path):
    from mb_planner.data import load_orders_csv
    head = "order_id,model,weight_kg,volume_m3,pickup_depot_id,drop_dealer_id,priority,ready_datetime,promised_start_datetime,promised_end_datetime\n"
    row = "O1,C 200,1650,14.5,D2,ccbn-03,1,{0} 07:00,{0} 10:00,{0} 11:45\n"
    f = tmp_path / "o.csv"
    f.write_text(head + row.format("2026-02-04") + row.format("2/4/2026"))
    a, b = load_orders_csv(str(f))
    assert a.day == b.day and a.day.isoformat() == "2026-02-04" and a.win_start == b.win_start == 600
    f.write_text(head + row.format("4 Feb"))
    try:
        load_orders_csv(str(f))
        assert False
    except ValueError as e:
        assert "O1" in str(e)


def test_photo_download_saves_jpegs_and_survives_no_internet(tmp_path):
    import json, shutil, threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from mb_planner.photos import MODELS, fetch_photos

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            ok = "X254" in self.path
            self.send_response(200 if ok else 404); self.end_headers()
            if ok:
                self.wfile.write(b"\xff\xd8\xff" + b"0" * 50)

        def log_message(self, *a):
            pass
    shutil.copy(MODELS + "/photos.json", tmp_path)
    keep = json.load(open(tmp_path / "photos.json", encoding="utf-8"))
    keep["photos"] = {k: keep["photos"][k] for k in ("glc", "a")}
    json.dump(keep, open(tmp_path / "photos.json", "w"))
    srv = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
    saved, failed = fetch_photos(str(tmp_path), f"http://127.0.0.1:{srv.server_port}/", pause=0, say=lambda s: None)
    srv.shutdown()
    assert saved == ["glc"] and [k for k, _ in failed] == ["a"] and (tmp_path / "glc.jpg").exists()


def test_uploaded_plan_can_be_approved_and_recovered(tmp_path, monkeypatch):
    from mb_planner import server
    monkeypatch.setattr(server, "AUDIT", str(tmp_path))
    head = "order_id,model,weight_kg,volume_m3,pickup_depot_id,drop_dealer_id,priority,ready_datetime,promised_start_datetime,promised_end_datetime\n"
    csv = head + "".join(f"N{i},C 200,1650,14.5,D2,ccb-05,1,2027-01-{d} 07:00,2027-01-{d} 10:00,2027-01-{d} 11:45\n"
                         for i, d in enumerate((11, 11, 12)))
    plan = server.api_plan({"date": "2027-01-11", "depot": "D2", "orders_csv": csv})
    assert plan["metrics"]["assigned_orders"] == 2
    q = {"plan": plan, "orders_csv": csv}
    assert server.api_approve(dict(q))["approved"]
    trip = plan["trips"][0]["trip_id"]
    assert server.api_breakdown(dict(q, trip_id=trip, time="2027-01-11T09:50:00"))["recovery_options"]
    assert server.api_delay(dict(q, trip_id=trip, stop=1, minutes=60))["updated_stops"]


def test_dealer_daily_limit_applies_on_the_screen_across_depots(tmp_path, monkeypatch):
    from mb_planner import server
    monkeypatch.setattr(server, "AUDIT", str(tmp_path))
    lim = server.NET.dealers["ccb-05"].daily_limit
    head = "order_id,model,weight_kg,volume_m3,pickup_depot_id,drop_dealer_id,priority,ready_datetime,promised_start_datetime,promised_end_datetime\n"
    row = "{0},C 200,1650,14.5,{1},ccb-05,{2},2027-01-11 07:00,2027-01-11 10:00,2027-01-11 14:00\n"
    csv = head + "".join(row.format(f"N{i}", "D2", 2) for i in range(lim)) + "".join(row.format(f"U{i}", "D1", 1) for i in range(2))
    q = {"date": "2027-01-11", "depot": "D2", "orders_csv": csv}
    p = server.api_plan(q)
    assert p["metrics"]["assigned_orders"] == lim - 2 and len(p["unassigned_orders"]) == 2
    assert "daily limit" in p["unassigned_orders"][0]["reason"] and p["metrics"]["hard_violations"] == 0
    assert server.api_approve({"plan": p, "orders_csv": csv})["approved"]


def test_every_order_in_the_dataset_is_in_the_page_data():
    import json, os
    from mb_planner.data import load_network
    from mb_planner.server import WEB
    net, d = load_network(), json.load(open(os.path.join(WEB, "data.json"), encoding="utf-8"))
    c = d["meta"]["day_cols"].index("trips")
    planned = [o for r in d["days"] for t in r[c] for s in t[6] for o in s[1]]
    assert sorted(planned) == sorted(o.order_id for o in net.orders) and len(planned) == 6974
    assert (len(d["depots"]), len(d["dealers"]), len(d["trucks"])) == (8, 28, 84)


def test_recovery_prefers_the_cheap_fix_when_as_many_cars_are_late_and_gives_times():
    from mb_planner import server
    p = server.api_plan({"date": "2026-02-04", "depot": "D2"})
    r = server.api_delay({"plan": p, "trip_id": p["trips"][0]["trip_id"], "stop": 1, "minutes": 60})
    o = {x["option"]: x for x in r["recovery_options"]}
    a, b = o["resequence"], o["standby_truck_transfer"]
    assert a["late_orders"] == b["late_orders"] and a["incremental_cost_rm"] < b["incremental_cost_rm"]
    assert r["recommended_option"] == "resequence"
    todo = sorted(x for s in p["trips"][0]["stops"] for x in s["order_ids"])
    for x in r["recovery_options"]:
        assert sorted(i for e in x["etas"] for i in e["order_ids"]) == todo
