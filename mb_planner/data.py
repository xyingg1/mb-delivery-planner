"""Load and check the team's cleaned datasets."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, date

import pandas as pd

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def _clock(s) -> float:
    """'8:30 AM' / '8:30:00 AM' / '18:00' -> minutes after midnight."""
    s = str(s).strip()
    for fmt in ("%I:%M:%S %p", "%I:%M %p", "%H:%M:%S", "%H:%M"):
        try:
            t = datetime.strptime(s, fmt)
            return t.hour * 60 + t.minute + t.second / 60
        except ValueError:
            pass
    raise ValueError(f"Unrecognised time: {s!r}")


def _money(x) -> float:
    return float(str(x).replace(",", "").strip())


def _read(path: str) -> pd.DataFrame:
    df = pd.read_csv(path, encoding="utf-8-sig")
    df.columns = [c.strip() for c in df.columns]
    return df.loc[:, [c for c in df.columns if not c.lower().startswith("column")]]


@dataclass(frozen=True)
class Depot:
    depot_id: str
    name: str
    lat: float
    lon: float
    dock_open: float
    dock_close: float


@dataclass(frozen=True)
class Dealer:
    dealer_id: str
    name: str
    location: str
    state: str
    lat: float
    lon: float
    open: float
    close: float
    unload_minutes: float
    daily_limit: int


@dataclass(frozen=True)
class Truck:
    truck_id: str
    carrier: str
    type: str
    cap_kg: float
    cap_m3: float
    max_units: int
    fixed_cost: float
    cost_per_km: float
    avail_start: float
    avail_end: float
    max_route_minutes: float
    depot_id: str


@dataclass(frozen=True)
class Order:
    order_id: str
    model: str
    weight_kg: float
    volume_m3: float
    depot_id: str
    dealer_id: str
    day: date
    ready: float          # minutes after midnight on `day`
    win_start: float
    win_end: float
    priority: int


@dataclass
class Network:
    depots: dict
    dealers: dict
    trucks: dict
    orders: list
    issues: list = field(default_factory=list)

    def trucks_at(self, depot_id, exclude=()):
        return [t for t in self.trucks.values() if t.depot_id == depot_id and t.truck_id not in exclude]

    def orders_on(self, day, depot_id=None):
        return [o for o in self.orders if o.day == day and (depot_id is None or o.depot_id == depot_id)]

    def days(self):
        return sorted({o.day for o in self.orders})


def _orders_from_df(df: pd.DataFrame) -> list:
    def when(row, col):
        text = str(getattr(row, col)).strip()
        for fmt in ("%m/%d/%Y %H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                pass
        raise ValueError(f"{row.order_id}: {col} is \"{text}\". Use 2026-02-04 10:00 or 2/4/2026 10:00 (month first).")

    out = []
    for r in df.itertuples(index=False):
        rd, ps, pe = when(r, "ready_datetime"), when(r, "promised_start_datetime"), when(r, "promised_end_datetime")
        day = ps.date()
        base = datetime.combine(day, datetime.min.time())
        out.append(Order(
            order_id=str(r.order_id).strip(), model=str(r.model).strip(),
            weight_kg=float(r.weight_kg), volume_m3=float(r.volume_m3),
            depot_id=str(r.pickup_depot_id).strip(), dealer_id=str(r.drop_dealer_id).strip(),
            day=day,
            ready=(rd - base).total_seconds() / 60, win_start=(ps - base).total_seconds() / 60,
            win_end=(pe - base).total_seconds() / 60, priority=int(r.priority)))
    return out


def load_orders_csv(path: str) -> list:
    return _orders_from_df(_read(path))


def load_network(data_dir: str = DATA_DIR, orders_file: str = "orders.csv") -> Network:
    dep = _read(os.path.join(data_dir, "depots.csv"))
    dl = _read(os.path.join(data_dir, "dealers.csv"))
    tr = _read(os.path.join(data_dir, "trucks.csv"))
    depots = {r.depot_id: Depot(r.depot_id, r.name, float(r.lat), float(r.lon), _clock(r.dock_open), _clock(r.dock_close))
              for r in dep.itertuples(index=False)}
    dealers = {r.dealer_id: Dealer(r.dealer_id, r.dealer_name, r.location, r.state, float(r.lat), float(r.lon),
                                   _clock(r.window_start), _clock(r.window_end), float(r.unload_minutes), int(r.daily_limit))
               for r in dl.itertuples(index=False)}
    trucks = {r.truck_id: Truck(r.truck_id, r.carrier, r.type, float(r.capacity_weight_kg), float(r.capacity_volume_m3),
                                int(r.max_units), _money(r.fixed_cost), float(r.cost_per_km), _clock(r.available_start),
                                _clock(r.available_end), float(r.max_route_minutes), r.depot_id)
              for r in tr.itertuples(index=False)}
    orders = load_orders_csv(os.path.join(data_dir, orders_file))
    net = Network(depots, dealers, trucks, orders)
    net.issues = check_inputs(net, orders)
    return net


def check_inputs(net: Network, orders: list) -> list:
    """Input checks run before planning. Returns a list of issue dicts (empty = clean)."""
    issues = []
    seen = set()
    for o in orders:
        def add(code, msg):
            issues.append({"order_id": o.order_id, "code": code, "message": msg})
        if o.order_id in seen:
            add("duplicate_order", "Order ID appears more than once")
        seen.add(o.order_id)
        if o.depot_id not in net.depots:
            add("unknown_depot", f"Depot {o.depot_id} not in depots.csv")
        if o.dealer_id not in net.dealers:
            add("unknown_dealer", f"Dealer {o.dealer_id} not in dealers.csv")
        if o.win_end <= o.win_start:
            add("bad_window", "Promised end is not after promised start")
        if o.weight_kg <= 0 or o.volume_m3 <= 0:
            add("bad_size", "Weight or volume is not positive")
        fleet = net.trucks_at(o.depot_id)
        if fleet and not any(o.weight_kg <= t.cap_kg and o.volume_m3 <= t.cap_m3 for t in fleet):
            add("too_big", "No truck at the depot can carry this vehicle")
        if not fleet:
            add("no_fleet", f"No trucks based at {o.depot_id}")
    for t in net.trucks.values():
        if t.depot_id not in net.depots:
            issues.append({"truck_id": t.truck_id, "code": "unknown_depot", "message": f"Truck depot {t.depot_id} unknown"})
    return issues
