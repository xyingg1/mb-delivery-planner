"""Build web/data.json for the planner console (static mode)."""
import json, os, sys
from collections import defaultdict
from datetime import date
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from mb_planner.config import ZONE_BANDS, ASSUMPTIONS, MIN_BUFFER_MULTI_STOP
from mb_planner.data import load_network, DATA_DIR
from mb_planner.travel import build_travel
from mb_planner.plan import build_plan
from mb_planner.scenarios import run_scenarios
from mb_planner import disruption as D
from mb_planner.tolls import route_toll, CLASS3_RM_PER_KM, FREE_BELOW_KM, HIGHWAY_SHARE
from mb_planner.sharing import HISTORY
import csv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
net = load_network(); tr = build_travel(net)
def _replay(ms):
    path = os.path.join(ROOT, f"out_replay_{ms}.json")
    if not os.path.exists(path):          # about 35 s each
        from mb_planner.replay import replay
        json.dump(replay(ms), open(path, "w"))
    return json.load(open(path))

if __name__ != "__main__":
    raise SystemExit("run as a script")
r0 = _replay(None)
r4 = {(r["date"], r["depot_id"]): r for r in _replay(4)}

def hm(m): return f"{int(m//60):02d}:{int(round(m%60)):02d}"

days = []
for r in r0:
    q = r4[(r["date"], r["depot_id"])]
    days.append([r["date"], r["depot_id"], r["orders"], r["assigned"], r["opt_trucks"], r["opt_cost"], r["opt_km"],
                 r["base_trucks"], r["base_cost"], r["base_km"], r["zone_cost"], r["min_buffer"], r["solve_s"],
                 q["opt_trucks"], q["opt_cost"], r["opt_violations"], r["base_violations"],
                 [[t["truck_id"], t["km"], t["cost"], t["depart"], t["ret"], t["buffer"],
                   [[s[0], s[1], s[2]] for s in t["stops"]],
                   round(route_toll([r["depot_id"], *[s[0] for s in t["stops"]], r["depot_id"]], tr), 2)] for t in r["trips"]],
                 r["unassigned"],
                 round(sum(route_toll([r["depot_id"], s[0], r["depot_id"]], tr) for t in r["trips"] for s in t["stops"]), 2)])

def slim_plan(p):
    keep = dict(p)
    return keep

# Demo day (team case): full plans
demo_best = build_plan(net, "2026-02-04", "D2", travel=tr)
demo_team = build_plan(net, "2026-02-04", "D2", travel=tr, max_stops=4, min_buffer=0)
events = {}
for name, plan in (("best", demo_best), ("team", demo_team)):
    ev = {"delay": {}, "unload": {}, "breakdown": {}, "status": {}}
    for t in plan["trips"]:
        for k in range(1, len(t["stops"]) + 1):
            for mins in (15, 30, 45, 60, 90, 120):
                for kind in ("delay", "unload"):
                    r = D.delay_replay(plan, net, tr, t["trip_id"], k, mins, extra_unload=(kind == "unload"))
                    r.pop("proposed_plan", None)
                    ev[kind][f"{t['trip_id']}|{k}|{mins}"] = r
        for hh in ("08:00", "09:00", "10:00", "10:30", "11:00", "11:30", "12:00"):
            ev["breakdown"][f"{t['trip_id']}|{hh}"] = D.breakdown(plan, net, tr, t["trip_id"], f"2026-02-04T{hh}:00")
    events[name] = ev

sc = run_scenarios(net, tr, DATA_DIR)
scen = []
for s in sc:
    deps = []
    for dep, p in s["plans"].items():
        m = p["metrics"]; ref = p["pricing_comparison"]["per_km_reference"]
        deps.append({"depot": dep, "orders": m["requested_orders"], "assigned": m["assigned_orders"],
                     "trucks": m["trucks_used"], "cost": m["total_cost_rm"], "km": m["total_distance_km"],
                     "base_trucks": ref["trucks_used"], "base_cost": ref["cost_rm"], "violations": m["hard_violations"],
                     "buffer": m["min_delay_buffer_minutes"],
                     "trips": [[t["truck_id"], t["truck_type"], len(t["stops"]), t["capacity"]["cars_loaded"],
                                t["departure_time"][11:16], t["return_eta"][11:16], round(t["cost"]["total_rm"], 2),
                                [x["dealer_id"] for x in t["stops"]]] for t in p["trips"]],
                     "unassigned": p["unassigned_orders"]})
    scen.append({"id": s["id"], "name": s["name"], "what": s["what_changes"], "date": s["date"], "note": s["note"],
                 "summary": s["summary"], "depots": deps})

orders_idx = {}
for o in net.orders:
    orders_idx[o.order_id] = [o.model, o.priority, hm(o.win_start), hm(o.win_end), hm(o.ready), o.weight_kg, o.volume_m3]
models = {}
for o in net.orders:
    m = models.setdefault(o.model, [o.weight_kg, o.volume_m3, 0]); m[2] += 1

fair = list(csv.DictReader(open(HISTORY, newline="")))
carriers = {}
for t in net.trucks.values():
    carriers.setdefault(t.carrier, [0, 0, 0])[0] += 1
for f in fair:
    carriers[f["cheapest_carrier"]][1] += 1; carriers[f["carrier"]][2] += 1
top = lambda col: max(((sum(1 for f in fair if f[col] == k), k) for k in {f[col] for f in fair}))
fair_out = {"carriers": sorted([k, *v] for k, v in carriers.items()),
            "cost": [round(sum(float(f[c]) for f in fair), 2) for c in ("cheapest_cost_rm", "cost_rm")],
            "trucks": [len({f[c] for f in fair}) for c in ("cheapest_truck_id", "truck_id")],
            "top": [top("cheapest_truck_id"), top("truck_id")], "pct": 5, "days": 30}

data = {
    "combine": {k: [v["next_date"], v["wait_days"], v["saving_rm"], v["cars_next"], v["trucks_next"], v["trucks_combined"],
                    [[x["dealer_id"], x["truck_id"], x["minute"]] for x in v["stops"]]]
                for k, v in json.load(open(os.path.join(ROOT, "results", "combine.json"))).items()},
    "fair": fair_out, "tolls": {"per_km": CLASS3_RM_PER_KM, "share": HIGHWAY_SHARE, "free_km": FREE_BELOW_KM},
    "meta": {"generated": date.today().isoformat(), "engine": "Set partitioning + HiGHS (scipy.optimize.milp)",
             "assumptions": {**ASSUMPTIONS, "min_delay_buffer_multi_stop_minutes": MIN_BUFFER_MULTI_STOP},
             "zone_bands": [[u if u != float("inf") else None, f] for u, f in ZONE_BANDS],
             "order_cols": ["model", "priority", "win_start", "win_end", "ready", "weight_kg", "volume_m3"],
             "day_cols": ["date", "depot", "orders", "assigned", "opt_trucks", "opt_cost", "opt_km", "base_trucks",
                          "base_cost", "base_km", "zone_cost", "min_buffer", "solve_s", "team_trucks", "team_cost",
                          "opt_viol", "base_viol", "trips", "unassigned", "base_toll"]},
    "depots": [{"id": d.depot_id, "name": d.name, "lat": d.lat, "lon": d.lon} for d in net.depots.values()],
    "dealers": [{"id": d.dealer_id, "name": f"{d.name} {d.location}", "loc": d.location, "state": d.state, "lat": d.lat,
                 "lon": d.lon, "open": hm(d.open), "close": hm(d.close), "unload": d.unload_minutes, "limit": d.daily_limit}
                for d in net.dealers.values()],
    "trucks": {t.truck_id: [t.carrier, t.type, t.max_units, t.fixed_cost, t.cost_per_km, t.depot_id, t.cap_kg, t.cap_m3, hm(t.avail_start), hm(t.avail_end), t.max_route_minutes] for t in net.trucks.values()},
    "models": models,
    "orders": orders_idx,
    "days": days,
    "demo": {"best": demo_best, "team": demo_team},
    "events": events,
    "scenarios": scen,
}
out = os.path.join(ROOT, "web", "data.json")
json.dump(data, open(out, "w"), separators=(",", ":"), default=str)
print(out, os.path.getsize(out) // 1024, "KB")
