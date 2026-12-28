"""Replay every day in the order history: optimised plan vs one-truck-per-dealer."""
from __future__ import annotations

import time
from multiprocessing import Pool

from .data import load_network
from .plan import plan_day
from .travel import build_travel

_NET = _TR = None


def _init():
    global _NET, _TR
    _NET = load_network()
    _TR = build_travel(_NET)


def row(dep, p, max_stops):
    m, pc = p["metrics"], p["pricing_comparison"]
    ref = pc["per_km_reference"]
    return {"date": p["scenario"]["date"], "depot_id": dep, "max_stops": max_stops,
            "orders": m["requested_orders"], "assigned": m["assigned_orders"], "unassigned": m["unassigned_orders"],
            "opt_trucks": m["trucks_used"], "opt_cost": m["total_cost_rm"], "opt_km": m["total_distance_km"],
            "opt_violations": m["hard_violations"], "base_trucks": ref["trucks_used"], "base_cost": ref["cost_rm"],
            "base_km": ref["distance_km"], "base_violations": ref["hard_violations"],
            "base_assigned": ref["assigned_orders"], "zone_cost": pc["zone_tariff_reference"]["cost_rm"],
            "cars_per_trip": m["cars_per_trip"], "slot_util": m["avg_slot_utilization_pct"],
            "min_buffer": m["min_delay_buffer_minutes"], "waiting": m["total_waiting_minutes"],
            "optimal": all(s["solver_optimal"] for s in p["solver"]),
            "fallback": any(s.get("fallback_to_baseline") for s in p["solver"]),
            "solve_s": sum(s.get("solve_seconds", 0) for s in p["solver"]),
            "trips": [{"trip_id": t["trip_id"], "truck_id": t["truck_id"], "km": round(t["total_distance_km"], 2),
                       "cost": round(t["cost"]["total_rm"], 2), "depart": t["departure_time"][11:16],
                       "ret": t["return_eta"][11:16], "buffer": t["delay_buffer_minutes"],
                       "stops": [[s["dealer_id"], s["order_ids"], s["service_start"][11:16]] for s in t["stops"]]}
                      for t in p["trips"]],
            "unassigned_detail": p["unassigned_orders"]}


def _one(args):
    day, max_stops = args
    t0 = time.perf_counter()
    plans = plan_day(_NET, day, _TR, max_stops=max_stops)
    el = time.perf_counter() - t0
    return [dict(row(d, p, max_stops), day_seconds=round(el, 3)) for d, p in plans.items()]


def replay(max_stops=None, processes=2, days=None):
    net = load_network()
    days = days or net.days()
    with Pool(processes, initializer=_init) as pool:
        out = pool.map(_one, [(d, max_stops) for d in days], chunksize=8)
    return [r for rs in out for r in rs]
