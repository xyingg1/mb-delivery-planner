"""Delivery confirmation: who received the cars, with a signature and an optional photo.
One file per dealer stop in proofs/, kept 365 days (positions are kept only 7 days)."""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import threading
import time

DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "proofs")
KEEP_DAYS = 365
MAX_SIGN, MAX_PHOTO = 150_000, 700_000


class ProofError(ValueError):
    pass


def _image(v, kind, limit):
    head, magic = {"png": ("data:image/png;base64,", b"\x89PNG"), "jpeg": ("data:image/jpeg;base64,", b"\xff\xd8\xff")}[kind]
    if not isinstance(v, str) or not v.startswith(head):
        raise ProofError("the picture could not be read")
    try:
        raw = base64.b64decode(v[len(head):], validate=True)
    except (binascii.Error, ValueError):
        raise ProofError("the picture could not be read")
    if not raw.startswith(magic):
        raise ProofError("the picture could not be read")
    if len(raw) > limit:
        raise ProofError("the picture is too large")
    return v


class ProofStore:
    def __init__(self, folder=DIR):
        self.dir, self.lock = folder, threading.RLock()
        self.purge()

    def _files(self):
        return sorted(n for n in os.listdir(self.dir) if n.endswith(".json")) if os.path.isdir(self.dir) else []

    def purge(self):
        with self.lock:
            for n in self._files():
                p = os.path.join(self.dir, n)
                if time.time() - os.path.getmtime(p) > KEEP_DAYS * 86400:
                    os.remove(p)

    def add(self, key, trip, stop, name, sign, photo=None, note="", ts=None, test=False):
        name, note = " ".join(str(name or "").split()), " ".join(str(note or "").split())[:300]
        if not 2 <= len(name) <= 80:
            raise ProofError("type the name of the person who received the cars")
        s = trip["stops"][stop]
        rec = {"id": f"{re.sub(r'[^A-Z0-9]', '', key.upper())}-{stop + 1}", "date": trip.get("date"), "truck": trip["truck"],
               "carrier": trip.get("carrier"), "depot": trip.get("depot"), "stop": stop, "dealer": s["name"], "cars": s.get("cars", []),
               "orders": s.get("orders", []), "name": name, "note": note, "test": bool(test), "ts": ts or time.time(),
               "sign": _image(sign, "png", MAX_SIGN), "photo": _image(photo, "jpeg", MAX_PHOTO) if photo else None}
        with self.lock:
            os.makedirs(self.dir, exist_ok=True)
            p = os.path.join(self.dir, rec["id"] + ".json")
            if os.path.exists(p):
                raise ProofError("this delivery is already confirmed")
            with open(p + ".part", "w", encoding="utf-8") as f:
                json.dump(rec, f)
            os.replace(p + ".part", p)
        return self.short(rec)

    @staticmethod
    def short(r):
        return {**{k: v for k, v in r.items() if k not in ("sign", "photo")}, "has_photo": bool(r["photo"])}

    def list(self):
        self.purge()
        with self.lock:
            out = []
            for n in self._files():
                with open(os.path.join(self.dir, n), encoding="utf-8") as f:
                    out.append(self.short(json.load(f)))
        return sorted(out, key=lambda r: -r["ts"])

    def _path(self, pid):
        if not re.fullmatch(r"[A-Z0-9]+-\d+", str(pid)):
            raise ProofError("unknown confirmation")
        p = os.path.join(self.dir, f"{pid}.json")
        if not os.path.isfile(p):
            raise ProofError("unknown confirmation")
        return p

    def get(self, pid):
        with self.lock, open(self._path(pid), encoding="utf-8") as f:
            return json.load(f)

    def delete(self, pid):
        with self.lock:
            os.remove(self._path(pid))
        return {"deleted": True}
