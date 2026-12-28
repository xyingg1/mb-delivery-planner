"""Replay the order history with fair sharing on -> results/fair_history.csv (about a minute)."""
import csv, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from mb_planner.data import load_network
from mb_planner.sharing import HISTORY, replay_fair
from mb_planner.travel import build_travel

if __name__ == "__main__":
    net = load_network()
    rows = replay_fair(net, build_travel(net))
    with open(HISTORY, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "depot_id", "truck_id", "carrier", "cost_rm", "cheapest_truck_id", "cheapest_carrier", "cheapest_cost_rm"])
        w.writerows(rows)
    print(len(rows), "trips written to", HISTORY)
