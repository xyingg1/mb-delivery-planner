"""Demand and disruption scenarios (the brief: 'test different demand scenarios').
Extra orders are re-sampled from real orders of the same depot, so models, sizes,
dealers and window patterns follow the data (seeded, repeatable)."""
from __future__ import annotations

import random
from dataclasses import replace
from datetime import date

from .data import load_orders_csv
from .plan import plan_day



def scale_demand(net, day, factor, seed=7):
    """Real orders of `day` plus re-sampled orders so the total is ~factor x."""
    base = net.orders_on(day)
    rng = random.Random(seed)
    extra_n = int(round(len(base) * (factor - 1)))
    out = list(base)
    pool_by_depot = {}
    for o in net.orders:
        pool_by_depot.setdefault(o.depot_id, []).append(o)
    depots = [o.depot_id for o in base] or list(pool_by_depot)
    for i in range(extra_n):
        dep = depots[i % len(depots)]
        src = rng.choice(pool_by_depot[dep])
        out.append(replace(src, order_id=f"SIM{day:%m%d}{i + 1:03d}", day=day))
    return out


def summarise(plans):
    keys = ("requested_orders", "assigned_orders", "unassigned_orders", "trucks_used", "total_distance_km",
            "total_cost_rm", "hard_violations")
    tot = {k: 0 for k in keys}
    base = {"cost_rm": 0.0, "trucks_used": 0, "distance_km": 0.0}
    for p in plans.values():
        for k in keys:
            tot[k] += p["metrics"][k]
        r = p["pricing_comparison"]["per_km_reference"]
        for k in base:
            base[k] += r[k]
    tot = {k: round(v, 2) for k, v in tot.items()}
    tot["min_delay_buffer_minutes"] = min((p["metrics"]["min_delay_buffer_minutes"] for p in plans.values()
                                           if p["metrics"]["min_delay_buffer_minutes"] is not None), default=None)
    base = {k: round(v, 2) for k, v in base.items()}
    sav = base["cost_rm"] - tot["total_cost_rm"]
    return {"optimised": tot, "baseline": base, "saving_rm": round(sav, 2),
            "saving_pct": round(100 * sav / base["cost_rm"], 1) if base["cost_rm"] else 0.0}


def run_scenarios(net, travel, data_dir):
    normal = load_orders_csv(f"{data_dir}/demo normal day.csv")
    peak = load_orders_csv(f"{data_dir}/demo peak day.csv")
    d_normal, d_peak = normal[0].day, peak[0].day
    team_day = date(2026, 2, 4)
    out = []

    def add(sid, name, what, plans, note=""):
        out.append({"id": sid, "name": name, "what_changes": what, "date": next(iter(plans.values()))["scenario"]["date"] if plans else None,
                    "summary": summarise(plans), "note": note,
                    "plans": {k: v for k, v in plans.items()}})

    add("S1", "Normal day", "Team's demo normal day, all depots", plan_day(net, d_normal, travel, orders=normal))
    add("S2", "Peak day", "Team's demo peak day, all depots", plan_day(net, d_peak, travel, orders=peak))
    add("S3a", "Team case, 4-stop limit", "D2 on 4 Feb 2026, max 4 stops (team setting)",
        plan_day(net, team_day, travel, depots=["D2"], max_stops=4))
    add("S3b", "Team case, no stop limit", "D2 on 4 Feb 2026, capacity and time limits only",
        plan_day(net, team_day, travel, depots=["D2"]))
    add("S4", "Peak +50% demand", "Peak day with 50% more orders (re-sampled)",
        plan_day(net, d_peak, travel, orders=scale_demand(net, d_peak, 1.5)))
    add("S5", "Peak x2 demand", "Peak day with double the orders (re-sampled)",
        plan_day(net, d_peak, travel, orders=scale_demand(net, d_peak, 2.0)))
    # Truck shortage: the trucks the peak plan relied on are unavailable
    used = sorted({t["truck_id"] for p in out[1]["plans"].values() for t in p["trips"]})
    add("S6", "Truck shortage", f"Peak day without the {len(used)} trucks the plan picked ({', '.join(used)})",
        plan_day(net, d_peak, travel, orders=peak, exclude_trucks=tuple(used)))
    add("S7", "Closed carrier for AMG", "Peak day; AMG models must ride in closed carriers",
        plan_day(net, d_peak, travel, orders=peak, closed_models=["AMG"]),
        note="Compatibility rule is an example; MB to confirm which models need closed carriers.")
    # Klang Valley heavy rain / flash floods on the peak day: 40% slower
    t_rain = travel.copy()
    kv = [d.depot_id for d in net.depots.values() if d.depot_id in ("D1", "D2")] + \
         [d.dealer_id for d in net.dealers.values() if d.state in ("Selangor", "Kuala Lumpur")]
    for p in kv:
        t_rain.speed_factor[p] = 0.6
    add("S8", "Klang Valley heavy rain", "Peak day, roads in Selangor/KL 40% slower",
        plan_day(net, d_peak, t_rain, orders=peak),
        note="Live version reads MET Malaysia warnings (data.gov.my) through live.py.")
    # Road closure near the busiest KL dealer: 50% longer detour on legs to it
    t_close = travel.copy()
    t_close.detour_factor["hss-05"] = 1.5
    add("S9", "Road closure (KL city centre)", "Peak day, legs to/from hss-05 Jalan Sultan Ismail 50% longer",
        plan_day(net, d_peak, t_close, orders=peak))
    return out
