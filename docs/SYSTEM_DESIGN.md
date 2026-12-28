# MB Delivery Planner: system design, coverage and risks

Owner: XinYing (system developer). Built on the team's planner outputs of 27 Dec 2026.

## 1. What the system does

A planner opens a day and a depot. The system then:

1. **Checks the input:** duplicate IDs, unknown dealers or depots, bad windows, cars too big for every truck, and dealer daily limits.
2. **Plans:** it groups each dealer's cars into one stop (the team rule), lists every feasible truck route, and picks the cheapest set that delivers every car exactly once, with each truck used at most once (set partitioning, solved to proven optimality with HiGHS).
3. **Proves the plan:** an independent checker re-computes every route from the raw data. The plan is then compared with today's practice (one truck per dealer) and priced both per km and by zone.
4. **Explains:** a plain-language summary says why each truck was chosen and how late it can leave.
5. **Dispatches on approval:** the plan is re-checked and stamped, then written to an audit log. Nothing is sent without approval.
6. **Monitors and recovers:** live ETAs, risk flags and dealer alerts. It handles traffic delays, unloading delays, breakdowns, road closures and weather. It ranks the recovery options by fewest late cars, then cost plus RM 10 per late minute (our assumption, `LATE_MINUTE_RM`); a planner chooses one.

## 2. Method: the team's, kept and extended

| Item | Team output | This system |
|---|---|---|
| Optimiser | Candidate routes + set partitioning, HiGHS ("Optimal", 600 candidates) | Same model, `scipy.optimize.milp` (HiGHS). Reproduces 600 candidates, T012 + T025, RM 2,636.31 |
| Baseline | 5 trucks, RM 6,950.92 | Same: one truck per dealer with the best truck choice (an assignment solved by the same MILP), so savings are never overstated |
| Pricing | Zone RM 7,375; tariff change RM 424.08; saving 62.07% | Same figures, plus the zone price of the optimised plan and a break-even rate |
| Delay replay | 30 min on T012: no violations | Same result and fields, plus ranked recovery options and dealer alerts |
| Max stops | 4 (own assumption) | Configurable; default none. The limit costs RM 63,180 over the history and doubles cost on the team's own case (RM 2,636 vs RM 1,423) |
| Risk control | none | Multi-stop routes must keep ≥ 30 min delay buffer (configurable); single-stop routes exempt, so no car is refused because of it |
| Departure | ready + loading | Departure is pushed later so the first dealer does not wait, without using up the buffer (the brief's "reduce waiting time") |
| Schema | 1.0 | 1.1 = every 1.0 field kept, new fields only added (tested) |

Rules applied (all checked independently): capacity in slots, kg and m³; cars ready before loading; dock and truck hours; 30 min loading; promised window at service start; dealer opening hours, with unloading finished before closing; unload minutes per stop (dealer data); truck available end; max route minutes; one route per truck per day; dealer daily limit; optional closed-carrier rule by model.

## 3. Coverage of the brief

| Brief item | Where | Evidence |
|---|---|---|
| Plan, optimise, execute, monitor | Plan (Set up, Check, Send), Track and Delays screens; `plan`, `optimiser`, `server /api/approve`, `disruption` | Tests `test_server_end_to_end`, `test_live_status_alerts` |
| Prove quality: cost, utilisation, delivery time, route efficiency, constraint fulfilment | Metrics in every plan; Results screen; `results/replay_all_days.csv` | 707 days: −32.6% cost, −35.8% trips, −18.7% km, cars per trip 1.19 → 1.86, 100% on time, 0 violations |
| Test demand scenarios | Scenarios screen; `results/scenarios.json` | S1 to S9: normal, peak, +50%, ×2, truck shortage, AMG closed carrier, KL rain, road closure; all cars planned, 0 violations |
| Truck selection | Optimiser picks truck type and size per route; closed-carrier rule | `test_closed_carrier_rule` |
| Route optimisation, multi-hop | Up to 6 stops per route seen in the history | Replay: 1,239 routes have 2 or more stops |
| Traffic, tolls, road restrictions, weather | Travel hooks (speed, detour, live leg times); Google Routes and MET Malaysia connectors | Rain and closure scenarios; connector tests with recorded replies. Tolls are estimated and shown beside the cost (`tolls.py`); real prices go in `data/tolls.csv` |
| Zone → per-km charging | Pricing comparison on every plan; rate slider | Team case: zone RM 7,375 → per-km optimised RM 1,423 |
| Cost estimation | Per trip and per plan, both tariffs | Checker recomputes cost to the sen |
| Scheduling, reduce waiting | Ready → load → depart timing; first-stop waiting removed | Team case, same routes: dealer waiting 46.7 min → 20.7 min |
| Risk management: unloading delay, breakdown, road closure | `delay_replay(extra_unload)`, `breakdown`, `travel_event` | Tests for each |
| Live data (Waze/Google) | `live.py` | Works offline; **not yet run against the live APIs** (needs a key and network) |
| Google Maps | Open-in-Google-Maps link per trip (driver route); Google Maps mode with Directions and traffic layer (browser key); Google Routes road shapes and traffic times (server key) | Link works without a key; map mode checked against a stand-in library; live key test still to do |
| Real-time tracking, ETAs, alerts (good to have) | Live GPS screen; `gps.py`; `web/driver.html`; Traccar/OsmAnd intake | Tested end to end with a simulated phone location in a browser: position, arrival, delivery, ETA, late, no-signal and off-route warnings, restart, access rules. Not yet tested on a real phone on the road |
| Truck selection by space | Inside-truck view: deck slots, kg, m³, how many more of each model fit, loading sequence | Uses truck capacities from trucks.csv and car sizes from orders |
| Natural-language insights, what-if | `explain.py`; Ask screen (offline answers, Claude when available); live re-plan settings | — |
| Prediction layer (ML) | Not built: the lecturer allowed dropping ML | ETAs come from the distance model or live feed |
| Strategy layer (network design) | Not built | Possible next step |

## 4. Test evidence

- `pytest`: 62 tests pass. They cover:
  - exact reproduction of the team's plan, pricing, schema and delay replay;
  - the checker catching 9 kinds of planted errors;
  - impossible orders, no trucks left, dealer limits, the closed-carrier rule and input errors;
  - 40 random days;
  - every scenario;
  - every recovery type;
  - connector failure modes;
  - the server end to end (good and bad requests).
- Full replay: 3,180 depot-days with 0 violations, all solves optimal, no day worse than the baseline, and the smallest multi-stop buffer 30.1 min.
- Console: loaded in a headless browser with no script errors, at both desktop and 400 px widths, with and without the server.

## 5. Risk register

"No risk" is not possible for a planning system. The aim is that every known risk has a control and a stated owner.

| Risk | Effect | Control in the system | Still open / owner |
|---|---|---|---|
| Distances are straight line × 1.3, not roads | ETAs and km off on some legs | 30 min buffer on multi-stop routes; Google Routes connector; costs recomputed per km | MB to supply a road distance matrix or an API key (MB IT) |
| Zone tariff bands are illustrative | Zone saving figure uncertain | Labelled illustrative everywhere; per-km saving does not depend on it | MB to supply the carrier rate card (MB logistics) |
| Truck–model compatibility unknown | A car on the wrong carrier type | Closed-carrier rule ready (by model keyword) | MB to confirm which models need closed carriers |
| Tolls are an estimate | Real tolls differ per route | Shown beside the cost, never in it; one rate per km from published class 3 fares | MB fills in `data/tolls.csv` |
| Online map service may change or stop | No online street map | Built-in offline map and router take over; `MB_MAP_STYLE` for self-hosting | MB to self-host for production |
| Driver location is personal data | Privacy complaint or legal issue (Malaysia's PDPA) | Shared only while the driver has it on, per trip, notice on the page, deleted after 7 days | MB to confirm consent wording and retention |
| Offline road classes are estimated and some bends are straight | Route may differ from the best real one | Road distance is information only; costs unchanged | Replace with a full OSRM or MB route data |
| Live APIs untested in this environment | Connector may need adjusting | Fail-safe fallback; parsing tested with recorded replies | First live run with a key (team) |
| Transfer time and standby dispatch (30 and 15 min) are assumptions | Rescue timings optimistic or pessimistic | Shown in option text; values in `disruption.py` | Carrier to confirm |
| Solver stops early on a much bigger day | Plan not proven optimal | 30 s limit; falls back to the baseline if worse; status shown | Largest real day solves in 5.5 s |
| Wrong input data | Bad plan | Input checks reject the file with reasons; checker before approval | Data owner |
| Plan sent without review | Operational error | Draft by default; approval re-checks the rules; audit log | Planner |
| Order data is simulated | Results may differ in production | Scenarios and stress tests; replay method can rerun on real history | MB to share real history |
