"""Toll estimate for car carriers (class 3: three or more axles). Shown beside the plan;
never part of the plan cost, because MB has supplied no toll prices.

Rate: PLUS publishes RM 86.50 for class 3 from Juru to Jalan Duta. The car fare for the same
trip is RM 35.51 at RM 0.1115 per km, so the trip is about 318 km: RM 0.272 per km for class 3.
Check: the full New Klang Valley Expressway, 35 km, is RM 9.20 for class 3 = RM 0.263 per km.

Real prices: fill in data/tolls.csv (from_id, to_id, toll_rm). A leg listed there replaces the
estimate, in both directions unless both are listed."""
from __future__ import annotations

import csv
import os

from .data import DATA_DIR

CLASS3_RM_PER_KM = 0.272
HIGHWAY_SHARE = 0.8        # our assumption: share of a leg driven on a tolled highway
FREE_BELOW_KM = 10.0       # our assumption: shorter legs use town roads


def load_table(path=None):
    path = path or os.path.join(DATA_DIR, "tolls.csv")
    if not os.path.isfile(path):
        return {}
    out = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if (r.get("toll_rm") or "").strip():
                out[(r["from_id"].strip(), r["to_id"].strip())] = float(r["toll_rm"])
    for (a, b), v in list(out.items()):
        out.setdefault((b, a), v)
    return out


TABLE = load_table()


def leg_toll(a, b, km, table=None):
    table = TABLE if table is None else table
    if (a, b) in table:
        return table[(a, b)]
    return 0.0 if km < FREE_BELOW_KM else CLASS3_RM_PER_KM * HIGHWAY_SHARE * km


def route_toll(place_ids, travel, table=None):
    """place_ids: depot, dealers in order, depot."""
    return sum(leg_toll(a, b, travel.km(a, b), table) for a, b in zip(place_ids, place_ids[1:]) if a != b)


def sim_toll(sim, depot_id, travel, table=None):
    return route_toll([depot_id, *[s["job"].dealer_id for s in sim["stops"]], depot_id], travel, table)
