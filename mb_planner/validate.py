"""Independent rule checker. It reads a finished plan (JSON) and re-checks every hard
rule from the raw data, without using the optimiser's own timing code."""
from __future__ import annotations

from datetime import datetime

from .config import ASSUMPTIONS

TOL_MIN = 0.6     # timestamps are stored to the second; allow rounding
TOL_KM = 0.01
TOL_RM = 0.02


def _m(iso, day0):
    return (datetime.fromisoformat(iso) - day0).total_seconds() / 60.0


def check_plan(plan, net, travel, orders=None):
    """Returns {'hard_violations': n, 'violations': [...], 'checks': [...]}"""
    day = datetime.fromisoformat(plan["scenario"]["date"])
    depot = net.depots[plan["scenario"]["depot_id"]]
    orders = orders if orders is not None else net.orders_on(day.date(), depot.depot_id)
    by_id = {o.order_id: o for o in orders}
    v = []

    def bad(code, msg, **ctx):
        v.append({"code": code, "message": msg, **ctx})

    seen, trucks = {}, set()
    for trip in plan["trips"]:
        tid = trip["trip_id"]
        t = net.trucks.get(trip["truck_id"])
        if t is None:
            bad("unknown_truck", f"{trip['truck_id']} not in fleet", trip_id=tid); continue
        if t.truck_id in trucks:
            bad("truck_reused", f"{t.truck_id} runs more than one route", trip_id=tid)
        trucks.add(t.truck_id)
        if t.depot_id != depot.depot_id:
            bad("wrong_depot", f"{t.truck_id} is based at {t.depot_id}", trip_id=tid)
        oids = [oid for s in trip["stops"] for oid in s["order_ids"]]
        for oid in oids:
            if oid in seen:
                bad("double_assigned", f"{oid} on {seen[oid]} and {tid}", trip_id=tid)
            seen[oid] = tid
            if oid not in by_id:
                bad("unknown_order", f"{oid} not requested for this depot-day", trip_id=tid)
        os_ = [by_id[o] for o in oids if o in by_id]
        rule = plan.get("assumptions", {}).get("closed_carrier_models") or []
        for o in os_:
            if rule and any(k.lower() in o.model.lower() for k in rule) and t.type != "closed_car_carrier":
                bad("needs_closed_carrier", f"{o.order_id} ({o.model}) must go on a closed carrier", trip_id=tid)
        if len(os_) > t.max_units:
            bad("over_units", f"{len(os_)} cars > {t.max_units} slots", trip_id=tid)
        if sum(o.weight_kg for o in os_) > t.cap_kg + 1e-6:
            bad("over_weight", "weight over capacity", trip_id=tid)
        if sum(o.volume_m3 for o in os_) > t.cap_m3 + 1e-6:
            bad("over_volume", "volume over capacity", trip_id=tid)
        load = _m(trip["loading_start"], day)
        dep = _m(trip["departure_time"], day)
        if load < max(depot.dock_open, t.avail_start) - TOL_MIN:
            bad("load_before_open", "loading starts before dock/truck is available", trip_id=tid)
        for o in os_:
            if load < o.ready - TOL_MIN:
                bad("car_not_ready", f"{o.order_id} not ready at loading", trip_id=tid)
        if abs(dep - load - ASSUMPTIONS["loading_minutes"]) > TOL_MIN:
            bad("loading_time", "departure is not loading start + loading minutes", trip_id=tid)
        if dep > depot.dock_close + TOL_MIN:
            bad("after_dock_close", "departs after the dock closes", trip_id=tid)
        here, clock, km = depot.depot_id, dep, 0.0
        for s in trip["stops"]:
            d = net.dealers[s["dealer_id"]]
            for oid in s["order_ids"]:
                if oid in by_id and by_id[oid].dealer_id != d.dealer_id:
                    bad("wrong_dealer", f"{oid} belongs to {by_id[oid].dealer_id}", trip_id=tid)
            arrive = clock + travel.minutes(here, d.dealer_id)
            km += travel.km(here, d.dealer_id)
            start = _m(s["service_start"], day)
            end = _m(s["service_end_eta"], day)
            if abs(_m(s["arrival_eta"], day) - arrive) > TOL_MIN:
                bad("eta_mismatch", f"arrival at {d.dealer_id} does not match travel time", trip_id=tid)
            if start < arrive - TOL_MIN:
                bad("service_before_arrival", f"service at {d.dealer_id} before arrival", trip_id=tid)
            if start < d.open - TOL_MIN:
                bad("before_dealer_open", f"{d.dealer_id} not yet open", trip_id=tid)
            if end > d.close + TOL_MIN and ASSUMPTIONS["service_must_finish_before_dealer_close"]:
                bad("after_dealer_close", f"unloading at {d.dealer_id} ends after closing", trip_id=tid)
            if abs(end - start - d.unload_minutes) > TOL_MIN:
                bad("unload_time", f"unload time at {d.dealer_id} wrong", trip_id=tid)
            for oid in s["order_ids"]:
                o = by_id.get(oid)
                if o and start < o.win_start - TOL_MIN:
                    bad("early", f"{oid} delivered before its window", trip_id=tid)
                if o and start > o.win_end + TOL_MIN:
                    bad("late", f"{oid} delivered after its window", trip_id=tid)
            clock, here = end, d.dealer_id
        km += travel.km(here, depot.depot_id)
        ret = clock + travel.minutes(here, depot.depot_id)
        if abs(_m(trip["return_eta"], day) - ret) > TOL_MIN:
            bad("return_mismatch", "return time does not match", trip_id=tid)
        if ret > t.avail_end + TOL_MIN:
            bad("after_truck_hours", "truck returns after its available end", trip_id=tid)
        if ret - load > t.max_route_minutes + TOL_MIN:
            bad("route_too_long", "route longer than max_route_minutes", trip_id=tid)
        if abs(km - trip["total_distance_km"]) > TOL_KM:
            bad("distance_mismatch", "distance does not match", trip_id=tid)
        cost = t.fixed_cost + t.cost_per_km * km
        if abs(cost - trip["cost"]["total_rm"]) > TOL_RM:
            bad("cost_mismatch", "cost does not match fixed + km x rate", trip_id=tid)

    per_dealer = {}
    for oid in seen:
        if oid in by_id:
            per_dealer[by_id[oid].dealer_id] = per_dealer.get(by_id[oid].dealer_id, 0) + 1
    for dealer_id, n in per_dealer.items():
        if n > net.dealers[dealer_id].daily_limit:
            bad("dealer_daily_limit", f"{n} cars for {dealer_id}, limit {net.dealers[dealer_id].daily_limit}")

    un = {u["order_id"] for u in plan.get("unassigned_orders", [])}
    for oid in by_id:
        if oid not in seen and oid not in un:
            bad("order_missing", f"{oid} neither planned nor reported unassigned")
    for oid in un & set(seen):
        bad("double_reported", f"{oid} both planned and unassigned")
    checks = ["each order once", "truck once and at its depot", "units/kg/m3 capacity", "cars ready before loading",
              "loading 30 min, dock hours", "travel-time ETAs", "promised windows", "dealer receiving hours", "dealer daily limit",
              "unload minutes", "truck hours and max route minutes", "distance and cost recomputed",
              "closed-carrier rule (when switched on)"]
    return {"hard_violations": len(v), "violations": v, "checks": checks}
