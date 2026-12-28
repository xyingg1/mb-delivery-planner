"""Local planner server: serves the console and a small JSON API. Standard library
only. Binds to 127.0.0.1 by default (not exposed to the network)."""
from __future__ import annotations

import io
import json
import os
import socket
import ssl
import threading
import traceback
from dataclasses import replace
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import pandas as pd

from . import disruption as D
from .gps import GpsError, GpsStore, make_fix, parse_osmand, parse_time
from .data import _orders_from_df, check_inputs, load_network
from .live import BROWSER_MAPS_KEY, MAP_STYLES, live_travel, road_route
from .plan import build_plan, depot_day_orders
from .combine import suggest
from .proofs import ProofStore
from .sharing import recent_trips
from .travel import build_travel
from .validate import check_plan

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
AUDIT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "audit_log")
MAX_BODY = 5 * 1024 * 1024
NET = load_network()
TRAVEL = build_travel(NET)
GPS = GpsStore()
PROOFS = ProofStore()
PUBLIC_URL = ""          # address phones use; set by serve()


class BadRequest(Exception):
    pass


def _orders_from_payload(p):
    if not p.get("orders_csv"):
        return None
    df = pd.read_csv(io.StringIO(p["orders_csv"]))
    df.columns = [c.strip().lstrip("\ufeff") for c in df.columns]
    need = {"order_id", "model", "weight_kg", "volume_m3", "pickup_depot_id", "drop_dealer_id", "priority",
            "ready_datetime", "promised_start_datetime", "promised_end_datetime"}
    miss = need - set(df.columns)
    if miss:
        raise BadRequest(f"orders CSV is missing columns: {', '.join(sorted(miss))}")
    orders = _orders_from_df(df)
    issues = check_inputs(NET, orders)
    if issues:
        raise BadRequest(json.dumps({"input_issues": issues[:50]}))
    return orders


def _pool(p, moves=None):
    """All orders in play: the uploaded file or the loaded dataset, with the days that dealers
    agreed to change. moves = {order_id: new ISO date}. None = the untouched dataset."""
    uploaded, moves = _orders_from_payload(p), p.get("moves") if moves is None else moves
    if not moves:
        return uploaded
    pool, out = NET.orders if uploaded is None else uploaded, []
    for o in pool:
        to = date.fromisoformat(moves[o.order_id]) if o.order_id in moves else None
        if to and not 0 < (to - o.day).days <= 14:
            raise BadRequest(f"{o.order_id} can only move to a later day, at most 14 days")
        out.append(replace(o, day=to, ready=0.0) if to else o)
    return out


def _plan_one(p, day, depot, uploaded):
    """uploaded: all orders in play (see _pool), or None for the loaded dataset."""
    orders, deferred = depot_day_orders(NET, day, depot, None if uploaded is None else [o for o in uploaded if o.day == day])
    travel, prov = TRAVEL, {}
    if p.get("live"):
        ids = [depot] + sorted({o.dealer_id for o in orders})
        travel, prov = live_travel(NET, TRAVEL, day, datetime.combine(day, datetime.min.time()).replace(hour=8), ids)
    ms = p.get("max_stops")
    plan = build_plan(NET, day, depot, orders=orders, travel=travel,
                      exclude_trucks=tuple(p.get("exclude_trucks") or ()),
                      max_stops=int(ms) if ms not in (None, "", 0, "0") else None,
                      min_buffer=float(p["min_buffer"]) if p.get("min_buffer") not in (None, "") else None,
                      closed_models=p.get("closed_models") or None,
                      rate_multiplier=float(p.get("rate_multiplier") or 1.0),
                      input_file="uploaded CSV" if p.get("orders_csv") else "orders.csv", extra_unassigned=deferred,
                      fair_recent=recent_trips(day, depot, AUDIT) if p.get("fair_share") else None)
    if prov:
        plan["data_provenance"].update(prov)
    if travel is not TRAVEL:            # keep the live times, so later checks use the same ones
        plan["live_travel"] = {"legs": [[a, b, travel.leg_km_override.get((a, b)), m] for (a, b), m in travel.leg_minutes_override.items()],
                               "speed": travel.speed_factor}
    if p.get("moves"):
        plan["scenario"]["moves"] = p["moves"]
    return plan


def api_plan(p):
    if p["depot"] not in NET.depots:
        raise BadRequest(f"unknown depot {p['depot']}")
    return _plan_one(p, date.fromisoformat(p["date"]), p["depot"], _pool(p))


def api_day(p):
    """Every depot with orders on one day."""
    day, uploaded = date.fromisoformat(p["date"]), _pool(p)
    todays = NET.orders_on(day) if uploaded is None else [o for o in uploaded if o.day == day]
    return {"plans": [_plan_one(p, day, d, uploaded) for d in sorted({o.depot_id for o in todays})]}


def api_combine(p):
    """Per trip of a plan: what moving its cars to the next delivery day would save."""
    plan = p["plan"]
    moves = plan["scenario"].get("moves") or {}
    uploaded = _pool(p, moves)
    day, dep = date.fromisoformat(plan["scenario"]["date"]), plan["scenario"]["depot_id"]
    cache = {}
    out = {}
    for t in plan["trips"]:
        ids = [o for s in t["stops"] for o in s["order_ids"]]
        out[t["truck_id"]] = None if set(ids) & set(moves) else suggest(NET, TRAVEL, day, dep, ids, t["cost"]["total_rm"], uploaded, cache)
    return {"trips": out}


def _travel(plan):
    """The travel times the plan was made with."""
    lt = plan.get("live_travel")
    if not lt:
        return TRAVEL
    t = TRAVEL.copy()
    for a, b, km, mins in lt["legs"]:
        t.leg_minutes_override[(a, b)] = mins
        if km is not None:
            t.leg_km_override[(a, b)] = km
    t.speed_factor.update(lt["speed"])
    return t


def _plan_and_orders(p):
    plan = p["plan"]
    sc = plan["scenario"]
    if sc.get("input_file") != "uploaded CSV" and not sc.get("moves"):
        return plan, None
    orders = _pool(p, sc.get("moves") or {})
    if orders is None:
        raise BadRequest("this plan came from an orders file; send the file with it")
    return plan, [o for o in orders if o.depot_id == sc["depot_id"] and o.day.isoformat() == sc["date"]]


def api_delay(p):
    plan, orders = _plan_and_orders(p)
    return D.delay_replay(plan, NET, _travel(plan), p["trip_id"], int(p["stop"]), float(p["minutes"]),
                          p.get("event_time"), extra_unload=bool(p.get("unload")), orders=orders)


def api_breakdown(p):
    plan, orders = _plan_and_orders(p)
    return D.breakdown(plan, NET, _travel(plan), p["trip_id"], p["time"], orders=orders)


def api_event(p):
    plan, orders = _plan_and_orders(p)
    r = D.travel_event(plan, NET, _travel(plan), p["kind"], p["places"], float(p["factor"]), orders=orders)
    return r


def api_status(p):
    plan, orders = _plan_and_orders(p)
    delays = {k: tuple(v) for k, v in (p.get("delays") or {}).items()}
    return D.live_status(plan, NET, _travel(plan), p["now"], delays, orders=orders)


def api_check(p):
    plan, orders = _plan_and_orders(p)
    return check_plan(plan, NET, _travel(plan), orders)


def api_approve(p):
    """Mock dispatch: re-check, stamp and write the approved plan to the audit log."""
    plan, orders = _plan_and_orders(p)
    chk = check_plan(plan, NET, _travel(plan), orders)
    if chk["hard_violations"]:
        raise BadRequest(f"plan has {chk['hard_violations']} rule violation(s); not approved")
    now = datetime.now().replace(microsecond=0).isoformat()
    plan = dict(plan, plan_status="approved")
    plan["monitoring"] = dict(plan["monitoring"], approved_at=now, approved_by=p.get("approved_by", "planner"))
    os.makedirs(AUDIT, exist_ok=True)
    path = os.path.join(AUDIT, f"{plan['plan_id']}_{now.replace(':', '')}.json")
    with open(path, "w") as f:
        json.dump(plan, f, indent=1)
    return {"approved": True, "approved_at": now, "audit_file": os.path.basename(path), "plan": plan}


def api_road(p):
    pts = p.get("points") or []
    if not (2 <= len(pts) <= 25) or not all(isinstance(x, list) and len(x) == 2 for x in pts):
        raise BadRequest("points must be 2 to 25 [lat, lon] pairs")
    r = road_route([[float(a), float(b)] for a, b in pts])
    return r or {"coords": None, "note": "road routing unavailable; draw straight lines"}


def api_gps_session(p):
    return {"key": GPS.create(p["trip"])["key"]}


def api_gps_live(p):
    return {**GPS.live(p.get("have")), "phone_url": PUBLIC_URL}


# Used by phones: reachable from other devices, and each call needs a trip key.
def api_gps_fix(p):
    return GPS.add(p["key"], [make_fix(f.get("lat"), f.get("lon"), f.get("ts"), f.get("kmh"), f.get("acc"), f.get("hdg"),
                                       "test" if f.get("test") else "phone") for f in p["fixes"][:500]])


def api_gps_event(p):
    if p["kind"] != "arrived":
        raise BadRequest("a delivery needs the receiver's name and signature")
    return GPS.event(p["key"], p["stop"], p["kind"], p.get("ts"))


def api_gps_proof(p):
    key, trip, stop = GPS.signed_stop(p["key"], p["stop"])
    ts = parse_time(p.get("ts"))
    out = PROOFS.add(key, trip, stop, p.get("name"), p.get("sign"), p.get("photo"), p.get("note"), ts, p.get("test"))
    GPS.event(key, stop, "delivered", ts * 1000, out["name"])
    return out


PHONE_ROUTES = {"/api/gps/proof": api_gps_proof, "/api/gps/fix": api_gps_fix,
                "/api/gps/event": api_gps_event,
                "/api/gps/trip": lambda p: GPS.trip(p["key"])}
ROUTES = {"/api/gps/session": api_gps_session, "/api/gps/live": api_gps_live,
          "/api/gps/end": lambda p: GPS.end(p["key"]), "/api/gps/delete": lambda p: GPS.delete(p["key"]),
          "/api/proofs": lambda p: {"proofs": PROOFS.list()}, "/api/proof": lambda p: PROOFS.get(p["id"]),
          "/api/proof/delete": lambda p: PROOFS.delete(p["id"]),
          "/api/road": api_road, "/api/plan": api_plan, "/api/day": api_day, "/api/combine": api_combine, "/api/delay": api_delay, "/api/breakdown": api_breakdown,
          "/api/event": api_event, "/api/status": api_status, "/api/check": api_check, "/api/approve": api_approve}


class Handler(BaseHTTPRequestHandler):
    server_version = "MBPlanner/1.0"

    def log_message(self, fmt, *args):
        pass

    def _is_console(self):
        """True only for a browser on this computer. Requests from other devices, or passed on
        by a tunnel or proxy, may use the phone routes and nothing else."""
        h = self.headers
        host = (urlsplit("//" + (h.get("Host") or "")).hostname or "").lower()
        if self.client_address[0] not in ("127.0.0.1", "::1") or host not in ("127.0.0.1", "localhost", "::1"):
            return False
        if any(h.get(k) for k in ("X-Forwarded-For", "Forwarded", "CF-Connecting-IP", "X-Real-IP")):
            return False
        origin = h.get("Origin")
        return not origin or urlsplit(origin).netloc == h.get("Host")

    def _tracking_app(self, body=b""):
        q = dict(parse_qsl(urlsplit(self.path).query))
        try:
            if body.lstrip().startswith(b"{"):
                q.update(json.loads(body))
            elif body:
                q.update(parse_qsl(body.decode("utf-8", "replace")))
            key, fix = parse_osmand(q)
            GPS.add(key, [fix])
            return self._send(200, {"ok": True})
        except (GpsError, ValueError, AttributeError) as e:
            return self._send(400, {"error": str(e)})

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        path = path.rstrip("/") or "/"
        if path == "/gps":
            return self._tracking_app()
        if path == "/driver":
            with open(os.path.join(WEB, "driver.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if path == "/sign.js":
            with open(os.path.join(WEB, "sign.js"), "rb") as f:
                return self._send(200, f.read(), "application/javascript")
        if not self._is_console():
            return self._send(403, {"error": "open the planner on the computer it runs on"})
        if path == "/api/health":
            return self._send(200, {"ok": True, "engine": "set-partitioning + HiGHS", "orders": len(NET.orders)})
        if path == "/api/config":
            return self._send(200, {"map_styles": MAP_STYLES, "road_routing": True,
                                    "google_maps_key": BROWSER_MAPS_KEY,
                                    "google_server_routes": bool(os.environ.get("GOOGLE_MAPS_API_KEY"))})
        if path.startswith(("/vendor/", "/map/", "/models/", "/brand/")):
            full = os.path.realpath(os.path.join(WEB, path.lstrip("/")))
            if not full.startswith(tuple(os.path.realpath(os.path.join(WEB, d)) + os.sep for d in ("vendor", "map", "models", "brand"))) or not os.path.isfile(full):
                return self._send(404, {"error": "not found"})
            ctype = {".js": "application/javascript", ".css": "text/css", ".json": "application/json", ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml"}.get(os.path.splitext(full)[1], "application/octet-stream")
            with open(full, "rb") as f:
                return self._send(200, f.read(), ctype)
        files = {"/": ("index.html", "text/html; charset=utf-8"), "/index.html": ("index.html", "text/html; charset=utf-8"),
                 "/data.json": ("data.json", "application/json")}
        if path not in files:
            return self._send(404, {"error": "not found"})
        name, ctype = files[path]
        with open(os.path.join(WEB, name), "rb") as f:
            return self._send(200, f.read(), ctype)

    def do_POST(self):
        path = self.path.split("?")[0]
        path = path.rstrip("/") or "/"
        phone = path in PHONE_ROUTES or path == "/gps"
        if not phone and not self._is_console():
            return self._send(403, {"error": "open the planner on the computer it runs on"})
        fn = PHONE_ROUTES.get(path) or ROUTES.get(path)
        if fn is None and not phone:
            return self._send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._send(400, {"error": "bad request"})
        if n < 0 or n > (1_300_000 if path == "/api/gps/proof" else 256 * 1024 if phone else MAX_BODY):
            return self._send(413, {"error": "request too large"})
        if path == "/gps":
            return self._tracking_app(self.rfile.read(n))
        try:
            payload = json.loads(self.rfile.read(n) or b"{}")
            return self._send(200, fn(payload))
        except (BadRequest, KeyError, ValueError, StopIteration, AttributeError) as e:
            return self._send(400, {"error": str(e) or type(e).__name__})
        except Exception as e:
            traceback.print_exc()
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})


def lan_address():
    """This computer's address on the local network (no data is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as k:
        try:
            k.connect(("10.255.255.255", 1))
            return k.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def serve(host="127.0.0.1", port=8000, public_url="", cert="", key="", photos=False):
    global PUBLIC_URL
    httpd = ThreadingHTTPServer((host, port), Handler)
    scheme = "http"
    if cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key or None)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True, do_handshake_on_connect=False)
        scheme = "https"
    shown = lan_address() if host in ("0.0.0.0", "::") else host
    PUBLIC_URL = (public_url or f"{scheme}://{shown}:{port}").rstrip("/")
    print(f"MB delivery planner running at {scheme}://127.0.0.1:{port}  (Ctrl+C to stop)")
    if host != "127.0.0.1" or public_url:
        print(f"Phones connect to {PUBLIC_URL}  (driver page and GPS only)")
    if photos:
        from .photos import fetch_photos
        threading.Thread(target=fetch_photos, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return httpd
