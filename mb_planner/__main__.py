"""Command line: python -m mb_planner <command> ...  (run with --help for options)"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import date

from .data import DATA_DIR, load_network, load_orders_csv
from .travel import build_travel


def _plan_args(a):
    return dict(max_stops=a.max_stops, min_buffer=a.min_buffer,
                closed_models=a.closed_models.split(",") if a.closed_models else None,
                exclude_trucks=tuple(a.exclude.split(",")) if a.exclude else ())


def main(argv=None):
    ap = argparse.ArgumentParser(prog="mb_planner", description="Mercedes-Benz vehicle delivery planner")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def plan_opts(p):
        p.add_argument("--max-stops", type=int, default=None, help="stop limit per route (team used 4; default none)")
        p.add_argument("--min-buffer", type=float, default=None, help="min delay buffer for multi-stop routes, minutes (default 30)")
        p.add_argument("--closed-models", default=None, help="comma list of model keywords that need closed carriers, e.g. AMG")
        p.add_argument("--exclude", default=None, help="comma list of unavailable truck IDs")

    p = sub.add_parser("plan", help="plan one depot-day")
    p.add_argument("--date", required=True); p.add_argument("--depot", required=True)
    p.add_argument("--orders", default=None, help="orders CSV (default: data/orders.csv)")
    p.add_argument("--live", action="store_true", help="use Google Routes / MET Malaysia if reachable")
    p.add_argument("--fair", action="store_true", help="share trips between carriers, up to 5%% extra cost")
    p.add_argument("--out", default=None); plan_opts(p)

    p = sub.add_parser("day", help="plan every depot for one day")
    p.add_argument("--date", required=True); p.add_argument("--out", default=None); plan_opts(p)

    p = sub.add_parser("replay", help="replay every day in the order history")
    p.add_argument("--max-stops", type=int, default=None); p.add_argument("--out", default="replay_results.csv")

    p = sub.add_parser("scenarios", help="run the demand and disruption scenarios")
    p.add_argument("--out", default="scenarios.json")

    p = sub.add_parser("delay", help="replay a traffic or unloading delay on a saved plan")
    p.add_argument("--plan", required=True); p.add_argument("--trip", required=True)
    p.add_argument("--stop", type=int, required=True); p.add_argument("--minutes", type=float, required=True)
    p.add_argument("--unload", action="store_true"); p.add_argument("--out", default=None)

    p = sub.add_parser("breakdown", help="truck breakdown on a saved plan")
    p.add_argument("--plan", required=True); p.add_argument("--trip", required=True)
    p.add_argument("--time", required=True, help="ISO time, e.g. 2026-02-04T10:30:00"); p.add_argument("--out", default=None)

    p = sub.add_parser("check", help="independent rule check of a saved plan")
    p.add_argument("--plan", required=True)

    p = sub.add_parser("serve", help="start the planner console")
    p.add_argument("--port", type=int, default=8000); p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--phones", action="store_true", help="let phones on the same Wi-Fi send GPS (driver page only)")
    p.add_argument("--public-url", default="", help="address phones use from the road, e.g. an https tunnel to this computer")
    p.add_argument("--cert", default="", help="TLS certificate file (serves https)"); p.add_argument("--key", default="", help="TLS key file")
    p.add_argument("--no-photos", action="store_true", help="do not download the car photos on first start")

    sub.add_parser("livetest", help="check Google traffic, open road data and weather with one small request each")
    sub.add_parser("photos", help="download the car photos for the truck view (Wikimedia Commons)")

    a = ap.parse_args(argv)

    if a.cmd == "serve":
        from .server import serve
        serve("0.0.0.0" if a.phones else a.host, a.port, a.public_url, a.cert, a.key, photos=not a.no_photos)
        return 0
    if a.cmd == "livetest":
        from .live import self_test
        n = load_network()
        return 0 if self_test(n, build_travel(n)) else 1
    if a.cmd == "photos":
        from .photos import fetch_photos
        return 1 if fetch_photos()[1] else 0

    net = load_network()
    travel = build_travel(net)

    def emit(obj, out):
        s = json.dumps(obj, indent=1, default=str)
        if out:
            with open(out, "w") as f:
                f.write(s)
            print(f"written {out}")
        else:
            print(s)

    if a.cmd == "plan":
        from .plan import build_plan, depot_day_orders
        from .sharing import recent_trips
        day = date.fromisoformat(a.date)
        orders = None
        if a.orders:
            orders = [o for o in load_orders_csv(a.orders) if o.day == day]
        orders, deferred = depot_day_orders(net, day, a.depot, orders)
        prov = {}
        if a.live:
            from datetime import datetime
            from .live import live_travel
            ids = [a.depot] + sorted({o.dealer_id for o in orders})
            travel, prov = live_travel(net, travel, day, datetime.combine(day, datetime.min.time()).replace(hour=8), ids)
        plan = build_plan(net, day, a.depot, orders=orders, travel=travel, input_file=a.orders or "orders.csv", extra_unassigned=deferred,
                          fair_recent=recent_trips(day, a.depot) if a.fair else None, **_plan_args(a))
        plan["data_provenance"].update(prov)
        print("\n".join(plan["explanation"]), file=sys.stderr)
        emit(plan, a.out)
    elif a.cmd == "day":
        from .plan import plan_day
        emit(plan_day(net, date.fromisoformat(a.date), travel, **_plan_args(a)), a.out)
    elif a.cmd == "replay":
        from .replay import replay
        rows = replay(a.max_stops)
        cols = [k for k in rows[0] if k not in ("trips", "unassigned_detail")]
        with open(a.out, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore"); w.writeheader(); w.writerows(rows)
        tot = lambda k: sum(r[k] for r in rows)
        print(f"{len({r['date'] for r in rows})} days, {tot('orders')} orders, {tot('assigned')} planned, "
              f"{tot('opt_violations')} violations; cost RM {tot('opt_cost'):,.0f} vs RM {tot('base_cost'):,.0f} "
              f"one-truck-per-dealer; trucks {tot('opt_trucks')} vs {tot('base_trucks')}. Written {a.out}")
    elif a.cmd == "scenarios":
        from .scenarios import run_scenarios
        sc = run_scenarios(net, travel, DATA_DIR)
        for s in sc:
            print(f"{s['id']:4} {s['name']:32} saving {s['summary']['saving_pct']:5.1f}%  violations {s['summary']['optimised']['hard_violations']}")
        emit(sc, a.out)
    elif a.cmd in ("delay", "breakdown", "check"):
        from . import disruption as D
        from .validate import check_plan
        plan = json.load(open(a.plan))
        if a.cmd == "delay":
            emit(D.delay_replay(plan, net, travel, a.trip, a.stop, a.minutes, extra_unload=a.unload), a.out)
        elif a.cmd == "breakdown":
            emit(D.breakdown(plan, net, travel, a.trip, a.time), a.out)
        else:
            r = check_plan(plan, net, travel)
            emit(r, None)
            return 1 if r["hard_violations"] else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
