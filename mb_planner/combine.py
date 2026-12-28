"""Half-empty trucks: would it pay to move one trip's cars to the depot's next delivery day?
A suggestion only. The dealers of that trip must agree to the later day, so nothing is applied.
Trips with a priority 1 car are never suggested. Cars cannot leave earlier: they are not ready."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

from .plan import apply_dealer_limits
from .optimiser import plan_cost, solve_depot_day
from .routing import make_jobs

MAX_WAIT_DAYS = 3
MIN_SAVING_RM = 100.0


def _solve(net, travel, dep, orders):
    trucks = net.trucks_at(dep)
    return solve_depot_day(make_jobs(orders, net, dep, trucks), trucks, net.depots[dep], travel)["optimised"]


def suggest(net, travel, day, dep, order_ids, trip_cost, all_orders=None, _cache=None):
    """Returns None or a dict describing the combined day."""
    pool = net.orders if all_orders is None else all_orders
    move = [o for o in pool if o.order_id in set(order_ids)]
    if not move or any(o.priority == 1 for o in move):
        return None
    for k in range(1, MAX_WAIT_DAYS + 1):
        nxt = day + timedelta(days=k)
        todays = [o for o in pool if o.day == nxt]
        there = [o for o in todays if o.depot_id == dep]
        if not there:
            continue
        joined = [replace(o, day=nxt, ready=0.0) for o in move]        # already waiting at the depot
        if apply_dealer_limits(net, todays + joined)[1]:
            return None
        cache = {} if _cache is None else _cache
        if (nxt, dep) not in cache:
            cache[(nxt, dep)] = _solve(net, travel, dep, there)
        alone, both = cache[(nxt, dep)], _solve(net, travel, dep, there + joined)
        if both["unassigned"]:
            return None
        saving = trip_cost + plan_cost(alone["routes"]) - plan_cost(both["routes"])
        if saving < MIN_SAVING_RM:
            return None
        ids = set(order_ids)
        return {"next_date": nxt.isoformat(), "wait_days": k, "saving_rm": round(saving, 2), "cars_next": len(there),
                "trucks_next": len(alone["routes"]), "trucks_combined": len(both["routes"]),
                "stops": [{"dealer_id": s["job"].dealer_id, "truck_id": t.truck_id, "minute": round(s["start"])}
                          for t, sim in both["routes"] for s in sim["stops"] if ids & set(s["job"].order_ids)]}
    return None
