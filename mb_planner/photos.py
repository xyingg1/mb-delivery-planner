"""Car photos for the truck view: downloads one openly licensed photo per model line
from Wikimedia Commons. Authors and licences are in web/models/photos.json."""
from __future__ import annotations

import json
import os
import time
from urllib.parse import quote
from urllib.request import Request, urlopen

MODELS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "models")
BASE = "https://commons.wikimedia.org/wiki/Special:FilePath/"
AGENT = "MB-delivery-planner/1.0 (student project; downloads nine photos once)"


def fetch_photos(folder=MODELS, base=BASE, width=1280, pause=1.0, say=print):
    """Download the photos that are not there yet. Returns (saved, failed)."""
    with open(os.path.join(folder, "photos.json"), encoding="utf-8") as f:
        photos = json.load(f)["photos"]
    saved, failed = [], []
    for key, p in photos.items():
        dest = os.path.join(folder, key + ".jpg")
        if os.path.isfile(dest):
            continue
        try:
            req = Request(base + quote(p["file"].replace(" ", "_")) + f"?width={width}", headers={"User-Agent": AGENT})
            with urlopen(req, timeout=25) as r:
                data = r.read(8_000_000)
            if data[:3] != b"\xff\xd8\xff":
                raise ValueError("not a JPEG")
            with open(dest + ".part", "wb") as f:
                f.write(data)
            os.replace(dest + ".part", dest)
            saved.append(key)
        except (OSError, ValueError) as e:
            failed.append((key, str(e)))
            if len(failed) == 2 and not saved:      # no internet: stop trying
                break
        time.sleep(pause)
    if saved:
        say(f"Car photos: saved {len(saved)} from Wikimedia Commons (credits in web/models/photos.json)")
    if failed:
        say(f"Car photos: could not download ({failed[0][1]}). The planner shows drawings for those models.")
    return saved, failed
