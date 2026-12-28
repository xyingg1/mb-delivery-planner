"""Live data adapters (brief: 'consume live data from Waze or Google').

Both adapters are optional and fail safe: if there is no API key, no network, a
timeout or an unexpected reply, the planner keeps the distance model and records
that in eta_source. Nothing here can stop a plan from being produced."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta

OSRM_URL = os.environ.get("MB_OSRM_URL", "https://router.project-osrm.org")
# Free, open-source street map (OpenStreetMap data, MapLibre styles, no key). Point
# MB_MAP_STYLE at your own OpenFreeMap or other MapLibre style to self-host.
MAP_STYLES = ([os.environ["MB_MAP_STYLE"]] if os.environ.get("MB_MAP_STYLE") else
              ["https://tiles.openfreemap.org/styles/dark", "https://tiles.openfreemap.org/styles/positron"])
GOOGLE_ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
BROWSER_MAPS_KEY = os.environ.get("MB_GOOGLE_MAPS_BROWSER_KEY", "")   # referrer-restricted key for the console map
GOOGLE_MATRIX_URL = "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix"
METMY_URL = "https://api.data.gov.my/weather/forecast"
TIMEOUT_S = 6

# MET Malaysia (data.gov.my) forecast wording -> speed factor
WEATHER_RULES = [("ribut petir", 0.7), ("hujan lebat", 0.7), ("tiada hujan", 1.0), ("hujan", 0.85)]


def _post(url, body, headers):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
        return json.loads(r.read().decode())


def _get(url):
    with urllib.request.urlopen(url, timeout=TIMEOUT_S) as r:
        return json.loads(r.read().decode())


def parse_google_matrix(reply, ids):
    """reply: list of elements from computeRouteMatrix. Returns {(a,b): (km, minutes)}."""
    out = {}
    for el in reply:
        if el.get("condition", "ROUTE_EXISTS") != "ROUTE_EXISTS" or "duration" not in el:
            continue
        a, b = ids[el["originIndex"]], ids[el["destinationIndex"]]
        if a == b:
            continue
        out[(a, b)] = (el.get("distanceMeters", 0) / 1000.0, float(str(el["duration"]).rstrip("s")) / 60.0)
    return out


def why(e):
    """Short reason a service failed, including Google's own words (wrong key, API not enabled...)."""
    if isinstance(e, urllib.error.HTTPError):
        try:
            j = json.loads(e.read().decode())
            j = j[0] if isinstance(j, list) else j
            return f"{e.code}: {j['error']['message']}"[:300]
        except Exception:
            return f"HTTP {e.code}"
    return type(e).__name__ if not isinstance(e, urllib.error.URLError) else f"no connection ({e.reason})"[:160]


def traffic_time(departure, now=None):
    """Google only accepts future times. For a past day use the next same weekday and hour."""
    now = now or datetime.now(departure.tzinfo)
    while departure <= now + timedelta(minutes=2):
        departure += timedelta(days=7)
    return departure


def google_legs(travel, ids, departure: datetime, api_key=None, post=_post):
    """Traffic-aware leg times for every pair in ids. Returns (legs, provenance)."""
    key = api_key or os.environ.get("GOOGLE_MAPS_API_KEY")
    if not key:
        return {}, "distance_model (no GOOGLE_MAPS_API_KEY)"
    when = traffic_time(departure)
    wp = [{"waypoint": {"location": {"latLng": {"latitude": travel.points[i][0], "longitude": travel.points[i][1]}}}}
          for i in ids]
    body = {"origins": wp, "destinations": wp, "travelMode": "DRIVE", "routingPreference": "TRAFFIC_AWARE",
            "departureTime": when.astimezone().isoformat()}
    headers = {"Content-Type": "application/json", "X-Goog-Api-Key": key,
               "X-Goog-FieldMask": "originIndex,destinationIndex,duration,distanceMeters,condition"}
    try:
        return parse_google_matrix(post(GOOGLE_MATRIX_URL, body, headers), ids), "google_routes_traffic_aware" + (
            "" if when == departure else f" (expected traffic for {when:%A %d %b %Y, %H:%M}, because the planned day is over)")
    except Exception as e:  # network, quota, bad key, bad JSON
        return {}, f"distance_model (Google Routes unavailable: {why(e)})"


def apply_legs(travel, legs):
    t = travel.copy()
    for (a, b), (km, mins) in legs.items():
        t.leg_km_override[(a, b)] = km
        t.leg_minutes_override[(a, b)] = mins
    return t


def weather_factor(text):
    s = (text or "").lower()
    for k, f in WEATHER_RULES:
        if k in s:
            return f
    return 1.0


def parse_metmy(records, place_to_location):
    """records: data.gov.my forecast list. place_to_location: {place_id: location_name}.
    Uses the worse of the morning and afternoon forecasts (delivery hours)."""
    by_loc = {}
    for r in records:
        name = (r.get("location") or {}).get("location_name", "")
        f = min(weather_factor(r.get("morning_forecast")), weather_factor(r.get("afternoon_forecast")))
        by_loc[name.lower()] = min(f, by_loc.get(name.lower(), 1.0))
    return {p: by_loc[loc.lower()] for p, loc in place_to_location.items() if loc.lower() in by_loc and by_loc[loc.lower()] < 1.0}


def metmy_speed_factors(day, place_to_location, get=_get):
    try:
        recs = get(f"{METMY_URL}?filter={day.isoformat()}@date&limit=1000")
        return parse_metmy(recs, place_to_location), "metmy_forecast"
    except Exception as e:
        return {}, f"no weather adjustment (MET Malaysia unavailable: {type(e).__name__})"


def default_place_locations(net):
    """Dealer/depot -> forecast location name. Uses the dealer's town; MB/IT should
    confirm each mapping against the data.gov.my location list once online."""
    m = {d.dealer_id: d.location.split("(")[0].split(",")[-1].strip() for d in net.dealers.values()}
    m.update({d.depot_id: d.name.replace("MB ", "").replace(" Depot", "") for d in net.depots.values()})
    return m


def live_travel(net, travel, day, departure, ids, use_google=True, use_weather=True):
    """Travel model with whatever live data is reachable, plus where each part came from."""
    prov = {}
    t = travel
    if use_google:
        legs, prov["traffic"] = google_legs(travel, ids, departure)
        if not legs:   # no Google key or unreachable: road distances from OSRM (no traffic)
            first = prov["traffic"]
            legs, prov["traffic"] = osrm_legs(travel, ids)
            if "unavailable" in first:
                prov["traffic"] += "; " + first
        if legs:
            t = apply_legs(t, legs)
    if use_weather:
        f, prov["weather"] = metmy_speed_factors(day, default_place_locations(net))
        if f:
            t = t.copy() if t is travel else t
            t.speed_factor.update(f)
    return t, prov


# ---------- OSRM (open road network, no key) ----------
_ROUTE_CACHE = {}


def parse_osrm_route(reply):
    """OSRM /route reply -> {'coords': [[lat, lon], ...], 'km': float, 'minutes': float} or None."""
    if not reply or reply.get("code") != "Ok" or not reply.get("routes"):
        return None
    r = reply["routes"][0]
    coords = [[c[1], c[0]] for c in r["geometry"]["coordinates"]]
    return {"coords": coords, "km": r["distance"] / 1000.0, "minutes": r["duration"] / 60.0}


def decode_polyline(enc):
    """Google encoded polyline -> [[lat, lon], ...]"""
    pts, i, lat, lon = [], 0, 0, 0
    while i < len(enc):
        vals = []
        for _ in range(2):
            shift = result = 0
            while True:
                b = ord(enc[i]) - 63
                i += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            vals.append(~(result >> 1) if result & 1 else result >> 1)
        lat += vals[0]
        lon += vals[1]
        pts.append([lat / 1e5, lon / 1e5])
    return pts


def parse_google_route(reply):
    if not reply or not reply.get("routes"):
        return None
    r = reply["routes"][0]
    enc = (r.get("polyline") or {}).get("encodedPolyline")
    if not enc:
        return None
    return {"coords": decode_polyline(enc), "km": r.get("distanceMeters", 0) / 1000.0,
            "minutes": float(str(r.get("duration", "0s")).rstrip("s")) / 60.0, "source": "google_routes"}


def google_route(points, api_key=None, post=_post):
    key = api_key or os.environ.get("GOOGLE_MAPS_API_KEY")
    if not key:
        return None
    wp = lambda p: {"location": {"latLng": {"latitude": p[0], "longitude": p[1]}}}
    body = {"origin": wp(points[0]), "destination": wp(points[-1]), "intermediates": [wp(p) for p in points[1:-1]],
            "travelMode": "DRIVE", "routingPreference": "TRAFFIC_AWARE"}
    headers = {"Content-Type": "application/json", "X-Goog-Api-Key": key,
               "X-Goog-FieldMask": "routes.polyline.encodedPolyline,routes.distanceMeters,routes.duration"}
    try:
        return parse_google_route(post(GOOGLE_ROUTES_URL, body, headers))
    except Exception:
        return None


def road_route(points, get=_get, post=_post):
    """points: [[lat, lon], ...] in visiting order. Returns road geometry, or None (caller
    then draws straight lines). Results are cached for the session."""
    key = tuple((round(a, 5), round(b, 5)) for a, b in points)
    if key in _ROUTE_CACHE:
        return _ROUTE_CACHE[key]
    g = google_route(points, post=post)        # Google first when a server key is set
    if g is not None:
        _ROUTE_CACHE[key] = g
        return g
    path = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in points)
    try:
        res = parse_osrm_route(get(f"{OSRM_URL}/route/v1/driving/{path}?overview=full&geometries=geojson"))
    except Exception:
        res = None
    if res is not None:
        res["source"] = "osrm"
        _ROUTE_CACHE[key] = res
    return res


def parse_osrm_table(reply, ids):
    if not reply or reply.get("code") != "Ok":
        return {}
    out = {}
    for i, a in enumerate(ids):
        for j, b in enumerate(ids):
            if i == j:
                continue
            d, t = reply["distances"][i][j], reply["durations"][i][j]
            if d is not None and t is not None:
                out[(a, b)] = (d / 1000.0, t / 60.0)
    return out


def osrm_legs(travel, ids, get=_get):
    """Road km and free-flow minutes between every pair (no traffic)."""
    path = ";".join(f"{travel.points[i][1]:.6f},{travel.points[i][0]:.6f}" for i in ids)
    try:
        return parse_osrm_table(get(f"{OSRM_URL}/table/v1/driving/{path}?annotations=distance,duration"), ids), "osrm_road_network"
    except Exception as e:
        return {}, f"distance_model (OSRM unavailable: {type(e).__name__})"


def self_test(net, travel, say=print):
    """python -m mb_planner livetest: one small request to each live service."""
    a, b = "D2", "hss-04"
    km, mins = travel.km(a, b), travel.minutes(a, b)
    say(f"Test drive: {net.depots[a].name} to {net.dealers[b].name} {net.dealers[b].location}. "
        f"Planner estimate without live data: {km:.1f} km, {mins:.0f} min.")
    soon = datetime.now().replace(microsecond=0) + timedelta(minutes=10)
    ok = True
    if os.environ.get("GOOGLE_MAPS_API_KEY"):
        legs, prov = google_legs(travel, [a, b], soon)
        ok = bool(legs)
        say(f"Google live traffic: WORKS. {legs[(a, b)][0]:.1f} km, {legs[(a, b)][1]:.0f} min if you leave now." if legs
            else f"Google live traffic: DOES NOT WORK. {prov}")
    else:
        ok = False
        say("Google live traffic: no key set. Type: export GOOGLE_MAPS_API_KEY=your-key")
    legs, prov = osrm_legs(travel, [a, b])
    say(f"Open road data (no key, no traffic): {'WORKS' if legs else 'DOES NOT WORK. ' + prov}")
    f, prov = metmy_speed_factors(datetime.now().date(), default_place_locations(net))
    say("Weather, MET Malaysia: " + (f"WORKS. Rain expected near {len(f)} of our places today." if prov == "metmy_forecast"
                                     else f"DOES NOT WORK. {prov}"))
    return ok
