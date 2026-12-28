"""Build web/map/*.json, the offline map and road network used by the console.

Usage: python tools/build_map_data.py NETWORK_DIR NATURAL_EARTH_DIR
  NETWORK_DIR        folder with network_nodes.parquet and network_edges.parquet
                     (OpenStreetMap drivable roads, Klang Valley to Seremban, ODbL)
  NATURAL_EARTH_DIR  folder with the ne_10m_*.json files (public domain)
Needs pyarrow, pyproj, shapely and scipy (only for rebuilding, not for running)."""
import base64, json, os, sys
import numpy as np, pandas as pd
from pyproj import Transformer
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra
from shapely.geometry import box, shape

NET, NE = sys.argv[1:3]
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "map")
os.makedirs(OUT, exist_ok=True)

n = pd.read_parquet(f"{NET}/network_nodes.parquet"); e = pd.read_parquet(f"{NET}/network_edges.parquet")
lon, lat = Transformer.from_crs(32647, 4326, always_xy=True).transform(n.x.values, n.y.values)
N = len(n); ix = pd.Series(np.arange(N), index=n.osmid)
u, v, L = ix[e.u].values, ix[e.v].values, e.length.values.astype(float)
local = n.local.values
fast = ~local[u] & ~local[v]                       # both ends are motorway/trunk junctions

# The source has no road class. Main roads are the ones many best routes share.
rng = np.random.default_rng(4); src = rng.choice(N, 260, replace=False)
use = np.zeros(len(u)); w = L / np.where(fast, 90, 45)
eid = csr_matrix((np.arange(1, len(u) + 1), (u, v)), shape=(N, N))
for it in range(2):
    use[:] = 0
    G = csr_matrix((np.maximum(w, 1e-6), (u, v)), shape=(N, N))
    for s in range(0, len(src), 20):
        dist, pred = dijkstra(G, indices=src[s:s + 20], return_predecessors=True)
        for d, p in zip(dist, pred):
            order = np.argsort(-d); cnt = np.ones(N)
            pp = p[order]
            for a, b in zip(order.tolist(), pp.tolist()):
                if b >= 0: cnt[b] += cnt[a]
            ok = np.nonzero(p >= 0)[0]
            use[np.asarray(eid[p[ok], ok]).ravel() - 1] += cnt[ok]
    m = np.where(fast, 90, np.where(use > np.quantile(use, .93), 60, np.where(use > np.quantile(use, .80), 48, 32)))
    w = L / m
q1, q2 = np.quantile(use, [.93, .80])
cls = np.where(fast, 0, np.where(use > q1, 1, np.where(use > q2, 2, 3)))

# Spatial order keeps the deltas small
xi, yi = np.round(lon * 1e5).astype(int), np.round(lat * 1e5).astype(int)
def spread(a):
    a = a.astype(np.uint64); r = np.zeros_like(a)
    for b in range(17): r |= ((a >> np.uint64(b)) & np.uint64(1)) << np.uint64(2 * b)
    return r
order = np.argsort(spread(xi - xi.min()) | (spread(yi - yi.min()) << np.uint64(1)))
new = np.empty(N, int); new[order] = np.arange(N); u, v = new[u], new[v]; xi, yi = xi[order], yi[order]

def varint(vals, out):
    for a in vals:
        a = int(a); a = (a << 1) ^ (a >> 63)
        while a > 127: out.append((a & 127) | 128); a >>= 7
        out.append(a)
nb = bytearray(); varint(np.ravel(np.c_[np.diff(xi, prepend=0), np.diff(yi, prepend=0)]), nb)
und = {}
for a, b, l, c in zip(u.tolist(), v.tolist(), L.tolist(), cls.tolist()):
    k = (a, b) if a < b else (b, a); r = und.setdefault(k, [0, l, c]); r[0] |= 1 if a < b else 2; r[1] = min(r[1], l); r[2] = min(r[2], c)
keys = sorted(k for k in und if k[0] != k[1]); eb = bytearray(); pa = 0
cosl = np.cos(np.radians(3.05))
for a, b in keys:
    f, l, c = und[(a, b)]; ch = np.hypot((xi[a] - xi[b]) * 1.11195 * cosl, (yi[a] - yi[b]) * 1.11195)
    ex = max(0, int(round((l - ch) / 5)))           # extra length over the straight line, 5 m units
    varint([a - pa, ((b - a) << 4) | (c << 2) | f, ex], eb); pa = a
json.dump({"source": "OpenStreetMap contributors, ODbL 1.0, extract of 24 November 2026, via github.com/mahbubchula/malaysia-ev-charging-accessibility",
           "note": "Road classes are estimated from how many best routes use each road", "n": N, "m": len(keys), "scale": 1e5,
           "nodes": base64.b64encode(bytes(nb)).decode(), "edges": base64.b64encode(bytes(eb)).decode()},
          open(f"{OUT}/roads.json", "w"), separators=(",", ":"))

# Peninsular Malaysia context from Natural Earth
bb = box(99.2, 0.9, 105.2, 7.2)
def rings(g, tol):
    g = shape(g).intersection(bb).simplify(tol); out = []
    for p in getattr(g, "geoms", [g]):
        if p.is_empty: continue
        if p.geom_type == "Polygon": out.append([[round(y, 4), round(x, 4)] for x, y in p.exterior.coords])
        elif p.geom_type == "LineString": out.append([[round(y, 4), round(x, 4)] for x, y in p.coords])
    return out
rd = lambda f: json.load(open(f"{NE}/{f}.json"))["features"]
ctx = {"source": "Natural Earth 1:10m, public domain",
       "land": [r for f in rd("ne_10m_land") for r in rings(f["geometry"], .0015) if len(r) > 3],
       "states": [r for f in rd("ne_10m_admin_1_states_provinces") if f["properties"].get("adm0_a3") == "MYS" and f["geometry"] for r in rings(f["geometry"], .003)],
       "urban": [r for f in rd("ne_10m_urban_areas") for r in rings(f["geometry"], .002)],
       "roads": [r for f in rd("ne_10m_roads") if f["geometry"] and f["properties"].get("type") != "Ferry Route" for r in rings(f["geometry"], .001)],
       "places": [[f["properties"].get("NAME") or f["properties"].get("name"), round(f["geometry"]["coordinates"][1], 3), round(f["geometry"]["coordinates"][0], 3), f["properties"].get("SCALERANK", 8)]
                  for f in rd("ne_10m_populated_places") if bb.contains(shape(f["geometry"]))]}
json.dump(ctx, open(f"{OUT}/context.json", "w"), separators=(",", ":"))
print({k: len(x) for k, x in ctx.items() if k != "source"}, N, len(keys), np.bincount(cls))
for f in ("roads", "context"): print(f, os.path.getsize(f"{OUT}/{f}.json") // 1024, "KB")
