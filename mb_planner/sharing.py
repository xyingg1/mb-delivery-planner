"""Fair sharing between carriers. The stops of each trip stay as optimised; only the truck may
change. Work goes to the carriers with the fewest recent trips for their number of trucks at
the depot, while the day costs at most `pct` percent more than the cheapest plan."""
from __future__ import annotations

import csv
import json
import os
from datetime import date, timedelta

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp

from .config import MIN_BUFFER_MULTI_STOP
from .optimiser import plan_cost, route_cost
from .routing import best_order, fits_truck

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HISTORY = os.path.join(ROOT, "results", "fair_history.csv")
WINDOW_DAYS = 30
MAX_EXTRA_PCT = 5.0
_cache = {}


def _history():
    """Trips of the replayed order history under fair sharing: {(date, depot): [truck_id]}"""
    if "h" not in _cache:
        h = {}
        if os.path.isfile(HISTORY):
            with open(HISTORY, newline="") as f:
                for r in csv.DictReader(f):
                    h.setdefault((r["date"], r["depot_id"]), []).append(r["truck_id"])
        _cache["h"] = h
    return _cache["h"]


def _approved(audit_dir):
    """Latest approved plan of each depot-day in the audit log."""
    out = {}
    if os.path.isdir(audit_dir):
        for name in sorted(os.listdir(audit_dir), key=lambda n: n.rsplit("_", 1)[-1]):
            if name.endswith(".json"):
                try:
                    with open(os.path.join(audit_dir, name), encoding="utf-8") as f:
                        p = json.load(f)
                    out[(p["scenario"]["date"], p["scenario"]["depot_id"])] = [t["truck_id"] for t in p["trips"]]
                except (OSError, ValueError, KeyError):
                    continue
    return out


def recent_trips(day, depot_id, audit_dir=None):
    """Trips per truck in the last 30 days. Approved plans count first; days without one use
    the replayed history."""
    days = {**_history(), **(_approved(audit_dir) if audit_dir else {})}
    out = {}
    for k in range(1, WINDOW_DAYS + 1):
        for t in days.get(((day - timedelta(days=k)).isoformat(), depot_id), ()):
            out[t] = out.get(t, 0) + 1
    return out


def rebalance(routes, trucks, depot, travel, recent, pct=MAX_EXTRA_PCT, min_buffer=None):
    """Returns (routes, info). recent = {truck_id: trips in the last 30 days}."""
    min_buffer = MIN_BUFFER_MULTI_STOP if min_buffer is None else min_buffer
    before = plan_cost(routes)
    info = {"max_extra_pct": pct, "cost_before_rm": round(before, 2), "cost_after_rm": round(before, 2), "changes": []}
    if not routes or pct <= 0:
        return routes, info
    fleet, trips = {}, {}
    for t in trucks:
        fleet[t.carrier] = fleet.get(t.carrier, 0) + 1
        trips[t.carrier] = trips.get(t.carrier, 0) + recent.get(t.truck_id, 0)
    cells = []
    for r, (t0, sim0) in enumerate(routes):
        jobs = [s["job"] for s in sim0["stops"]]
        for t in trucks:
            if t.truck_id == t0.truck_id:
                cells.append((r, t, sim0))
                continue
            if not fits_truck(jobs, t) or route_cost(t, sim0["km"]) > route_cost(t0, sim0["km"]) + before * pct / 100 + 1e-6:
                continue
            sim = best_order(jobs, t, depot, travel)
            if sim is None or (len(jobs) > 1 and sim["buffer_min"] < min_buffer - 1e-6):
                continue
            cells.append((r, t, sim))
    n = len(cells)
    cost = np.array([route_cost(t, s["km"]) for _, t, s in cells])
    load = np.array([100.0 * trips[t.carrier] / fleet[t.carrier] + recent.get(t.truck_id, 0) for _, t, _ in cells])
    one = np.array([[float(c[0] == r) for c in cells] for r in range(len(routes))])
    ids = sorted({c[1].truck_id for c in cells})
    trk = np.array([[float(c[1].truck_id == i) for c in cells] for i in ids])
    res = milp(load + cost * 1e-4, integrality=np.ones(n), bounds=Bounds(0, 1),
               constraints=[LinearConstraint(one, 1, 1), LinearConstraint(trk, 0, 1),
                            LinearConstraint(cost[None, :], 0, before * (1 + pct / 100) + 1e-6)])
    if res.x is None:
        return routes, info
    out = [None] * len(routes)
    for k in np.flatnonzero(res.x > 0.5):
        r, t, s = cells[k]
        out[r] = (t, s)
        if t.truck_id != routes[r][0].truck_id:
            info["changes"].append({"from": routes[r][0].truck_id, "from_carrier": routes[r][0].carrier,
                                    "to": t.truck_id, "to_carrier": t.carrier})
    info["cost_after_rm"] = round(plan_cost(out), 2)
    return out, info


def replay_fair(net, travel, pct=MAX_EXTRA_PCT, routes_by_day=None):
    """Whole history in date order, so each day sees the work given out before it.
    Returns rows of (date, depot_id, truck_id, carrier, cost_before, cost_after)."""
    from .plan import depot_day_orders
    from .optimiser import solve_depot_day
    from .routing import make_jobs
    rows, log = [], {}
    for day in net.days():
        for dep in sorted({o.depot_id for o in net.orders_on(day)}):
            trucks = net.trucks_at(dep)
            orders, _ = depot_day_orders(net, day, dep)
            jobs = make_jobs(orders, net, dep, trucks)
            routes = solve_depot_day(jobs, trucks, net.depots[dep], travel)["optimised"]["routes"]
            recent = {}
            for d, ts in log.get(dep, []):
                if 0 < (day - d).days <= WINDOW_DAYS:
                    for t in ts:
                        recent[t] = recent.get(t, 0) + 1
            new, info = rebalance(routes, trucks, net.depots[dep], travel, recent, pct)
            log.setdefault(dep, []).append((day, [t.truck_id for t, _ in new]))
            log[dep] = log[dep][-WINDOW_DAYS:]
            for (a, sa), (b, sb) in zip(routes, new):
                rows.append((day.isoformat(), dep, b.truck_id, b.carrier, round(route_cost(b, sb["km"]), 2),
                             a.truck_id, a.carrier, round(route_cost(a, sa["km"]), 2)))
    return rows
