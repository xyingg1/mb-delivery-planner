"""Build a plan in the team's JSON schema (1.0 fields kept, extra fields added)."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from .config import ASSUMPTIONS, MIN_BUFFER_MULTI_STOP, RISK_AMBER_PCT, SCHEMA_VERSION
from .explain import explain_plan
from .optimiser import route_cost, solve_depot_day
from .pricing import pricing_comparison
from .routing import make_jobs
from .tolls import route_toll, sim_toll
from .travel import build_travel
from .validate import check_plan


def iso(day, minutes):
    return (datetime.combine(day, datetime.min.time()) + timedelta(minutes=minutes)).replace(microsecond=0).isoformat()


def _r(x, n=2):
    return round(float(x), n)


def trip_json(k, prefix, truck, sim, net, day, orders_by_id):
    stops = []
    for i, s in enumerate(sim["stops"], 1):
        j = s["job"]
        d = net.dealers[j.dealer_id]
        slack = j.hi - s["start"]
        stops.append({
            "stop_sequence": i, "dealer_id": j.dealer_id, "dealer_location": d.location,
            "order_ids": list(j.order_ids),
            "cars": [{"order_id": oid, "model": orders_by_id[oid].model, "weight_kg": orders_by_id[oid].weight_kg,
                      "volume_m3": orders_by_id[oid].volume_m3, "priority": orders_by_id[oid].priority} for oid in j.order_ids],
            "unload_minutes": j.unload,
            "arrival_eta": iso(day, s["arrive"]), "planned_eta": iso(day, s["start"]),
            "service_start": iso(day, s["start"]), "service_end_eta": iso(day, s["end"]),
            "waiting_minutes": _r(s["wait"]),
            "promised_windows": [{"order_id": oid, "start": iso(day, orders_by_id[oid].win_start),
                                  "end": iso(day, orders_by_id[oid].win_end)} for oid in j.order_ids],
            "window_slack_minutes": _r(slack),
            "updated_eta": None, "eta_source": "distance_model", "last_update_time": None,
            "risk_pct": None, "risk_flag": None, "status": "planned",
        })
    os_ = [orders_by_id[o] for s in sim["stops"] for o in s["job"].order_ids]
    cost = route_cost(truck, sim["km"])
    return {
        "trip_id": f"{prefix}-{k:03d}", "truck_id": truck.truck_id, "carrier": truck.carrier,
        "truck_type": truck.type, "depot_id": truck.depot_id, "stops": stops,
        "loading_start": iso(day, sim["load_start"]),
        "departure_time": iso(day, sim["depart"]), "return_eta": iso(day, sim["return"]),
        "total_distance_km": sim["km"],
        "cost": {"currency": "MYR", "fixed_rm": truck.fixed_cost, "distance_rm": truck.cost_per_km * sim["km"],
                 "total_rm": cost, "rate_rm_per_km": truck.cost_per_km},
        "capacity": {"cars_loaded": len(os_), "max_units": truck.max_units,
                     "cap_weight_kg": truck.cap_kg, "cap_volume_m3": truck.cap_m3,
                     "weight_kg": sum(o.weight_kg for o in os_), "volume_m3": _r(sum(o.volume_m3 for o in os_)),
                     "slot_utilization_pct": 100.0 * len(os_) / truck.max_units,
                     "weight_utilization_pct": _r(100.0 * sum(o.weight_kg for o in os_) / truck.cap_kg),
                     "volume_utilization_pct": _r(100.0 * sum(o.volume_m3 for o in os_) / truck.cap_m3)},
        "route_minutes": _r(sim["return"] - sim["depart"]),
        "delay_buffer_minutes": _r(sim["buffer_min"]),
        "status": "planned",
    }


def _metrics(trips, requested, unassigned):
    assigned = sum(len(s["order_ids"]) for t in trips for s in t["stops"])
    cars = [t["capacity"]["cars_loaded"] for t in trips]
    return {
        "requested_orders": requested, "assigned_orders": assigned, "unassigned_orders": len(unassigned),
        "trucks_used": len(trips), "dealers_served": len({s["dealer_id"] for t in trips for s in t["stops"]}),
        "total_distance_km": _r(sum(t["total_distance_km"] for t in trips)),
        "total_cost_rm": _r(sum(t["cost"]["total_rm"] for t in trips)),
        "on_time_coverage_pct": _r(100.0 * assigned / requested) if requested else 100.0,
        "hard_violations": 0,
        "cars_per_trip": _r(sum(cars) / len(cars)) if cars else 0.0,
        "avg_slot_utilization_pct": _r(sum(t["capacity"]["slot_utilization_pct"] for t in trips) / len(trips)) if trips else 0.0,
        "total_waiting_minutes": _r(sum(s["waiting_minutes"] for t in trips for s in t["stops"])),
        "min_delay_buffer_minutes": _r(min(t["delay_buffer_minutes"] for t in trips)) if trips else None,
        "cost_per_car_rm": _r(sum(t["cost"]["total_rm"] for t in trips) / assigned) if assigned else None,
    }


def build_plan(net, day, depot_id, orders=None, travel=None, exclude_trucks=(), max_stops=None,
               min_buffer=None, scenario_name="Route optimisation", input_file="orders.csv",
               rate_multiplier=1.0, extra_unassigned=(), time_limit=None, closed_models=None,
               fair_recent=None, fair_pct=None):
    day = day if isinstance(day, date) else date.fromisoformat(str(day))
    travel = travel or build_travel(net)
    depot = net.depots[depot_id]
    orders = orders if orders is not None else net.orders_on(day, depot_id)
    orders_by_id = {o.order_id: o for o in orders}
    trucks = net.trucks_at(depot_id, exclude_trucks)
    jobs = make_jobs(orders, net, depot_id, trucks or net.trucks_at(depot_id), closed_models)
    kw = {} if time_limit is None else {"time_limit": time_limit}
    res = solve_depot_day(jobs, trucks, depot, travel, max_stops=max_stops, min_buffer=min_buffer, **kw)
    opt, base = res["optimised"], res["baseline"]
    fair = None
    if fair_recent is not None:
        from .sharing import MAX_EXTRA_PCT, rebalance
        opt["routes"], fair = rebalance(opt["routes"], trucks, depot, travel, fair_recent,
                                        MAX_EXTRA_PCT if fair_pct is None else fair_pct, min_buffer)
    opt_routes = sorted(opt["routes"], key=lambda r: (r[1]["depart"], r[0].truck_id))
    base_routes = sorted(base["routes"], key=lambda r: (r[1]["depart"], r[0].truck_id))
    trips = [trip_json(k, "OPT", t, s, net, day, orders_by_id) for k, (t, s) in enumerate(opt_routes, 1)]
    ref = [trip_json(k, "BASE", t, s, net, day, orders_by_id) for k, (t, s) in enumerate(base_routes, 1)]
    for t in trips:
        t["toll_estimate_rm"] = _r(route_toll([depot_id, *[s["dealer_id"] for s in t["stops"]], depot_id], travel))
    unassigned = [{"order_id": oid, "dealer_id": j.dealer_id, "priority": orders_by_id[oid].priority,
                   "reason": why, "recommended_action": _action(why)}
                  for j, why in opt["unassigned"] for oid in j.order_ids]
    unassigned += list(extra_unassigned)
    requested = len(orders) + len(extra_unassigned)
    plan = {
        "schema_version": SCHEMA_VERSION,
        "sample_type": "optimised_plan",
        "scenario": {"name": scenario_name, "date": day.isoformat(), "depot_id": depot_id, "input_file": input_file},
        "plan_id": f"OPT-{day:%Y%m%d}-{depot_id}",
        "plan_status": "draft",
        "currency": "MYR",
        "constraints_note": "Distance model and supplied truck capacities; truck-model compatibility unconfirmed.",
        "metrics": _metrics(trips, requested, unassigned),
        "pricing_comparison": pricing_comparison(base_routes, opt_routes, requested, rate_multiplier),
        "reference_routes": ref,
        "fair_share": fair,
        "tolls": {"included_in_cost": False, "basis": "estimate, class 3 lorry, see mb_planner/tolls.py",
                  "plan_rm": _r(sum(t["toll_estimate_rm"] for t in trips)),
                  "reference_rm": _r(sum(sim_toll(s, depot_id, travel) for _, s in base_routes))},
        "trips": trips,
        "unassigned": unassigned,
        "unassigned_orders": unassigned,
        "solver": [opt["solver"]],
        "assumptions": {**ASSUMPTIONS, "max_dealer_stops_per_route": max_stops,
                        "min_delay_buffer_multi_stop_minutes": MIN_BUFFER_MULTI_STOP if min_buffer is None else min_buffer,
                        "excluded_trucks": sorted(exclude_trucks),
                        "closed_carrier_models": list(closed_models or []),
                        "travel_adjustments": {"speed_factor": travel.speed_factor, "detour_factor": travel.detour_factor,
                                               "live_leg_overrides": len(travel.leg_minutes_override)}},
        "monitoring": {"mock_dispatch_allowed": True, "approved_at": None, "dispatched_at": None,
                       "delivery_confirmations": [], "recovery_proposal": None},
        "data_provenance": {"orders": input_file, "routes": "set-partitioning optimiser (HiGHS)",
                            "traffic": "scenario/live adapter" if travel.leg_minutes_override else "not integrated (distance model)",
                            "weather": "scenario factor" if travel.speed_factor else "not integrated"},
    }
    # Independent checks on both plans
    chk = check_plan(plan, net, travel, orders)
    ref_plan = dict(plan, trips=ref, unassigned_orders=[{"order_id": oid} for j, _ in base["unassigned"] for oid in j.order_ids] + list(extra_unassigned))
    chk_ref = check_plan(ref_plan, net, travel, orders)
    plan["validation"] = chk
    plan["metrics"]["hard_violations"] = chk["hard_violations"]
    plan["pricing_comparison"]["per_km_optimised"]["hard_violations"] = chk["hard_violations"]
    plan["pricing_comparison"]["per_km_reference"]["hard_violations"] = chk_ref["hard_violations"]
    plan["pricing_comparison"]["zone_tariff_reference"]["hard_violations"] = chk_ref["hard_violations"]
    plan["explanation"] = explain_plan(plan, net)
    return plan


def _action(why):
    if "closed carrier" in why:
        return "Borrow a closed carrier from another depot or confirm an open carrier is acceptable"
    if "too large" in why:
        return "Split the order or book a larger carrier"
    if "cannot arrive in time" in why or "window" in why:
        return "Agree a later window with the dealer or move to the next day"
    if "no trucks" in why:
        return "Borrow a truck from a nearby depot or move to the next day"
    if "daily limit" in why:
        return "Deliver tomorrow (dealer receiving limit reached)"
    return "Planner to review manually"


def apply_dealer_limits(net, orders):
    """Dealer daily_limit across all depots: keep the most urgent orders, defer the rest."""
    keep, deferred = [], []
    by = {}
    for o in sorted(orders, key=lambda o: (o.priority, o.win_start, o.order_id)):
        by.setdefault(o.dealer_id, []).append(o)
    for dealer_id, os_ in by.items():
        lim = net.dealers[dealer_id].daily_limit
        keep += os_[:lim]
        deferred += [{"order_id": o.order_id, "dealer_id": dealer_id, "priority": o.priority, "depot_id": o.depot_id,
                      "reason": f"dealer daily limit of {lim} cars reached",
                      "recommended_action": "Deliver tomorrow (dealer receiving limit reached)"} for o in os_[lim:]]
    return keep, deferred


def depot_day_orders(net, day, depot_id, orders=None):
    """Orders of one depot after the dealers' daily limits, which count cars from every depot.
    Returns (orders to plan, deferred entries). `orders` = all orders of the day, any depot."""
    orders = orders if orders is not None else net.orders_on(day)
    keep, deferred = apply_dealer_limits(net, orders)
    return [o for o in keep if o.depot_id == depot_id], [d for d in deferred if d["depot_id"] == depot_id]


def plan_day(net, day, travel=None, depots=None, **kw):
    """All depots for one day. Returns {depot_id: plan}."""
    day = day if isinstance(day, date) else date.fromisoformat(str(day))
    travel = travel or build_travel(net)
    orders = kw.pop("orders", None)
    orders = orders if orders is not None else net.orders_on(day)
    keep, deferred = apply_dealer_limits(net, orders)
    out = {}
    for dep in sorted(depots or {o.depot_id for o in orders}):
        os_ = [o for o in keep if o.depot_id == dep]
        ex = [d for d in deferred if d["depot_id"] == dep]
        if os_ or ex:
            out[dep] = build_plan(net, day, dep, orders=os_, travel=travel, extra_unassigned=ex, **kw)
    return out
