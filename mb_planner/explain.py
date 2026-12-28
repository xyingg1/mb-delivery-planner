"""Plain-language summary of a plan for planners (decision-support layer)."""
from __future__ import annotations


def _t(iso):
    return iso[11:16]


def explain_plan(plan, net):
    m = plan["metrics"]
    pc = plan["pricing_comparison"]
    ref = pc["per_km_reference"]
    dep = net.depots[plan["scenario"]["depot_id"]].name
    lines = []
    if not plan["trips"] and not plan["unassigned_orders"]:
        return ["No orders to plan for this depot and day."]
    lines.append(
        f"{dep}, {plan['scenario']['date']}: {m['assigned_orders']} of {m['requested_orders']} cars planned on "
        f"{m['trucks_used']} truck(s), {m['total_distance_km']:.0f} km, RM {m['total_cost_rm']:,.2f}.")
    if ref["trucks_used"]:
        lines.append(
            f"One truck per dealer (today's practice) would need {ref['trucks_used']} trucks and RM {ref['cost_rm']:,.2f}; "
            f"the plan saves RM {pc['routing_savings_rm']:,.2f} ({pc['routing_savings_pct']:.1f}%).")
    for t in plan["trips"]:
        stops = " → ".join(s["dealer_location"] for s in t["stops"])
        c = t["capacity"]
        why = ("lowest total cost for this group of stops"
               if len(t["stops"]) > 1 else "lowest-cost truck free for this stop")
        if any(c["to"] == t["truck_id"] for c in (plan.get("fair_share") or {}).get("changes", [])):
            why = "truck that shares the work fairly at almost the same cost"
        lines.append(
            f"{t['truck_id']} ({t['carrier']}, {t['truck_type'].replace('_', ' ')}, {c['cars_loaded']}/{c['max_units']} slots): "
            f"loads {_t(t['loading_start'])}, leaves {_t(t['departure_time'])}, {stops}, back {_t(t['return_eta'])}. "
            f"Chosen as the {why}. It can leave up to {t['delay_buffer_minutes']:.0f} min late and still meet every window.")
    fair = plan.get("fair_share")
    if fair:
        more = fair["cost_after_rm"] - fair["cost_before_rm"]
        lines.append("Fair sharing is on: " + ("; ".join(
            f"{c['to']} ({c['to_carrier']}) drives instead of {c['from']} ({c['from_carrier']})" for c in fair["changes"])
            + f", for RM {more:,.2f} more. Carriers with the fewest trips in the last 30 days for their fleet go first."
            if fair["changes"] else f"no change today, because no other carrier was both due a trip and within {fair['max_extra_pct']:.0f}% of the cost."))
    if plan.get("tolls") and plan["trips"]:
        lines.append(f"Tolls are not in the cost. Estimate for this plan: RM {plan['tolls']['plan_rm']:,.2f}.")
    for u in plan["unassigned_orders"]:
        lines.append(f"Not planned: {u['order_id']} to {u['dealer_id']} — {u['reason']}. Suggested: {u['recommended_action']}.")
    if m["hard_violations"] == 0:
        lines.append("Independent check: every rule passed (capacity, readiness, windows, dealer hours, truck hours, cost).")
    else:
        lines.append(f"Independent check found {m['hard_violations']} problem(s); do not approve until fixed.")
    return lines
