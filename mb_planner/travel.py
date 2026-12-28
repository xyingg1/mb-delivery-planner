"""Distance and travel-time model, with hooks for traffic, weather and closures."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .config import ASSUMPTIONS


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


@dataclass
class TravelModel:
    """Road km = straight line x road_factor; minutes = km / speed.

    Disruption hooks (all default to no effect):
      speed_factor[place_id]   -> multiply speed on legs touching that place (rain: 0.75)
      detour_factor[place_id]  -> multiply km on legs touching that place (road closure)
      leg_minutes_override[(a,b)] -> live ETA minutes from a routing API
    """
    points: dict                     # id -> (lat, lon)
    road_factor: float = ASSUMPTIONS["road_factor"]
    speed_kmh: float = ASSUMPTIONS["speed_kmh"]
    speed_factor: dict = field(default_factory=dict)
    detour_factor: dict = field(default_factory=dict)
    leg_minutes_override: dict = field(default_factory=dict)
    leg_km_override: dict = field(default_factory=dict)
    _cache: dict = field(default_factory=dict, repr=False)

    def km(self, a: str, b: str) -> float:
        if a == b:
            return 0.0
        if (a, b) in self.leg_km_override:
            return self.leg_km_override[(a, b)]
        key = (a, b)
        if key not in self._cache:
            (la, lo), (lb, lob) = self.points[a], self.points[b]
            self._cache[key] = haversine_km(la, lo, lb, lob) * self.road_factor
        f = max(self.detour_factor.get(a, 1.0), self.detour_factor.get(b, 1.0))
        return self._cache[key] * f

    def minutes(self, a: str, b: str) -> float:
        if a == b:
            return 0.0
        if (a, b) in self.leg_minutes_override:
            return self.leg_minutes_override[(a, b)]
        sf = min(self.speed_factor.get(a, 1.0), self.speed_factor.get(b, 1.0))
        return self.km(a, b) / (self.speed_kmh * sf) * 60.0

    def copy(self) -> "TravelModel":
        return TravelModel(self.points, self.road_factor, self.speed_kmh, dict(self.speed_factor),
                           dict(self.detour_factor), dict(self.leg_minutes_override), dict(self.leg_km_override))


def build_travel(net) -> TravelModel:
    pts = {d.depot_id: (d.lat, d.lon) for d in net.depots.values()}
    pts.update({d.dealer_id: (d.lat, d.lon) for d in net.dealers.values()})
    return TravelModel(pts)
