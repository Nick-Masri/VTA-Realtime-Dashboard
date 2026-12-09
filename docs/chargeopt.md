# chargeopt — depot charge scheduling for battery-electric buses

Given a fleet, the day's blocks, a depot and an electricity tariff, `chargeopt`
decides which bus runs which block and when each bus charges. It covers every
block it can, then makes the electricity bill as small as it can: time-of-use
energy plus the demand charge on peak draw. It reports the saving against
**charge-on-arrival**, where every bus plugs in when it gets back and charges
at full power until full.

The model is a mixed-integer program solved with Pyomo and HiGHS, both open
source, so there is no solver licence to buy. See
[optimization.md](optimization.md) for the formulation.

## Quick start

```bash
uv sync                                    # or: uv sync --extra mapie
uv run chargeopt validate examples/demo
uv run chargeopt run examples/demo --out results/
```

`results/` then holds:

| File | Contents |
|---|---|
| `summary.json` | status, block-days covered, and optimized vs baseline: energy cost/day, peak kW, kWh, $/kWh, monthly bill, monthly saving |
| `assignments.csv` | `day, block_id, bus_id, start, end` — one row per block per day; `bus_id` is empty if no bus could run it |
| `schedule.csv` | `bus_id, day, clock, plugged_in, grid_kw, pack_kw, energy_kwh, soc_pct` — every bus, every 15 minutes |

Exit status: `0` solved, `1` no schedule found, `2` bad input. Every input
problem is listed at once, with its file and row.

From Python:

```python
from chargeopt import load_case, solve

case = load_case("examples/demo")
result = solve(case.fleet, case.blocks, case.depot, case.tariff, case.config)
result.status, result.summary["monthly_saving"]
result.assignment_table(); result.schedule_table()
```

`solve()` takes DataFrames and dataclasses, so the inputs can come from a
database just as easily as from files.

## A case folder

Copy `examples/templates/` and fill it in. `examples/demo/` is a worked
example: six 440 kWh buses, five blocks, and four 49 kW chargers on a
summer weekday time-of-use tariff.

### `buses.csv`: one row per bus available to the depot

| Column | Required | Meaning |
|---|---|---|
| `bus_id` | yes | Any label, unique |
| `battery_kwh` | yes | **Usable** pack capacity, kWh |
| `soc_pct` | yes | State of charge when planning starts, 0–100 (`85` or `85%`) |
| `kwh_per_mile` | no | This bus's consumption. Blank means the config default. Use it to tell 40-ft from 60-ft coaches |

### `blocks.csv`: one row per block, repeated every day of the plan

| Column | Meaning |
|---|---|
| `block_id` | Unique label |
| `start`, `end` | Pull-out and pull-in clock times: `05:45`, `17:30`, `5:45 PM` or GTFS `25:10:00`. A block may run past midnight |
| `miles` | Total miles **including deadhead** |

Times are rounded up to the next quarter hour. Each bus runs at most one
block per day.

**From GTFS.** If the agency's feed has `block_id` in `trips.txt`, run:

```bash
uv run chargeopt gtfs-blocks path/to/gtfs --service-id WEEKDAY --deadhead-miles 6 --out blocks.csv
```

For each block, this takes the first departure, the last arrival and the
summed trip distance. Distance comes from `shapes.txt`, or from straight lines
between stops for trips without a shape. GTFS has no deadhead or layover
energy: add a per-block allowance with `--deadhead-miles`, or edit the miles
afterwards.

### `depot.yml`

```yaml
chargers: 4              # buses that can be plugged in at once
charger_kw: 150          # rated power to the pack, per charger
grid_kw: 500             # most the depot may draw at once
charger_efficiency: 0.94 # optional

# Optional: behind-the-meter solar and storage. Leave out if the depot has none.
solar_peak_kw: 250       # array AC rating; a clear-day curve 06:30-19:30 is assumed
# solar_kw: [0, 0, ...]  # or a typical day's output, 24 hourly / 96 quarter-hourly kW
storage_kwh: 500         # stationary battery
storage_kw: 250
storage_efficiency: 0.9  # round trip
storage_soc: 0.5         # each operating day starts and must end here
storage_reserve: 0.1     # never discharged below
```

With solar or storage the plan decides what the meter draws: it charges buses
from the sun when they are home, banks midday solar in the battery for the
evening, and discharges to shave the peak. Solar the depot cannot use is
curtailed; nothing is exported. The baseline is given the same hardware
(solar offsets load, battery on a store-surplus / discharge-into-load rule),
so the quoted saving is what scheduling adds, not what owning the panels does.
`Result.site` has the per-quarter meter, solar and storage figures.

### `tariff.yml`

```yaml
name: PG&E BEV-2-S          # free text
demand_charge_per_kw: 20.0  # $/kW of monthly peak; take it from the rate schedule
periods:                    # first match wins; end is exclusive; may wrap midnight
  - {start: "16:00", end: "21:00", price: 0.45}
  - {start: "09:00", end: "14:00", price: 0.12}
default_price: 0.25         # $/kWh for anything no period covers
```

You can give `hourly:` (24 prices from midnight) or `quarter_hourly:` (96)
instead of `periods`. The same day's prices apply to every day of the plan.

### `config.yml` (optional)

| Setting | Default | Meaning |
|---|---|---|
| `consumption_mode` | `fixed` | `fixed` uses miles × kWh/mile. `point` and `interval` need a consumption model (below) |
| `kwh_per_mile` | `2.5` | For buses without their own rate |
| `horizon_days` | `3` | Plan length, solved one operating day at a time |
| `day_start` | `"03:00"` | Where each day's window begins |
| `start_time` | `null` | When the plan is built. Earlier quarters of day one are frozen and blocks that have already left are skipped. `null` plans every day in full |
| `reserve_fraction` | `0.2` | Charge every bus always keeps |
| `end_soc_mode` | `start` | Each bus must end the plan with at least its starting charge (`start`), only the reserve (`reserve`), or `end_soc_fraction` of its pack (`fraction`) |
| `charge_windows_per_day` | `2` | Separate charging sessions per bus per day |
| `price_demand` | `true` | Price the peak while planning |
| `time_limit_s` | `300` | For the whole solve. The best plan found by then is returned |
| `mip_gap` | `0.03` | Stop within 3% of optimal |

## Energy per block

- **Flat** (`fixed`, the default): miles × kWh/mile. This needs nothing an
  agency doesn't already have. Use measured fleet averages for the season.
- **Consumption model** (`point` or `interval`): `solve(..., predictor=f)`
  accepts any `f(pairs, alpha)` that takes a list of `(bus_id, miles)` and
  returns a frame with `pred` and `high` as a percentage of pack capacity.
  `interval` plans against the upper end of a conformal band, so the schedule
  survives roughly the 95th-percentile day. `chargeopt.mapie.MapiePredictor`
  wraps the bundled model:

  ```bash
  uv sync --extra mapie   # scikit-learn 1.2.2, Python <= 3.11
  uv run chargeopt run case/ --model ML_models/mapie_energy_consumption_model.sav --weather weather.yml
  ```

  That model was trained on **VTA's** coaches and expects numeric VTA coach
  numbers, so don't use it for another fleet without retraining. If the model
  is missing or fails, the run falls back to the flat rate, and
  `summary.consumption` says so.

## Reading the saving

The baseline charges on arrival on the **same block assignments** that the
plan chose. Two things differ, and both are reported:

- **When** energy is bought. The rate paid ($/kWh) is the like-for-like
  number.
- **How much** is bought. Charge-on-arrival fills every pack. The plan charges
  only to its end-of-horizon target.

The monthly figures are 30 × an average **service day** (a day offered the
full set of blocks) plus the demand charge, billed once on the highest metered
15-minute peak. A first day with no service left on it, such as a plan built
late in the evening, is not averaged in; `summary.service_days` says how many
days the figures rest on. See *Monthly bill* in
[optimization.md](optimization.md).

## Known limits

See *Known limits* in [optimization.md](optimization.md). The ones an agency
will notice first:

- One block per bus per day.
- Chargers are identical.
- There is no CC/CV taper, so a pack accepts rated power at any state of
  charge.
- The demand charge is a flat $/kW on the plan's peak, so on-peak and
  any-time demand charges are not separated.
- The same tariff applies every day.
