# MB Delivery Planner

AI planning agent for Mercedes-Benz vehicle deliveries (BIS3218 industry project).
It plans, optimises, monitors and re-plans car-carrier deliveries. It is built on
the team's method and JSON format (`D2_optimised_plan.json`, schema 1.0) and
reproduces the team's results exactly.

## Run it

Needs Python 3.10+.

```
pip install -r requirements.txt
python -m mb_planner serve            # open http://127.0.0.1:8000
```

The main job takes three steps on the **Plan** screen:

1. **Set up:** pick the date and depot. Optional: load your own orders file (CSV; a blank
   template is linked there) or open "More options" for unavailable trucks, closed-truck
   models, a stop limit, spare time and live travel times. Press **Make the plan**.
2. **Check:** a five-line pass or fail list, the cost, the map and each truck. Press
   **See inside the truck** to see which car sits in which slot. Press **Approve this plan**
   (the rules are checked again and the plan is saved in `audit_log/`).
3. **Send:** open the carrier bookings, dealer notices and load sheets, copy them into your
   email or dispatch system, and mark each as sent. The planner does not send them itself.

**Track** shows the trucks, **Delays** gives options when something goes wrong (choose one and the planner writes the
carrier and dealer messages with the new times), **Reports**
holds the savings, this plan's price comparison and the what-if tests. **Ask** answers
questions about the plan.

**Nearly empty trucks.** The Check screen shows how full each truck is, the cost per car and the
truck after each stop. If moving a trip's cars to the depot's next delivery day (at most 3 days
later) would save RM 100 or more, it says so and writes the message to the dealer. "The dealer
agreed" moves the cars and plans the later day; Set up has Undo. Trips with a priority 1 car are
never suggested. In the history this applies to 1,561 of 3,754 trips, median RM 1,446. Do not add
these savings up: one move changes the next day. The main results do not include them
(`mb_planner/combine.py`, `results/combine.json`, rebuilt by `tools/build_combine.py`).

**All depots at once.** "Plan all depots" plans every depot of the day, lists them with a
status, approves all ready plans with one button, then gives all bookings, dealer notices and
load sheets together.

**Delivery confirmation.** On the phone the driver presses "Sign for delivery". The dealer's name
and signature are required; a photo and a damage note are optional. Without signal the phone keeps
it and sends it later. See Reports, Proof of delivery. Files are in `proofs/`, kept for one year
(positions only 7 days). They hold personal data: keep the folder private.

**Fair sharing between carriers.** More options, "Share work between carriers". Off by default, so
the main results stay the cheapest plan. When on, a trip may move to a carrier with fewer trips in
the last 30 days for its number of trucks, if the day costs at most 5% more. Over the whole
history: 28 trucks get work instead of 16, for 2.0% more cost (`results/fair_history.csv`,
rebuilt by `tools/build_fair_history.py`).

**Tolls.** An estimate beside the cost, never inside it: RM 0.272 per km for lorries with three or
more axles, from published PLUS fares (Juru to Jalan Duta, RM 86.50), on 80% of each drive of
10 km or more (our assumptions). Put MB's real prices in `data/tolls.csv` (from_id, to_id, toll_rm);
they replace the estimate for those drives. Then run `tools/build_web_data.py` for the reports.

Command line:

```
python -m mb_planner plan --date 2026-02-04 --depot D2 --out plan.json
python -m mb_planner plan --date 2026-02-04 --depot D2 --max-stops 4 --min-buffer 0   # team settings
python -m mb_planner day --date 2024-02-06 --out day.json          # every depot
python -m mb_planner delay --plan plan.json --trip OPT-001 --stop 2 --minutes 60
python -m mb_planner breakdown --plan plan.json --trip OPT-001 --time 2026-02-04T10:30:00
python -m mb_planner check --plan plan.json                        # independent rule check
python -m mb_planner scenarios --out scenarios.json
python -m mb_planner replay --out replay.csv                       # all 707 days, about 35 s
python -m pytest -q                                                # 62 tests
```

**Google Maps.** Every trip has **Open in Google Maps**: the driver's route with all
stops, in Google Maps, no key needed. For Google Maps inside the console (road routes,
live traffic layer, Google distance and time per trip), set a browser key restricted
to your site:

```
export GOOGLE_MAPS_API_KEY=...          (Routes API: live traffic times and road shapes)
python -m mb_planner livetest           (checks Google, open road data and weather)
export MB_GOOGLE_MAPS_BROWSER_KEY=...   (optional, Maps JavaScript API, HTTP-referrer restricted)
python -m mb_planner serve
```

On Windows type `set` instead of `export`. Then choose "Live roads and traffic" under More options.
Google only knows future traffic: for a day that is over, the planner asks for the next same weekday.

Google Maps is optional; without keys the console uses the free maps below.

**Plan replay.** Until a phone is connected, Track replays the planned day (clock, moving
trucks, event list). It is labelled as a replay. Live GPS takes its place.

**Car photos.** On first start the planner downloads nine photos of real Mercedes-Benz cars,
one per model line, from Wikimedia Commons into `web/models/` and shows them in the truck
slots. They are free to use with credit (CC BY-SA); authors and licences are in
`web/models/photos.json` and under "Photo credits". `--no-photos` skips this;
`python -m mb_planner photos` retries it. You can also add your own photo for a model inside
the truck view (kept in that browser only). Without a photo, a drawing is shown.

**Partner logo.** Put the logo file MB authorises you to use in `web/brand/` as
`logo.svg` or `logo.png`; it appears above the title in your local copy.

**Opening screen.** An animated dot-matrix LED wall (saloon, alloy wheel, LED headlights,
loaded carrier), drawn in code, with no image or video files. It shows once per browser
session; "Opening screen" at the bottom of the page brings it back. Track has a matching LED
strip that shows the selected truck's progress and the cars still on board. Both stand
still when the device is set to reduce motion.

**Notes.** "Leave a note" at the bottom of the page lets pilot users record bugs, ideas
and questions with the screen and plan attached, then copy them to the project team.

**Maps: free and open source, no key.**
- *Street map* (when the planner runs on your computer): OpenFreeMap vector tiles with
  OpenStreetMap data, drawn by MapLibre and Leaflet. To self-host, set `MB_MAP_STYLE` to
  your own MapLibre style address.
- *Offline map*: 195,247 junctions and 258,662 road links from OpenStreetMap, stored in
  `web/map/`. It covers Klang Valley to Seremban and also finds the road routes, so both
  work with no internet. It is used by itself if the street map cannot be reached. Outside
  that area, routes come from OSRM when reachable, otherwise straight lines.
- Road distance is shown next to the plan's estimate. Plans and costs still use
  straight line x 1.3, as in MB's metadata.

**Live GPS.** Tracks real phones, one per trip:

```
python -m mb_planner serve --phones                     # phones on the same Wi-Fi
python -m mb_planner serve --public-url https://...     # from the road, through an https tunnel or server
python -m mb_planner serve --phones --cert c.pem --key k.pem     # own certificate
```

Open Track, press Connect a phone, and scan the code. Phone browsers share location only
on https addresses. On plain Wi-Fi use the free Traccar Client app with the server address and
identifier shown (any app that sends the OsmAnd format to `/gps` works). The screen shows
position, arrivals (within 300 m), deliveries, ETA per stop, and warnings for late stops, no
signal, standing still and leaving the route. "Run a GPS test" drives a pretend phone.

Other devices can reach only the driver page and GPS intake, and each needs the trip's key. The
console itself opens only on the computer it runs on. Positions are kept in `gps_log/` and deleted
after 7 days, or at once with Delete track.

**Inside the truck.** Click the truck drawing, or **Inside truck** on any trip. You
see both decks slot by slot with each Mercedes-Benz model, its order, dealer, stop,
weight and volume; slot, weight and volume meters; how many more of each model still
fit; and the loading sequence (last delivery loaded first). From there you can
approve the trip, send the booking to the carrier, copy the load sheet or swap the
truck (re-plans without it).

Live data is optional. Set `GOOGLE_MAPS_API_KEY` for Google Routes traffic times
and use `--live` or the console switch. MET Malaysia weather (data.gov.my) needs
no key. Both connectors fall back to the distance model if they are unreachable,
and say so in the plan's `data_provenance`.

## Folders

| Folder | What is in it |
|---|---|
| `mb_planner/` | The engine: `data` (load and check inputs), `travel` (distance, time, traffic/weather/closure hooks), `routing` (stop jobs, timing, best stop order), `optimiser` (candidate routes + set partitioning with HiGHS, baseline), `pricing` (per-km vs zone), `validate` (independent checker), `plan` (team JSON output), `explain` (plain-language summary), `disruption` (delay, unloading delay, breakdown, closure, weather, live status), `scenarios`, `replay`, `live` (Google Routes, MET Malaysia), `server`, `__main__` (command line) |
| `data/` | The team's cleaned datasets, unchanged |
| `web/` | Console (`index.html`) and its saved results (`data.json`, built by `tools/build_web_data.py`) |
| `tests/` | 62 tests, plus the team's three output files used as reference |
| `results/` | Plans, a delay and a breakdown example, scenarios, and the full replay (with and without the 4-stop limit) |
| `docs/SYSTEM_DESIGN.md` | Method, requirement-by-requirement coverage, test evidence, risk register, what MB still needs to supply |

## Headline results (707 days, 6,974 orders, 2 Jan 2024 – 18 Nov 2026)

| | One truck per dealer | Planner |
|---|---|---|
| Truck trips | 5,846 | 3,754 (−35.8%) |
| Distance | 360,883 km | 293,272 km (−18.7%) |
| Cost (per-km charging) | RM 8,907,029 | RM 6,006,905 (−32.6%, about RM 1.0M a year) |
| Cars delivered in their window | 6,974 | 6,974 |
| Rule violations (independent check) | 0 | 0 |

Every depot-day solve was proven optimal; the slowest took 5.5 s.
With the team's 4-stop limit the planner costs RM 6,070,085, which is RM 63,180 more.
