"""Set-partitioning model solved with HiGHS (scipy.optimize.milp) — the team's method.

Pick a set of candidate routes so that every stop job is delivered exactly once and
every truck runs at most one route, at the lowest per-km cost (fixed + km x rate).
A job that no truck can serve is reported as unassigned with the reason."""
from __future__ import annotations

import time

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import csr_matrix

from .config import ASSUMPTIONS, PRIORITY_WEIGHT, SOLVER_TIME_LIMIT_S, UNASSIGNED_PENALTY_RM
from .routing import candidate_routes, fits_truck, load_start_for, time_plan

EPS = 1e-6


def route_cost(truck, km):
    return truck.fixed_cost + truck.cost_per_km * km


def explain_unserved(job, trucks, depot, travel):
    """Plain reason why no truck can take this stop on its own."""
    if not trucks:
        return "no trucks available at the depot"
    if job.needs_closed and not any(t.type == "closed_car_carrier" for t in trucks):
        return "needs a closed carrier and none is available"
    if not any(fits_truck([job], t) for t in trucks):
        return "too large for every available truck"
    best_arrival = min(load_start_for([job], t, depot) + ASSUMPTIONS["loading_minutes"]
                       + travel.minutes(depot.depot_id, job.dealer_id) for t in trucks)
    if job.lo > job.hi + EPS:
        return "promised window falls outside the dealer's receiving hours"
    if best_arrival > job.hi + EPS:
        return f"cannot arrive in time: earliest arrival is {best_arrival - job.hi:.0f} min after the window closes"
    return "no truck can complete the trip within its working hours"


def baseline_greedy(jobs, trucks, depot, travel):
    """Simple manual rule: stops in window order, each takes the cheapest free truck."""
    free = list(trucks)
    routes, unassigned = [], []
    for j in sorted(jobs, key=lambda j: (j.lo, j.hi, j.job_id)):
        best = None
        for t in free:
            if not fits_truck([j], t):
                continue
            sim = time_plan([j], t, depot, travel)
            if sim is None:
                continue
            c = route_cost(t, sim["km"])
            if best is None or c < best[0] - EPS or (abs(c - best[0]) < EPS and t.truck_id < best[1].truck_id):
                best = (c, t, sim)
        if best is None:
            unassigned.append((j, explain_unserved(j, trucks, depot, travel)))
        else:
            routes.append((best[1], best[2]))
            free.remove(best[1])
    return routes, unassigned


def baseline(jobs, trucks, depot, travel, time_limit=SOLVER_TIME_LIMIT_S):
    """Current practice (one truck per dealer stop), but with the best possible truck
    choice. Using the best version of today's practice keeps the savings claim honest."""
    r = optimise(jobs, trucks, depot, travel, max_stops=1, time_limit=time_limit, min_buffer=0)
    if not r["solver"]["solver_optimal"]:
        return baseline_greedy(jobs, trucks, depot, travel)
    return r["routes"], r["unassigned"]


def optimise(jobs, trucks, depot, travel, max_stops=None, time_limit=SOLVER_TIME_LIMIT_S, min_buffer=None):
    t0 = time.perf_counter()
    if not jobs:
        return {"routes": [], "unassigned": [], "solver": {"solver_status": 0, "solver_message": "no orders",
                "solver_optimal": True, "depot_id": depot.depot_id, "candidate_routes": 0, "solve_seconds": 0.0}}
    cands = candidate_routes(jobs, trucks, depot, travel, max_stops, min_buffer)
    jidx = {j.job_id: k for k, j in enumerate(jobs)}
    tidx = {t.truck_id: k for k, t in enumerate(trucks)}
    n, m = len(cands), len(jobs)
    cost = [route_cost(t, sim["km"]) for t, sim in cands]
    pen = [UNASSIGNED_PENALTY_RM * PRIORITY_WEIGHT.get(j.priority, 1.0) * j.units for j in jobs]
    c = np.array(cost + pen, dtype=float)

    rows, cols = [], []
    for k, (t, sim) in enumerate(cands):
        for s in sim["stops"]:
            rows.append(jidx[s["job"].job_id]); cols.append(k)
    for i in range(m):
        rows.append(i); cols.append(n + i)
    A_job = csr_matrix((np.ones(len(rows)), (rows, cols)), shape=(m, n + m))
    rows, cols = [], []
    for k, (t, sim) in enumerate(cands):
        rows.append(tidx[t.truck_id]); cols.append(k)
    A_trk = csr_matrix((np.ones(len(rows)), (rows, cols)), shape=(len(trucks), n + m))
    cons = [LinearConstraint(A_job, 1, 1)]
    if len(trucks):
        cons.append(LinearConstraint(A_trk, 0, ASSUMPTIONS["truck_route_limit_per_day"]))
    res = milp(c, constraints=cons, integrality=np.ones(n + m), bounds=Bounds(0, 1),
               options={"time_limit": time_limit, "disp": False})
    solver = {"solver_status": int(res.status), "solver_message": str(res.message),
              "solver_optimal": bool(res.status == 0), "depot_id": depot.depot_id,
              "candidate_routes": n, "solve_seconds": round(time.perf_counter() - t0, 3),
              "mip_gap": (float(getattr(res, "mip_gap", 0.0)) if getattr(res, "mip_gap", None) is not None else None)}
    if res.x is None:
        raise RuntimeError(f"Solver returned no solution: {res.message}")
    x = np.round(res.x).astype(int)
    routes = [cands[k] for k in range(n) if x[k] == 1]
    unassigned = [(jobs[i], explain_unserved(jobs[i], trucks, depot, travel)) for i in range(m) if x[n + i] == 1]
    return {"routes": routes, "unassigned": unassigned, "solver": solver}


def plan_cost(routes):
    return sum(route_cost(t, sim["km"]) for t, sim in routes)


def solve_depot_day(jobs, trucks, depot, travel, max_stops=None, time_limit=SOLVER_TIME_LIMIT_S, min_buffer=None):
    """Optimise, then guarantee the result is never worse than current practice."""
    base_routes, base_un = baseline(jobs, trucks, depot, travel, time_limit)
    opt = optimise(jobs, trucks, depot, travel, max_stops, time_limit, min_buffer)
    served_opt = sum(len(s["stops"]) for _, s in opt["routes"])
    served_base = sum(len(s["stops"]) for _, s in base_routes)
    worse = (served_opt < served_base) or (served_opt == served_base and plan_cost(opt["routes"]) > plan_cost(base_routes) + 0.01)
    if worse:   # only possible if the solver stopped early; fall back to the baseline
        opt["routes"], opt["unassigned"] = base_routes, base_un
        opt["solver"]["fallback_to_baseline"] = True
    return {"optimised": opt, "baseline": {"routes": base_routes, "unassigned": base_un}}
