"""Execution monitoring and recovery: traffic delay, unloading delay, breakdown,
road closure and weather. Every recovery is a proposal: approval_required=True,
applied=False. Nothing changes the approved plan without a planner."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from itertools import combinations, permutations

from .config import PRIORITY_WEIGHT, RISK_AMBER_PCT, RISK_RED_PCT, LATE_MINUTE_RM
from .optimiser import optimise, route_cost
from .plan import build_plan, iso
from .routing import fits_truck, job_for, simulate

DISPATCH_MIN = 15.0     # assumption: time to dispatch a standby truck
TRANSFER_MIN = 30.0     # assumption: time to move cars between carriers
EPS = 1e-6


def _m(iso_s, day):
    return (datetime.fromisoformat(iso_s) - datetime.combine(day, datetime.min.time())).total_seconds() / 60.0


def _ctx(plan, net, orders=None):
    day = datetime.fromisoformat(plan["scenario"]["date"]).date()
    depot = net.depots[plan["scenario"]["depot_id"]]
    orders = orders if orders is not None else net.orders_on(day, depot.depot_id)
    rule = plan.get("assumptions", {}).get("closed_carrier_models") or None
    return day, depot, {o.order_id: o for o in orders}, rule


def trip_jobs(trip, net, by_id, rule=None):
    return [job_for([by_id[o] for o in s["order_ids"]], net, s["dealer_id"], rule) for s in trip["stops"]]


def _late(sim):
    late_ids, late_min, score = [], 0.0, 0.0
    for s in sim["stops"]:
        if s["late"] > EPS:
            late_ids += list(s["job"].order_ids)
            late_min += s["late"]
            score += PRIORITY_WEIGHT.get(s["job"].priority, 1.0) * len(s["job"].order_ids)
    return late_ids, late_min, score


def _risk(new_start, old_start, hi):
    slack = hi - old_start
    used = max(0.0, new_start - old_start)
    if used <= EPS:
        return 0.0, "green"
    pct = 100.0 * used / slack if slack > EPS else 999.0
    flag = "red" if pct >= RISK_RED_PCT else ("amber" if pct >= RISK_AMBER_PCT else "green")
    return round(min(pct, 999.0), 1), flag


def _free_trucks(plan, net, depot):
    used = {t["truck_id"] for t in plan["trips"]}
    excl = set(plan.get("assumptions", {}).get("excluded_trucks") or [])
    return [t for t in net.trucks_at(depot.depot_id) if t.truck_id not in used and t.truck_id not in excl]


def _best_seq(jobs, depot, depart, travel, start_at=None, fixed_first=None):
    """Order with fewest (priority-weighted) late cars, then least lateness, then km."""
    best = None
    head = [fixed_first] if fixed_first else []
    for perm in permutations(jobs):
        seq = head + list(perm)
        sim = simulate(seq, depot, depart, travel, late_ok=True, start_at=start_at)
        _, lm, sc = _late(sim)
        key = (sc, round(lm, 3), round(sim["km"], 3))
        if best is None or key < best[0]:
            best = (key, seq, sim)
    return best


def _rank(o):
    """Fewest late cars first; then cost, with each late minute valued at LATE_MINUTE_RM."""
    return (not o["feasible"], o["late_orders"], o["incremental_cost_rm"] + LATE_MINUTE_RM * o["late_minutes"])


def _etas(sim, truck_id, day, first=0):
    return [{"truck_id": truck_id, "dealer_id": s["job"].dealer_id, "eta": iso(day, s["start"]),
             "order_ids": list(s["job"].order_ids)} for s in sim["stops"][first:]]


def _option(name, description, late_ids, late_min, cost, extra_cost, trips_desc, feasible=True, etas=()):
    return {"option": name, "description": description, "late_order_ids": late_ids,
            "late_orders": len(late_ids), "late_minutes": round(late_min, 1), "proposed_cost_rm": round(cost, 2),
            "incremental_cost_rm": round(extra_cost, 2), "trips": trips_desc, "feasible": feasible, "etas": list(etas)}


def delay_replay(plan, net, travel, trip_id, affected_stop_sequence, delay_minutes, event_time=None,
                 extra_unload=False, orders=None):
    """Traffic (or unloading, extra_unload=True) delay on one trip. Same output shape as
    the team's traffic_replay_result.json, plus ranked recovery options."""
    day, depot, by_id, rule = _ctx(plan, net, orders)
    trip = next(t for t in plan["trips"] if t["trip_id"] == trip_id)
    truck = net.trucks[trip["truck_id"]]
    jobs = trip_jobs(trip, net, by_id, rule)
    k = affected_stop_sequence - 1
    depart = _m(trip["departure_time"], day)
    load = _m(trip["loading_start"], day)
    ev = _m(event_time, day) if event_time else depart
    kw = {"extra_service": {k: delay_minutes}} if extra_unload else {"extra_delay": {k: delay_minutes}}
    sim = simulate(jobs, depot, depart, travel, late_ok=True, **kw)
    late_ids, late_min, _ = _late(sim)
    updated, preserved = [], []
    for i, (s, old) in enumerate(zip(sim["stops"], trip["stops"])):
        if _m(old["service_end_eta"], day) <= ev + EPS and i < k:
            preserved.append(old["stop_sequence"])
        risk, flag = _risk(s["start"], _m(old["service_start"], day), s["job"].hi)
        updated.append({"stop_sequence": old["stop_sequence"], "dealer_id": old["dealer_id"],
                        "order_ids": old["order_ids"], "planned_eta": old["planned_eta"],
                        "updated_eta": iso(day, s["start"]), "arrival_eta": iso(day, s["arrive"]),
                        "late_order_ids": list(s["job"].order_ids) if s["late"] > EPS else [],
                        "risk_pct": risk, "risk_flag": flag})
    other = []
    if sim["return"] > truck.avail_end + EPS:
        other.append("truck returns after its available end")
    if sim["return"] - load > truck.max_route_minutes + EPS:
        other.append("route exceeds max_route_minutes")
    orig_cost = plan["metrics"]["total_cost_rm"]
    options = [_option("keep_and_notify", "Keep the route; send dealers the new ETA.", late_ids, late_min,
                       orig_cost, 0.0, [trip_id], etas=_etas(sim, truck.truck_id, day, k))]
    if late_ids:
        options += _recover_delay(plan, net, travel, trip, truck, jobs, k, depart, ev, kw, day, depot, orig_cost)
    options.sort(key=_rank)
    rec = options[0]
    notes = [{"dealer_id": u["dealer_id"], "order_ids": u["order_ids"],
              "message": f"Delivery now expected {u['updated_eta'][11:16]} (planned {u['planned_eta'][11:16]})."}
             for u in updated if u["updated_eta"] != u["planned_eta"] and u["stop_sequence"] >= affected_stop_sequence]
    proposed = _proposed_plan(plan, trip_id, sim, day, ev)
    return {
        "event_type": "unloading_delay_replay" if extra_unload else "traffic_delay_replay",
        "status": "window_violations_detected" if late_ids else "no_window_violations_detected",
        "simulation": True, "source": "synthetic_traffic_replay",
        "trigger": {"trip_id": trip_id, "truck_id": trip["truck_id"], "affected_stop_sequence": affected_stop_sequence,
                    "delay_minutes": float(delay_minutes), "scenario_event_time": iso(day, ev)},
        "original_plan_id": plan["plan_id"], "approval_required": True, "applied": False,
        "completed_stops_preserved": preserved, "updated_stops": updated,
        "comparison": {"original_cost_rm": orig_cost, "proposed_cost_rm": rec["proposed_cost_rm"],
                       "incremental_cost_rm": rec["incremental_cost_rm"],
                       "cost_note": "Rescue truck priced at its fixed fee + km rate; dealer goodwill costs not modelled.",
                       "original_on_time_coverage_pct": plan["metrics"]["on_time_coverage_pct"],
                       "proposed_on_time_coverage_pct": round(100.0 * (plan["metrics"]["assigned_orders"] - rec["late_orders"]) / max(1, plan["metrics"]["requested_orders"]), 2),
                       "late_orders": len(late_ids), "revised_return_eta": iso(day, sim["return"])},
        "unresolved_orders": rec["late_order_ids"], "other_violations": other,
        "recovery_options": options, "recommended_option": rec["option"],
        "dealer_notifications": notes,
        "proposed_plan": proposed,
        "note": ("Offline simulated delay, not live traffic. Changes are a proposal only; dispatcher approval "
                 "is required. Recovery options (re-sequence, standby truck) are listed but never applied "
                 "automatically. Times are scenario timestamps."),
    }


def _proposed_plan(plan, trip_id, sim, day, ev):
    """The plan with the delayed trip's ETAs updated (team field: proposed_plan)."""
    import copy
    p = copy.deepcopy(plan)
    p.pop("reference_routes", None)
    for t in p["trips"]:
        if t["trip_id"] != trip_id:
            continue
        for st, x in zip(t["stops"], sim["stops"]):
            st.update(arrival_eta=iso(day, x["arrive"]), service_start=iso(day, x["start"]),
                      service_end_eta=iso(day, x["end"]), waiting_minutes=round(x["wait"], 2),
                      updated_eta=iso(day, x["start"]), eta_source="simulated_traffic_replay",
                      last_update_time=iso(day, ev), status="recovery_proposed")
        t["return_eta"] = iso(day, sim["return"])
    p["plan_status"] = "draft"
    return p


def _recover_delay(plan, net, travel, trip, truck, jobs, k, depart, ev, kw, day, depot, orig_cost):
    opts = []
    head, tail = jobs[:k + 1], jobs[k + 1:]
    base_km = trip["total_distance_km"]
    # A. re-order the stops after the delayed one
    if len(tail) > 1:
        best = None
        for perm in permutations(tail):
            seq = head + list(perm)
            s = simulate(seq, depot, depart, travel, late_ok=True, **kw)
            li, lm, sc = _late(s)
            key = (sc, lm, s["km"])
            if best is None or key < best[0]:
                best = (key, seq, s, li, lm)
        if best:
            _, seq, s, li, lm = best
            extra = truck.cost_per_km * (s["km"] - base_km)
            opts.append(_option("resequence", "Change the order of the remaining stops: "
                                + " → ".join(j.dealer_id for j in seq[k + 1:]), li, lm, orig_cost + extra, extra, [trip["trip_id"]],
                                etas=_etas(s, truck.truck_id, day, k)))
    # B. standby truck meets the delayed truck at the delayed stop and takes some stops
    sim0 = simulate(jobs, depot, depart, travel, late_ok=True, **kw)
    meet_at = jobs[k].dealer_id
    meet_time = sim0["stops"][k]["end"]
    li_h, lm_h, _ = _late(simulate(head, depot, depart, travel, late_ok=True, **kw))
    head_km = _km(head, depot, travel, meet_at)
    cache = {}

    def seq_from(js, ready):
        key = (tuple(j.job_id for j in js), round(ready, 3))
        if key not in cache:
            cache[key] = _best_seq(js, depot, ready, travel, start_at=meet_at)
        return cache[key]

    max_move = len(tail) if len(tail) <= 6 else 3
    best = None
    for rescue in _free_trucks(plan, net, depot):
        r_depart = max(ev, rescue.avail_start, depot.dock_open) + DISPATCH_MIN
        r_arrive = r_depart + travel.minutes(depot.depot_id, meet_at)
        handover = max(r_arrive, meet_time) + TRANSFER_MIN
        for size in range(1, max_move + 1):
            for moved in combinations(tail, size):
                if not fits_truck(list(moved), rescue):
                    continue
                keep = [j for j in tail if j not in moved]
                rb = seq_from(list(moved), handover)
                if rb[2]["return"] > rescue.avail_end + EPS:
                    continue
                li_r, lm_r, _ = _late(rb[2])
                if keep:
                    kb = seq_from(keep, handover)
                    li_k, lm_k, _ = _late(kb[2])
                    keep_km, keep_ret = head_km + kb[2]["km"], kb[2]["return"]
                else:
                    li_k, lm_k = [], 0.0
                    keep_km = head_km + travel.km(meet_at, depot.depot_id)
                    keep_ret = handover + travel.minutes(meet_at, depot.depot_id)
                if keep_ret > truck.avail_end + EPS:
                    continue
                li, lm = li_h + li_k + li_r, lm_h + lm_k + lm_r
                r_km = travel.km(depot.depot_id, meet_at) + rb[2]["km"]
                extra = route_cost(rescue, r_km) + truck.cost_per_km * (keep_km - base_km)
                key = (len(li), round(lm, 3), round(extra, 2))
                if best is None or key < best[0]:
                    best = (key, rescue, moved, li, lm, extra, rb[2], kb[2] if keep else None)
    if best:
        _, rescue, moved, li, lm, extra, r_sim, k_sim = best
        opts.append(_option("standby_truck_transfer",
                            f"Send {rescue.truck_id} ({rescue.carrier}) to {meet_at}; transfer the cars for "
                            + ", ".join(j.dealer_id for j in moved) + f" ({TRANSFER_MIN:.0f} min) and deliver them.",
                            li, lm, orig_cost + extra, extra, [trip["trip_id"], rescue.truck_id],
                            etas=_etas(sim0, truck.truck_id, day, k)[:1] + (_etas(k_sim, truck.truck_id, day) if k_sim else [])
                            + _etas(r_sim, rescue.truck_id, day)))
    return opts


def _km(seq, depot, travel, end_at):
    here, km = depot.depot_id, 0.0
    for j in seq:
        km += travel.km(here, j.dealer_id); here = j.dealer_id
    if here != end_at:
        km += travel.km(here, end_at)
    return km


def breakdown(plan, net, travel, trip_id, event_time, orders=None):
    """Truck out of service at event_time. Before departure: re-plan its stops on free
    trucks. En route: a standby truck collects the cars where the truck stopped."""
    day, depot, by_id, rule = _ctx(plan, net, orders)
    trip = next(t for t in plan["trips"] if t["trip_id"] == trip_id)
    truck = net.trucks[trip["truck_id"]]
    jobs = trip_jobs(trip, net, by_id, rule)
    ev = _m(event_time, day)
    free = _free_trucks(plan, net, depot)
    done = [s for s in trip["stops"] if _m(s["service_end_eta"], day) <= ev + EPS]
    remaining = jobs[len(done):]
    orig_cost = plan["metrics"]["total_cost_rm"]
    result = {"event_type": "truck_breakdown", "simulation": True, "approval_required": True, "applied": False,
              "trigger": {"trip_id": trip_id, "truck_id": truck.truck_id, "event_time": iso(day, ev)},
              "original_plan_id": plan["plan_id"],
              "completed_stops_preserved": [s["stop_sequence"] for s in done]}
    if not remaining:
        result.update(status="no_action_needed", recovery_options=[], recommended_option=None)
        return result
    options = []
    if ev <= _m(trip["departure_time"], day) + EPS:
        delayed = [replace(j, ready=max(j.ready, ev)) for j in remaining]
        r = optimise(delayed, free, depot, travel)
        cost = sum(route_cost(t, s["km"]) for t, s in r["routes"])
        un = [oid for j, _ in r["unassigned"] for oid in j.order_ids]
        options.append(_option("replan_on_free_trucks",
                               "Re-plan this truck's stops on free trucks: " + "; ".join(
                                   f"{t.truck_id}: " + " → ".join(x["job"].dealer_id for x in s["stops"]) for t, s in r["routes"]),
                               un, 0.0, orig_cost - trip["cost"]["total_rm"] + cost,
                               cost - trip["cost"]["total_rm"], [t.truck_id for t, _ in r["routes"]], feasible=not un,
                               etas=[e for t, s in r["routes"] for e in _etas(s, t.truck_id, day)]))
        result["new_routes"] = [{"truck_id": t.truck_id, "stops": [x["job"].dealer_id for x in s["stops"]],
                                 "departure_time": iso(day, s["depart"]), "return_eta": iso(day, s["return"])}
                                for t, s in r["routes"]]
    else:
        at = done[-1]["dealer_id"] if done else depot.depot_id
        best = None
        for rescue in free:
            if not fits_truck(remaining, rescue):
                continue
            r_depart = max(ev, rescue.avail_start, depot.dock_open) + DISPATCH_MIN
            ready = r_depart + travel.minutes(depot.depot_id, at) + TRANSFER_MIN
            b = _best_seq(remaining, depot, ready, travel, start_at=at)
            if b[2]["return"] > rescue.avail_end + EPS:
                continue
            li, lm, _ = _late(b[2])
            r_km = travel.km(depot.depot_id, at) + b[2]["km"]
            done_km = _km([j for j in jobs[:len(done)]], depot, travel, at)
            extra = route_cost(rescue, r_km) - truck.cost_per_km * (trip["total_distance_km"] - done_km)
            key = (len(li), lm, extra)
            if best is None or key < best[0]:
                best = (key, rescue, b, li, lm, extra)
        if best:
            _, rescue, b, li, lm, extra = best
            options.append(_option("standby_truck_rescue",
                                   f"Send {rescue.truck_id} to {at}, transfer {sum(j.units for j in remaining)} car(s), "
                                   "deliver " + " → ".join(x["job"].dealer_id for x in b[2]["stops"]),
                                   li, lm, orig_cost + extra, extra, [rescue.truck_id],
                                   etas=_etas(b[2], rescue.truck_id, day)))
        options.append(_option("hold_and_rebook", "Hold the cars and agree new dates with the dealers.",
                               [o for j in remaining for o in j.order_ids], 0.0, orig_cost, 0.0, [], feasible=True))
    options.sort(key=_rank)
    result.update(status="recovery_proposed", recovery_options=options, recommended_option=options[0]["option"])
    return result


def stress_test(plan, net, travel_new, orders=None):
    """Re-time the current plan under changed travel (closure, rain, live traffic)."""
    day, depot, by_id, rule = _ctx(plan, net, orders)
    out = []
    for trip in plan["trips"]:
        truck = net.trucks[trip["truck_id"]]
        jobs = trip_jobs(trip, net, by_id, rule)
        s = simulate(jobs, depot, _m(trip["departure_time"], day), travel_new, late_ok=True)
        li, lm, _ = _late(s)
        over = s["return"] > truck.avail_end + EPS or s["return"] - _m(trip["loading_start"], day) > truck.max_route_minutes + EPS
        out.append({"trip_id": trip["trip_id"], "truck_id": truck.truck_id, "late_order_ids": li,
                    "late_minutes": round(lm, 1), "truck_hours_exceeded": over,
                    "new_return_eta": iso(day, s["return"]), "km": round(s["km"], 2)})
    return out


def travel_event(plan, net, travel, kind, places, factor, orders=None, **plan_kw):
    """kind='closure' (detour factor on km) or 'weather' (speed factor). Shows the effect
    on the current plan and a re-optimised plan; planner chooses."""
    t2 = travel.copy()
    for p in places:
        if kind == "closure":
            t2.detour_factor[p] = factor
        else:
            t2.speed_factor[p] = factor
    impact = stress_test(plan, net, t2, orders)
    day = plan["scenario"]["date"]
    new = build_plan(net, day, plan["scenario"]["depot_id"], orders=orders, travel=t2,
                     scenario_name=f"{kind} re-plan", **plan_kw)
    late_now = sum(len(i["late_order_ids"]) for i in impact)
    return {"event_type": f"{kind}_event", "places": list(places), "factor": factor, "approval_required": True,
            "applied": False, "impact_on_current_plan": impact, "late_orders_if_unchanged": late_now,
            "replanned_metrics": new["metrics"], "replanned_plan": new,
            "recommended_option": "use_replanned" if (late_now or new["metrics"]["total_cost_rm"] < plan["metrics"]["total_cost_rm"]) else "keep_current"}


def live_status(plan, net, travel, now, delays=None, orders=None):
    """Mock live tracking: status and ETA of every stop at time `now` given observed
    delays {trip_id: (stop_sequence, minutes)} (from GPS / traffic feed)."""
    day, depot, by_id, rule = _ctx(plan, net, orders)
    nowm = _m(now, day)
    trips = []
    for trip in plan["trips"]:
        jobs = trip_jobs(trip, net, by_id, rule)
        d = (delays or {}).get(trip["trip_id"])
        extra = {d[0] - 1: d[1]} if d else None
        s = simulate(jobs, depot, _m(trip["departure_time"], day), travel, extra_delay=extra, late_ok=True)
        stops = []
        for x, old in zip(s["stops"], trip["stops"]):
            status = "delivered" if x["end"] <= nowm else ("unloading" if x["start"] <= nowm else
                     ("en_route" if _m(trip["departure_time"], day) <= nowm else "planned"))
            risk, flag = _risk(x["start"], _m(old["service_start"], day), x["job"].hi)
            stops.append({**{k: old[k] for k in ("stop_sequence", "dealer_id", "order_ids", "planned_eta")},
                          "updated_eta": iso(day, x["start"]), "eta_source": "mock_gps_replay",
                          "last_update_time": iso(day, nowm), "risk_pct": risk, "risk_flag": flag,
                          "status": status, "late": x["late"] > EPS})
        trips.append({"trip_id": trip["trip_id"], "truck_id": trip["truck_id"], "stops": stops,
                      "return_eta": iso(day, s["return"])})
    alerts = [f"{t['truck_id']} → {s['dealer_id']}: ETA {s['updated_eta'][11:16]}, {s['risk_flag']} risk"
              for t in trips for s in t["stops"] if s["risk_flag"] in ("amber", "red") and s["status"] != "delivered"]
    return {"now": iso(day, nowm), "trips": trips, "alerts": alerts}
