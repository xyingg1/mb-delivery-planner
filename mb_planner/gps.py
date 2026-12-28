"""Live GPS intake. A dispatcher pairs a phone with one trip; the phone sends positions
with that trip's key. Works with the built-in driver page and with any app that speaks
the OsmAnd/Traccar format (for example the free, open-source Traccar Client).

The server only stores and serves positions. Arrival, ETA and alerts are worked out in
the console from the stored track, so a page reload always gives the same answer."""
from __future__ import annotations

import json
import math
import os
import secrets
import threading
import time
from datetime import datetime, timezone

LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gps_log")
KEEP_DAYS = 7            # position logs are deleted after this
SESSION_HOURS = 24       # a phone key stops working after this
MAX_FIXES = 20000
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


class GpsError(ValueError):
    pass


def parse_time(v, now=None):
    """Seconds, milliseconds or ISO 8601 -> seconds. Missing or future times become now."""
    now = time.time() if now is None else now
    if v in (None, ""):
        return now
    try:
        t = float(v)
        t = t / 1000 if t > 1e11 else t
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except ValueError:
            raise GpsError("bad timestamp")
        t = (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    if not math.isfinite(t):
        raise GpsError("bad timestamp")
    return min(t, now + 5)


def _num(v, default=None):
    try:
        f = float(v)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def make_fix(lat, lon, ts=None, speed_kmh=None, accuracy=None, heading=None, source="phone", now=None):
    lat, lon = _num(lat), _num(lon)
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        raise GpsError("bad position")
    r = lambda v, n: None if v is None or v < 0 else round(v, n)
    return {"lat": round(lat, 6), "lon": round(lon, 6), "ts": round(parse_time(ts, now), 1), "kmh": r(_num(speed_kmh), 1),
            "acc": r(_num(accuracy), 0), "hdg": r(_num(heading), 0), "src": source}


def parse_osmand(q):
    """OsmAnd/Traccar parameters, or Traccar Client's JSON body -> (key, fix)."""
    loc = q.get("location")
    if isinstance(loc, dict):
        c = loc.get("coords") or {}
        ms = _num(c.get("speed"))
        return str(q.get("device_id") or q.get("deviceid") or q.get("id") or ""), make_fix(
            c.get("latitude"), c.get("longitude"), loc.get("timestamp"), None if ms is None or ms < 0 else ms * 3.6,
            c.get("accuracy"), c.get("heading"), "tracking app")
    lat, lon = q.get("lat"), q.get("lon")
    if lat is None and isinstance(loc, str) and "," in loc:
        lat, lon = loc.split(",")[:2]
    kn = _num(q.get("speed"))                                   # knots in this format
    return str(q.get("id") or q.get("deviceid") or ""), make_fix(
        lat, lon, q.get("timestamp"), None if kn is None else kn * 1.852, q.get("accuracy"),
        q.get("bearing") or q.get("heading"), "tracking app")


class GpsStore:
    def __init__(self, log_dir=LOG_DIR):
        self.dir, self.lock, self.s = log_dir, threading.RLock(), {}
        self._load()
        self.purge()

    # ---- storage ----
    def _path(self, key):
        return os.path.join(self.dir, f"{key}.jsonl")

    def _write(self, key, rec):
        os.makedirs(self.dir, exist_ok=True)
        with open(self._path(key), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")

    def _load(self):
        if not os.path.isdir(self.dir):
            return
        for name in os.listdir(self.dir):
            p = os.path.join(self.dir, name)
            if not name.endswith(".jsonl"):
                continue
            if time.time() - os.path.getmtime(p) > KEEP_DAYS * 86400:
                os.remove(p)
                continue
            s = None
            with open(p, encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue                                # half-written last line after a crash
                    if "session" in r:
                        s = dict(r["session"], fixes=[], events=[])
                    elif s and "fix" in r:
                        s["fixes"].append(r["fix"])
                    elif s and "event" in r:
                        s["events"].append(r["event"])
                    elif s and "ended" in r:
                        s["ended"] = r["ended"]
            if s:
                self.s[s["key"]] = s

    # ---- console side ----
    def create(self, trip):
        if not isinstance(trip, dict) or not trip.get("truck") or not trip.get("stops"):
            raise GpsError("a trip with stops is needed")
        self.purge()
        with self.lock:
            for s in self.s.values():                           # one live phone per trip
                if not s["ended"] and s["trip"].get("uid") == trip.get("uid"):
                    self.end(s["key"])
            key = "".join(secrets.choice(ALPHABET) for _ in range(10))
            meta = {"key": key, "trip": trip, "created": time.time(), "ended": None}
            self.s[key] = dict(meta, fixes=[], events=[])
            self._write(key, {"session": meta})
        return self.s[key]

    def purge(self):
        with self.lock:
            for k in [k for k, s in self.s.items() if time.time() - s["created"] > KEEP_DAYS * 86400]:
                self.delete(k)

    def end(self, key):
        with self.lock:
            s = self._get(key)
            if not s["ended"]:
                s["ended"] = time.time()
                self._write(key, {"ended": s["ended"]})
        return {"ended": True}

    def delete(self, key):
        with self.lock:
            self._get(key)
            del self.s[key]
            if os.path.exists(self._path(key)):
                os.remove(self._path(key))
        return {"deleted": True}

    def live(self, have=None):
        """Sessions with only the fixes the console has not seen yet. have = {key: count}"""
        have = have or {}
        self.purge()
        with self.lock:
            out = []
            for k, s in self.s.items():
                n = int(have.get(k, 0))
                out.append({"key": k, "created": s["created"], "ended": s["ended"], "from": n, "fixes": s["fixes"][n:],
                            "events": s["events"], **({} if k in have else {"trip": s["trip"]})})
            return {"now": time.time(), "sessions": out}

    # ---- phone side ----
    def _get(self, key):
        s = self.s.get(str(key or "").strip().upper())
        if s is None:
            raise GpsError("unknown trip key")
        return s

    def _open(self, key):
        s = self._get(key)
        if s["ended"] or time.time() - s["created"] > SESSION_HOURS * 3600:
            raise GpsError("this trip is closed")
        return s

    def trip(self, key):
        s = self._open(key)
        return {"trip": s["trip"], "events": s["events"], "keep_days": KEEP_DAYS}

    def add(self, key, fixes):
        with self.lock:
            s = self._open(key)
            n = 0
            for f in sorted(fixes, key=lambda f: f["ts"]):
                last = s["fixes"][-1] if s["fixes"] else None
                if last and f["ts"] <= last["ts"]:
                    continue                                    # repeated or late packet
                if len(s["fixes"]) >= MAX_FIXES:
                    raise GpsError("track is full")
                s["fixes"].append(f)
                self._write(s["key"], {"fix": f})
                n += 1
            return {"saved": n}

    def signed_stop(self, key, stop):
        """Trip and stop number for a delivery confirmation (the trip must still be open)."""
        s = self._open(key)
        if not 0 <= int(stop) < len(s["trip"]["stops"]):
            raise GpsError("bad stop")
        return s["key"], s["trip"], int(stop)

    def event(self, key, stop, kind, ts=None, by=None):
        with self.lock:
            s = self._open(key)
            if kind not in ("arrived", "delivered") or not (0 <= int(stop) < len(s["trip"]["stops"])):
                raise GpsError("bad event")
            if any(e["stop"] == int(stop) and e["kind"] == kind for e in s["events"]):
                return {"saved": 0}
            e = {"stop": int(stop), "kind": kind, "ts": parse_time(ts), **({"by": by} if by else {})}
            s["events"].append(e)
            self._write(s["key"], {"event": e})
            return {"saved": 1}
