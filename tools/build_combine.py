"""For every trip in the history: is it worth waiting for the next delivery day?
-> results/combine.json, used by the online copy (a few minutes)."""
import json, os, sys
from datetime import date
from multiprocessing import Pool
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from mb_planner.combine import suggest
from mb_planner.data import load_network
from mb_planner.travel import build_travel
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NET = load_network(); TR = build_travel(NET)

def one(rows):
    out, cache = {}, {}
    for r in rows:
        for t in r["trips"]:
            s = suggest(NET, TR, date.fromisoformat(r["date"]), r["depot_id"], [o for x in t["stops"] for o in x[1]], t["cost"], None, cache)
            if s:
                out[f"{r['date']}|{r['depot_id']}|{t['truck_id']}"] = s
    return out

if __name__ == "__main__":
    rows = json.load(open(os.path.join(ROOT, "out_replay_None.json")))
    by = {}
    for r in rows:
        by.setdefault(r["depot_id"], []).append(r)
    chunks = [v[i:i + 60] for v in by.values() for i in range(0, len(v), 60)]
    out = {}
    with Pool(2) as pool:
        for o in pool.imap_unordered(one, chunks):
            out.update(o)
    json.dump(out, open(os.path.join(ROOT, "results", "combine.json"), "w"), separators=(",", ":"))
    s = sorted(v["saving_rm"] for v in out.values())
    print(len(out), "trips could wait; median saving RM", s[len(s) // 2], "max", s[-1])
