"""Planning assumptions. Every number here is either from MB's metadata or is
flagged as an assumption so it can be replaced when MB supplies the real value."""

ASSUMPTIONS = {
    # From MB metadata (Depots/Dealers/Trucks/Orders metadata files)
    "distance_model": "haversine_x_1.3",
    "road_factor": 1.3,
    "speed_kmh": 63.0,
    "loading_minutes": 30.0,
    # Team decisions (kept from the team's planner output, schema 1.0)
    "fixed_cost_per_route": True,
    "truck_route_limit_per_day": 1,
    "dealer_orders_batched": True,
    # The team used 4. None = no artificial limit (truck capacity and time still apply).
    "max_dealer_stops_per_route": None,
    "unload_time_basis": "per_stop_dealer_unload_minutes",
    "service_must_finish_before_dealer_close": True,
    "truck_model_compatibility": "not_verified",
    "tolls": "not_included",
    "weather_traffic": "scenario_or_live_adapter",
    "zone_tariff_mode": "illustrative",
}

# Illustrative zone tariff: truck fixed fee + band fee by round-trip km.
# The first three bands reproduce the team's reference (RM 7,375 for D2, 4 Feb 2026).
# Bands above 100 km are an extension for regional depots. Replace with MB's rate card.
ZONE_BANDS = [  # (upper_km_inclusive, band_fee_rm)
    (25.0, 100.0),
    (50.0, 175.0),
    (100.0, 350.0),
    (200.0, 600.0),
    (400.0, 1000.0),
    (float("inf"), 1500.0),
]

# Solver settings
SOLVER_TIME_LIMIT_S = 30.0
UNASSIGNED_PENALTY_RM = 1_000_000.0      # per job; priority 1 weighs most
PRIORITY_WEIGHT = {1: 3.0, 2: 2.0, 3: 1.0}

# Risk control: a multi-stop route must keep at least this many minutes of delay
# buffer (how late it can leave and still meet every window). Single-stop routes are
# exempt, so no order is refused because of this rule.
MIN_BUFFER_MULTI_STOP = 30.0

# Monitoring
RISK_AMBER_PCT = 50.0   # share of a stop's buffer consumed by a delay
RISK_RED_PCT = 100.0

SCHEMA_VERSION = "1.1"   # team schema 1.0 + additive fields only
LATE_MINUTE_RM = 10.0                    # our assumption: what one minute of dealer lateness is worth when ranking recovery options
