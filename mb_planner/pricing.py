"""Per-km charging (target) vs zone tariff (today), as in the team's pricing_comparison."""
from __future__ import annotations

from .config import ZONE_BANDS


def zone_band_fee(round_trip_km: float) -> float:
    for upper, fee in ZONE_BANDS:
        if round_trip_km <= upper + 1e-9:
            return fee
    return ZONE_BANDS[-1][1]


def _r(x, n=2):
    return round(float(x) + 0.0, n)


def price_routes(routes, mode, plan_id, trip_prefix, requested, rate_multiplier=1.0):
    """routes: [(truck, sim)]. mode: 'per_km' or 'zone'."""
    rows, fixed, var = [], 0.0, 0.0
    for k, (t, s) in enumerate(routes, 1):
        f = t.fixed_cost * rate_multiplier
        v = (t.cost_per_km * s["km"] if mode == "per_km" else zone_band_fee(s["km"])) * rate_multiplier
        fixed += f; var += v
        rows.append({"trip_id": f"{trip_prefix}-{k:03d}", "truck_id": t.truck_id, "distance_km": _r(s["km"], 3),
                     "fixed_rm": _r(f), "variable_rm": _r(v), "toll_rm": 0.0, "minimum_adjustment_rm": 0.0,
                     "total_rm": _r(f + v)})
    assigned = sum(len(st["job"].order_ids) for _, s in routes for st in s["stops"])
    return {"cost_rm": _r(fixed + var), "trucks_used": len(routes), "distance_km": _r(sum(s["km"] for _, s in routes)),
            "fixed_cost_rm": _r(fixed), "variable_cost_rm": _r(var), "toll_rm": 0.0, "minimum_adjustment_rm": 0.0,
            "route_breakdown": rows, "plan_id": plan_id, "assigned_orders": assigned, "requested_orders": requested,
            "on_time_coverage_pct": _r(100.0 * assigned / requested if requested else 100.0), "hard_violations": 0}


def pricing_comparison(base_routes, opt_routes, requested, rate_multiplier=1.0):
    zone_ref = price_routes(base_routes, "zone", "REFERENCE", "BASE", requested, rate_multiplier)
    km_ref = price_routes(base_routes, "per_km", "REFERENCE", "BASE", requested, rate_multiplier)
    km_opt = price_routes(opt_routes, "per_km", "OPTIMISED", "OPT", requested, rate_multiplier)
    zone_opt = price_routes(opt_routes, "zone", "OPTIMISED", "OPT", requested, rate_multiplier)
    saving = km_ref["cost_rm"] - km_opt["cost_rm"]
    # Per-km rate at which the optimised plan would cost the same as today's zone bill
    km_opt_var_at_1 = sum(t.cost_per_km * s["km"] for t, s in opt_routes)
    km_total = sum(s["km"] for _, s in opt_routes)
    break_even = None
    if km_total > 0:
        headroom = zone_ref["cost_rm"] - km_opt["fixed_cost_rm"]
        break_even = _r(headroom / km_total) if headroom > 0 else 0.0
    return {
        "zone_tariff_reference": zone_ref,
        "per_km_reference": km_ref,
        "per_km_optimised": km_opt,
        "zone_tariff_optimised": zone_opt,
        "rate_slider_supported": True,
        "rate_multiplier": rate_multiplier,
        "matched_assigned_orders": km_ref["assigned_orders"] == km_opt["assigned_orders"],
        "zone_tariff_basis": "illustrative_bands_round_trip_km",
        "note": ("Zone tariffs are illustrative assumptions, not actual carrier quotations. Fixed fees apply once per "
                 "truck route. Tolls and minimum charges are excluded in all cases. Rate multiplier reprices fixed "
                 "routes; the optimiser must be rerun to change assignments."),
        "routing_savings_rm": _r(saving),
        "routing_savings_pct": _r(100 * saving / km_ref["cost_rm"]) if km_ref["cost_rm"] else 0.0,
        "tariff_change_rm": _r(zone_ref["cost_rm"] - km_ref["cost_rm"]),
        "total_zone_to_optimised_rm": _r(zone_ref["cost_rm"] - km_opt["cost_rm"]),
        "break_even_rm_per_km": break_even,
        "average_rm_per_km_optimised": _r(km_opt_var_at_1 / km_total) if km_total else None,
        "reference_unassigned_orders": requested - km_ref["assigned_orders"],
    }
