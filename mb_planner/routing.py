"""Stop jobs, route timing and best stop order for one truck."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations

from .config import ASSUMPTIONS, MIN_BUFFER_MULTI_STOP

EPS = 1e-6


@dataclass(frozen=True)
class Job:
    """All of one dealer's cars that can be dropped in a single stop."""
    job_id: str
    dealer_id: str
    order_ids: tuple
    units: int
    kg: float
    m3: float
    ready: float
    lo: float          # earliest service start
    hi: float          # latest service start
    unload: float
    priority: int      # most urgent order in the stop (1 = highest)
    needs_closed: bool = False   # compatibility rule: must go on a closed carrier


def needs_closed(order, closed_models=None):
    return bool(closed_models) and any(k.lower() in order.model.lower() for k in closed_models)


def job_for(group, net, job_id, closed_models=None):
    d = net.dealers[group[0].dealer_id]
    close = d.close - d.unload_minutes if ASSUMPTIONS["service_must_finish_before_dealer_close"] else d.close
    return Job(job_id, d.dealer_id, tuple(o.order_id for o in group), len(group),
               sum(o.weight_kg for o in group), sum(o.volume_m3 for o in group), max(o.ready for o in group),
               max([d.open] + [o.win_start for o in group]), min([close] + [o.win_end for o in group]),
               d.unload_minutes, min(o.priority for o in group),
               any(needs_closed(o, closed_models) for o in group))


def make_jobs(orders, net, depot_id, fleet=None, closed_models=None):
    """Batch orders by dealer (team rule). Split a dealer's batch only when the
    promised windows do not overlap, no truck can carry the batch, or (with the
    compatibility rule on) some cars need a closed carrier and others do not."""
    fleet = fleet if fleet is not None else net.trucks_at(depot_id)
    by_dealer = {}
    for o in sorted(orders, key=lambda o: (o.dealer_id, o.win_start, o.priority, o.order_id)):
        by_dealer.setdefault((o.dealer_id, needs_closed(o, closed_models)), []).append(o)

    def fits(group):
        u, kg, m3 = len(group), sum(o.weight_kg for o in group), sum(o.volume_m3 for o in group)
        closed = any(needs_closed(o, closed_models) for o in group)
        return any(u <= t.max_units and kg <= t.cap_kg + EPS and m3 <= t.cap_m3 + EPS
                   and (not closed or t.type == "closed_car_carrier") for t in fleet)

    def window(group, d):
        close = d.close - d.unload_minutes if ASSUMPTIONS["service_must_finish_before_dealer_close"] else d.close
        return max([d.open] + [o.win_start for o in group]), min([close] + [o.win_end for o in group])

    jobs = []
    multi = {}
    for (dealer_id, _c) in by_dealer:
        multi[dealer_id] = multi.get(dealer_id, 0) + 1
    for (dealer_id, closed), os_ in by_dealer.items():
        d = net.dealers[dealer_id]
        groups, cur = [], []
        for o in os_:
            trial = cur + [o]
            lo, hi = window(trial, d)
            if cur and (lo > hi + EPS or not fits(trial)):
                groups.append(cur)
                cur = [o]
            else:
                cur = trial
        if cur:
            groups.append(cur)
        for k, g in enumerate(groups, 1):
            tag = ("C" if closed else "") if multi[dealer_id] > 1 else ""
            jid = dealer_id if (len(groups) == 1 and not tag) else f"{dealer_id}#{tag}{k}"
            jobs.append(job_for(g, net, jid, closed_models))
    return jobs


def fits_truck(jobs, t) -> bool:
    if any(j.needs_closed for j in jobs) and t.type != "closed_car_carrier":
        return False
    return (sum(j.units for j in jobs) <= t.max_units
            and sum(j.kg for j in jobs) <= t.cap_kg + EPS
            and sum(j.m3 for j in jobs) <= t.cap_m3 + EPS)


def load_start_for(jobs, truck, depot) -> float:
    return max(depot.dock_open, truck.avail_start, max(j.ready for j in jobs))


def simulate(seq, depot, depart, travel, extra_delay=None, late_ok=False, start_at=None, extra_service=None):
    """Run the clock along a stop sequence. extra_delay: {stop_index: minutes} added
    to arrival at that stop (traffic) — used by monitoring. Returns dict or None if a
    window is missed and late_ok is False."""
    t, here, km = depart, (start_at or depot.depot_id), 0.0
    stops = []
    for i, j in enumerate(seq):
        km += travel.km(here, j.dealer_id)
        arrive = t + travel.minutes(here, j.dealer_id) + (extra_delay or {}).get(i, 0.0)
        start = max(arrive, j.lo)
        late = max(0.0, start - j.hi)
        if late > EPS and not late_ok:
            return None
        end = start + j.unload + (extra_service or {}).get(i, 0.0)
        stops.append({"job": j, "arrive": arrive, "start": start, "end": end, "wait": start - arrive, "late": late})
        t, here = end, j.dealer_id
    km += travel.km(here, depot.depot_id)
    ret = t + travel.minutes(here, depot.depot_id)
    return {"stops": stops, "km": km, "return": ret, "depart": depart}


def check_truck_limits(sim, truck, depot, load_start) -> list:
    v = []
    if sim["return"] > truck.avail_end + EPS:
        v.append("returns_after_truck_availability")
    if sim["return"] - load_start > truck.max_route_minutes + EPS:
        v.append("exceeds_max_route_minutes")
    if sim["depart"] > depot.dock_close + EPS:
        v.append("departs_after_dock_close")
    return v


def time_plan(seq, truck, depot, travel):
    """Feasible timing for a fixed order, or None. Departure is pushed later so the
    first dealer does not wait, while keeping every window and truck limit."""
    load_start = load_start_for(seq, truck, depot)
    depart = load_start + ASSUMPTIONS["loading_minutes"]
    sim = simulate(seq, depot, depart, travel)
    if sim is None or check_truck_limits(sim, truck, depot, load_start):
        return None
    # forward slack: how far departure can move without breaking anything
    cumwait, slack = 0.0, float("inf")
    for s in sim["stops"]:
        cumwait += s["wait"]
        slack = min(slack, cumwait + (s["job"].hi - s["start"]))
    slack = min(slack, cumwait + (truck.avail_end - sim["return"]), depot.dock_close - depart)
    shift = max(0.0, min(sim["stops"][0]["wait"], slack))
    if shift > EPS:
        sim2 = simulate(seq, depot, depart + shift, travel)
        if sim2 is not None and not check_truck_limits(sim2, truck, depot, load_start + shift):
            sim, load_start, slack = sim2, load_start + shift, slack - shift
    sim["load_start"] = load_start
    sim["buffer_min"] = max(0.0, slack)
    sim["route_minutes"] = sim["return"] - load_start
    return sim


def best_order(jobs, truck, depot, travel):
    """Lowest-km feasible stop order (exact search with pruning; n <= 9)."""
    load_start = load_start_for(jobs, truck, depot)
    depart = load_start + ASSUMPTIONS["loading_minutes"]
    best = [None, float("inf")]
    n = len(jobs)

    def dfs(order, used, here, t, km):
        if km >= best[1] - EPS:
            return
        if len(order) == n:
            total = km + travel.km(here, depot.depot_id)
            if total < best[1] - EPS:
                ret = t + travel.minutes(here, depot.depot_id)
                if ret <= truck.avail_end + EPS and ret - load_start <= truck.max_route_minutes + EPS:
                    best[0], best[1] = list(order), total
            return
        for i in range(n):
            if used >> i & 1:
                continue
            j = jobs[i]
            arrive = t + travel.minutes(here, j.dealer_id)
            start = max(arrive, j.lo)
            if start > j.hi + EPS:
                continue
            order.append(j)
            dfs(order, used | (1 << i), j.dealer_id, start + j.unload, km + travel.km(here, j.dealer_id))
            order.pop()

    if depart > depot.dock_close + EPS:
        return None
    dfs([], 0, depot.depot_id, depart, 0.0)
    if best[0] is None:
        return None
    return time_plan(best[0], truck, depot, travel)


def candidate_routes(jobs, trucks, depot, travel, max_stops=None, min_buffer=None):
    """Every feasible (truck, set of stops) with its best order. Grows sets only from
    feasible smaller sets (adding a stop can never make a route feasible again)."""
    min_buffer = MIN_BUFFER_MULTI_STOP if min_buffer is None else min_buffer
    cands = []
    profiles = {}
    for t in trucks:
        profiles.setdefault((t.avail_start, t.avail_end, t.max_route_minutes), []).append(t)
    limit = max_stops or len(jobs)
    idx = {j.job_id: k for k, j in enumerate(jobs)}
    for prof_trucks in profiles.values():
        rep = prof_trucks[0]
        cap_units = max(t.max_units for t in prof_trucks)
        cap_kg = max(t.cap_kg for t in prof_trucks)
        cap_m3 = max(t.cap_m3 for t in prof_trucks)
        feasible = {}
        level = [(j,) for j in jobs]
        size = 1
        while level and size <= limit:
            nxt_ok = []
            for combo in level:
                if (sum(j.units for j in combo) > cap_units or sum(j.kg for j in combo) > cap_kg + EPS
                        or sum(j.m3 for j in combo) > cap_m3 + EPS):
                    continue
                sim = best_order(list(combo), rep, depot, travel)
                if sim is None:
                    continue
                key = frozenset(j.job_id for j in combo)
                feasible[key] = sim
                nxt_ok.append(combo)
                if len(combo) > 1 and sim["buffer_min"] < min_buffer - EPS:
                    continue   # too little room for delay (larger sets are still explored)
                for t in prof_trucks:
                    if fits_truck(combo, t):
                        cands.append((t, sim))
            # next level: unions of feasible sets whose every subset is feasible
            size += 1
            ok_keys = set(feasible)
            pool = sorted({j.job_id for c in nxt_ok for j in c}, key=idx.get)
            level = []
            if size <= limit:
                for combo_ids in combinations(pool, size):
                    if all(frozenset(s) in ok_keys for s in combinations(combo_ids, size - 1)):
                        level.append(tuple(jobs[idx[c]] for c in combo_ids))
    return cands
