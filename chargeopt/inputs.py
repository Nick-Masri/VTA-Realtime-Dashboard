"""Inputs an agency fills in, and the checks run on them before any solve.

Four things describe a depot-day, each with a file format documented in
docs/chargeopt.md and a template under examples/templates/:

    buses.csv    bus_id, battery_kwh, soc_pct[, kwh_per_mile]
    blocks.csv   block_id, start, end, miles
    depot.yml    chargers, charger_kw, grid_kw[, charger_efficiency,
                 solar_kw | solar_peak_kw, storage_kwh, storage_kw, ...]
    tariff.yml   demand_charge_per_kw plus time-of-use energy prices

and an optional config.yml of solver settings (see Config).

Every check collects its problems and raises them together, so a spreadsheet
with five mistakes is fixed in one round rather than five.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field, fields
from typing import Optional

import pandas as pd
import yaml

QUARTERS_PER_DAY = 96


class InputError(ValueError):
    """One or more problems with the inputs, listed one per line."""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__('\n'.join(f'- {p}' for p in self.problems))


# --------------------------------------------------------------------------- time

_CLOCK = re.compile(r'^\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])?\s*$')


def clock_minutes(value) -> int:
    """Minutes after midnight for '05:45', '17:30', '05:45 PM' or GTFS '25:10:00'.

    GTFS lets a service day run past 24:00; those wrap onto the next morning,
    which is where a daily-repeating schedule puts them anyway.
    """
    if isinstance(value, pd.Timestamp):
        return value.hour * 60 + value.minute
    match = _CLOCK.match(str(value))
    if not match:
        raise ValueError(f"not a clock time: {value!r} (use HH:MM)")
    hour, minute, _, meridiem = match.groups()
    hour, minute = int(hour), int(minute)
    if minute > 59:
        raise ValueError(f"not a clock time: {value!r}")
    if meridiem:
        if not 1 <= hour <= 12:
            raise ValueError(f"not a 12-hour time: {value!r}")
        hour = hour % 12 + (12 if meridiem.lower() == 'pm' else 0)
    return (hour * 60 + minute) % (24 * 60)


def clock_quarter(value) -> int:
    """The quarter-hour index a clock time falls in, rounded up.

    Rounded up to match the original scheduler: a bus leaving at 05:50 is
    counted as leaving at the 06:00 boundary.
    """
    return math.ceil(clock_minutes(value) / 15)


def quarter_clock(quarter: int) -> str:
    minutes = (int(quarter) % QUARTERS_PER_DAY) * 15
    return f'{minutes // 60:02d}:{minutes % 60:02d}'


# --------------------------------------------------------------------------- fleet

_FLEET_ALIASES = {'vehicle': 'bus_id', 'bus': 'bus_id', 'id': 'bus_id',
                  'soc': 'soc_pct', 'battery': 'battery_kwh'}


def _percent(value):
    if isinstance(value, str):
        value = value.strip().rstrip('%')
    return float(value)


def normalize_fleet(frame: pd.DataFrame, default_battery_kwh: Optional[float] = None
                    ) -> pd.DataFrame:
    """Canonical columns bus_id, battery_kwh, soc_pct, kwh_per_mile (may be NaN).

    Accepts the portal's own column names (vehicle, soc as '85%') so the same
    loader serves the app and an agency's CSV.
    """
    df = frame.rename(columns={k: v for k, v in _FLEET_ALIASES.items()
                               if k in frame.columns and v not in frame.columns}).copy()
    problems = []
    for column in ('bus_id', 'soc_pct'):
        if column not in df.columns:
            problems.append(f"buses: missing column '{column}'")
    if 'battery_kwh' not in df.columns:
        if default_battery_kwh is None:
            problems.append("buses: missing column 'battery_kwh'")
        else:
            df['battery_kwh'] = default_battery_kwh
    if problems:
        raise InputError(problems)
    if df.empty:
        raise InputError(['buses: no buses listed'])

    df['bus_id'] = df['bus_id'].astype(str).str.strip()
    if 'kwh_per_mile' not in df.columns:
        df['kwh_per_mile'] = float('nan')

    for n, row in df.reset_index(drop=True).iterrows():
        label = f"buses row {n + 1} ({row['bus_id']})"
        try:
            soc = _percent(row['soc_pct'])
            if not 0 <= soc <= 100:
                problems.append(f"{label}: soc_pct {soc} is outside 0-100")
        except (TypeError, ValueError):
            problems.append(f"{label}: soc_pct {row['soc_pct']!r} is not a number")
        try:
            if not float(row['battery_kwh']) > 0:
                problems.append(f"{label}: battery_kwh must be positive")
        except (TypeError, ValueError):
            problems.append(f"{label}: battery_kwh {row['battery_kwh']!r} is not a number")
        rate = row['kwh_per_mile']
        if pd.notna(rate):
            try:
                if not float(rate) > 0:
                    problems.append(f"{label}: kwh_per_mile must be positive")
            except (TypeError, ValueError):
                problems.append(f"{label}: kwh_per_mile {rate!r} is not a number")
    dupes = df['bus_id'][df['bus_id'].duplicated()].unique()
    if len(dupes):
        problems.append(f"buses: duplicate bus_id {', '.join(dupes)}")
    if problems:
        raise InputError(problems)

    df['soc_pct'] = df['soc_pct'].map(_percent)
    df['battery_kwh'] = df['battery_kwh'].astype(float)
    df['kwh_per_mile'] = pd.to_numeric(df['kwh_per_mile'], errors='coerce')
    return df[['bus_id', 'battery_kwh', 'soc_pct', 'kwh_per_mile']].reset_index(drop=True)


# --------------------------------------------------------------------------- blocks

_BLOCK_ALIASES = {'block_startTime': 'start', 'block_endTime': 'end',
                  'Mileage': 'miles', 'mileage': 'miles', 'block': 'block_id'}


def normalize_blocks(frame: pd.DataFrame) -> pd.DataFrame:
    """Canonical columns block_id, start, end (as HH:MM), miles,
    start_q, end_q (quarter-hour indices)."""
    df = frame.rename(columns={k: v for k, v in _BLOCK_ALIASES.items()
                               if k in frame.columns and v not in frame.columns}).copy()
    missing = [c for c in ('block_id', 'start', 'end', 'miles') if c not in df.columns]
    if missing:
        raise InputError([f"blocks: missing column '{c}'" for c in missing])
    if df.empty:
        raise InputError(['blocks: no blocks listed'])

    df['block_id'] = df['block_id'].astype(str).str.strip()
    problems = []
    starts, ends = [], []
    for n, row in df.reset_index(drop=True).iterrows():
        label = f"blocks row {n + 1} ({row['block_id']})"
        try:
            starts.append(clock_quarter(row['start']))
        except ValueError as exc:
            problems.append(f"{label}: start {exc}")
            starts.append(None)
        try:
            ends.append(clock_quarter(row['end']))
        except ValueError as exc:
            problems.append(f"{label}: end {exc}")
            ends.append(None)
        try:
            if not float(row['miles']) > 0:
                problems.append(f"{label}: miles must be positive")
        except (TypeError, ValueError):
            problems.append(f"{label}: miles {row['miles']!r} is not a number")
        if starts[-1] is not None and starts[-1] == ends[-1]:
            problems.append(f"{label}: starts and ends in the same quarter-hour")
    dupes = df['block_id'][df['block_id'].duplicated()].unique()
    if len(dupes):
        problems.append(f"blocks: duplicate block_id {', '.join(dupes)}")
    if problems:
        raise InputError(problems)

    df = df.reset_index(drop=True)
    df['start_q'] = starts
    df['end_q'] = ends
    df['start'] = df['start'].map(_hhmm)
    df['end'] = df['end'].map(_hhmm)
    df['miles'] = df['miles'].astype(float)
    return df[['block_id', 'start', 'end', 'miles', 'start_q', 'end_q']]


def _hhmm(value):
    minutes = clock_minutes(value)
    return f'{minutes // 60:02d}:{minutes % 60:02d}'


# --------------------------------------------------------------------------- depot

def solar_shape(peak_kw, sunrise='06:30', sunset='19:30'):
    """A clear-day PV output curve: a half-sine from sunrise to sunset, kW per quarter.

    A stand-in for a site that knows only its array's AC rating. A measured or
    PVWatts profile given as solar_kw is better and takes precedence.
    """
    rise, set_ = clock_minutes(sunrise), clock_minutes(sunset)
    out = []
    for q in range(QUARTERS_PER_DAY):
        mid = q * 15 + 7.5
        x = (mid - rise) / (set_ - rise)
        out.append(peak_kw * math.sin(math.pi * x) if 0 < x < 1 else 0.0)
    return out


@dataclass
class Depot:
    """Chargers and the service, plus optional behind-the-meter solar and storage.

    solar_kw          a typical day's PV output, 24 hourly or 96 quarter-hourly kW
    solar_peak_kw     or just the array's AC rating; a clear-day curve is assumed
    storage_kwh/_kw   stationary battery energy and power (both 0 = none)
    storage_efficiency  round trip, split evenly between charge and discharge
    storage_soc       state of charge each operating day starts and must end at
    storage_reserve   fraction never discharged below
    """
    chargers: int
    charger_kw: float
    grid_kw: float
    charger_efficiency: float = 0.94
    solar_kw: Optional[list] = None
    solar_peak_kw: float = 0.0
    storage_kwh: float = 0.0
    storage_kw: float = 0.0
    storage_efficiency: float = 0.9
    storage_soc: float = 0.5
    storage_reserve: float = 0.1

    @property
    def solar_profile(self):
        """PV output per quarter of the clock day, kW (all zero without solar)."""
        if self.solar_kw is not None:
            if len(self.solar_kw) == 24:
                return [float(v) for v in self.solar_kw for _ in range(4)]
            return [float(v) for v in self.solar_kw]
        if self.solar_peak_kw > 0:
            return solar_shape(self.solar_peak_kw)
        return [0.0] * QUARTERS_PER_DAY

    @property
    def has_storage(self):
        return self.storage_kwh > 0 and self.storage_kw > 0

    def _check_site(self, problems):
        if self.solar_kw is not None:
            try:
                values = [float(v) for v in self.solar_kw]
                if len(values) not in (24, QUARTERS_PER_DAY):
                    problems.append("depot: solar_kw needs 24 hourly or 96 quarter-hourly values")
                elif min(values) < 0:
                    problems.append("depot: solar_kw must not be negative")
            except (TypeError, ValueError):
                problems.append("depot: solar_kw must be a list of numbers")
        for name in ('solar_peak_kw', 'storage_kwh', 'storage_kw'):
            try:
                setattr(self, name, float(getattr(self, name)))
                if getattr(self, name) < 0:
                    problems.append(f"depot: {name} must not be negative")
            except (TypeError, ValueError):
                problems.append(f"depot: {name} is not a number")
        for name, lo_open in (('storage_efficiency', True), ('storage_soc', False),
                              ('storage_reserve', False)):
            try:
                value = float(getattr(self, name))
                setattr(self, name, value)
                if not ((0 < value) if lo_open else (0 <= value)) or value > 1:
                    problems.append(f"depot: {name} must be in {'(0' if lo_open else '[0'}, 1]")
            except (TypeError, ValueError):
                problems.append(f"depot: {name} is not a number")
        if (isinstance(self.storage_soc, float) and isinstance(self.storage_reserve, float)
                and self.storage_soc < self.storage_reserve):
            problems.append("depot: storage_soc must be at least storage_reserve")

    def __post_init__(self):
        problems = []
        self._check_site(problems)
        try:
            count = float(self.chargers)
            if count != int(count) or isinstance(self.chargers, bool):
                raise ValueError
            self.chargers = int(count)
        except (TypeError, ValueError):
            problems.append(f"depot: chargers must be a whole number, got {self.chargers!r}")
        if not problems and self.chargers < 1:
            problems.append("depot: chargers must be at least 1")
        for name in ('charger_kw', 'grid_kw'):
            try:
                value = float(getattr(self, name))
                setattr(self, name, value)
                if value <= 0:
                    problems.append(f"depot: {name} must be positive")
            except (TypeError, ValueError):
                problems.append(f"depot: {name} {getattr(self, name)!r} is not a number")
        try:
            self.charger_efficiency = float(self.charger_efficiency)
            if not 0 < self.charger_efficiency <= 1:
                problems.append("depot: charger_efficiency must be in (0, 1]")
        except (TypeError, ValueError):
            problems.append("depot: charger_efficiency is not a number")
        if problems:
            raise InputError(problems)

    @classmethod
    def from_dict(cls, data):
        return cls(**_known(cls, data, 'depot'))


# --------------------------------------------------------------------------- tariff

# Summer weekday time-of-use the portal was built against, $/kWh.
VTA_SUMMER = {'peak': 0.59002, 'partial': 0.29319, 'offpeak': 0.22161}


@dataclass
class Tariff:
    """Time-of-use energy prices for one day plus a monthly demand charge.

    `prices` is 96 quarter-hour prices in $/kWh, applied identically to every
    day of the horizon. Build it with from_dict from any of:

        hourly: [24 prices]                  one per clock hour from 00:00
        periods:                             first match wins
          - {start: "12:00", end: "18:00", price: 0.59}
        default_price: 0.22                  for quarters no period covers
    """
    prices: list
    demand_charge_per_kw: float = 0.0
    name: str = ''

    def __post_init__(self):
        problems = []
        if len(self.prices) != QUARTERS_PER_DAY:
            problems.append(f"tariff: need {QUARTERS_PER_DAY} quarter-hour prices, "
                            f"got {len(self.prices)}")
        elif any(p is None or not math.isfinite(float(p)) or float(p) < 0
                 for p in self.prices):
            problems.append("tariff: every energy price must be a non-negative number")
        try:
            self.demand_charge_per_kw = float(self.demand_charge_per_kw)
            if self.demand_charge_per_kw < 0:
                problems.append("tariff: demand_charge_per_kw must not be negative")
        except (TypeError, ValueError):
            problems.append("tariff: demand_charge_per_kw is not a number")
        if problems:
            raise InputError(problems)
        self.prices = [float(p) for p in self.prices]

    @classmethod
    def from_dict(cls, data):
        data = dict(data or {})
        problems = []
        demand = data.get('demand_charge_per_kw', 0.0)
        name = str(data.get('name', ''))
        if 'hourly' in data:
            hourly = list(data['hourly'])
            if len(hourly) != 24:
                raise InputError([f"tariff: hourly needs 24 prices, got {len(hourly)}"])
            return cls([hourly[q // 4] for q in range(QUARTERS_PER_DAY)], demand, name)
        if 'quarter_hourly' in data:
            return cls(list(data['quarter_hourly']), demand, name)
        if 'periods' not in data:
            raise InputError(["tariff: give one of 'periods', 'hourly' or 'quarter_hourly'"])

        default = data.get('default_price')
        prices = [None] * QUARTERS_PER_DAY
        for n, period in enumerate(data['periods'] or []):
            try:
                start = clock_minutes(period['start'])
                end = clock_minutes(period['end'])
                price = float(period['price'])
            except (KeyError, TypeError, ValueError) as exc:
                problems.append(f"tariff: period {n + 1} needs start, end and price ({exc})")
                continue
            for q in range(QUARTERS_PER_DAY):
                minute = q * 15
                inside = (start <= minute < end) if start < end else (
                    minute >= start or minute < end)
                if inside and prices[q] is None:
                    prices[q] = price
        if problems:
            raise InputError(problems)
        gaps = [q for q, p in enumerate(prices) if p is None]
        if gaps:
            if default is None:
                raise InputError([f"tariff: no price from {quarter_clock(gaps[0])}; "
                                  f"add a period or a default_price"])
            for q in gaps:
                prices[q] = float(default)
        return cls(prices, demand, name)

    @classmethod
    def vta_summer(cls, demand_charge_per_kw=20.0, rates=None):
        """The tariff the VTA portal plans against: summer weekday TOU."""
        rate = dict(VTA_SUMMER)
        for key, value in (rates or {}).items():
            if value is not None:
                rate[key] = float(value)
        return cls.from_dict({
            'name': 'VTA summer weekday',
            'demand_charge_per_kw': demand_charge_per_kw,
            'periods': [
                {'start': '12:00', 'end': '18:00', 'price': rate['peak']},
                {'start': '08:30', 'end': '12:00', 'price': rate['partial']},
                {'start': '18:00', 'end': '21:30', 'price': rate['partial']},
            ],
            'default_price': rate['offpeak'],
        })


# --------------------------------------------------------------------------- config

CONSUMPTION_MODES = ('fixed', 'point', 'interval')
END_SOC_MODES = ('start', 'reserve', 'fraction')


@dataclass
class Config:
    """Solver and planning settings. Every field has a working default."""
    # Energy per block. 'fixed' multiplies miles by kwh_per_mile (per bus if
    # buses.csv gives one). 'point' / 'interval' need a consumption predictor
    # (the MAPIE model) and fall back to 'fixed', saying so, without one.
    consumption_mode: str = 'fixed'
    kwh_per_mile: float = 2.5
    consumption_alpha: float = 0.1
    # Plan length, solved one operating day at a time.
    horizon_days: int = 3
    # When the operating day starts. Windows anchor here, not at midnight, so
    # a pull-out and the night that recharges for it share a window.
    day_start: str = '03:00'
    # When the plan is being built. Quarters of the first day before this are
    # treated as past: no charging is scheduled into them and blocks that
    # already pulled out are not offered. None plans each day in full.
    start_time: Optional[str] = None
    # Charge every bus must keep in reserve, as a fraction of its pack.
    reserve_fraction: float = 0.2
    # What each bus must hold at the end of the horizon (see docs).
    end_soc_mode: str = 'start'
    end_soc_fraction: float = 0.8
    charge_windows_per_day: int = 2
    # Price the demand charge while planning. Off, the plan chases cheap
    # hours and is still billed for the peak it makes.
    price_demand: bool = True
    days_per_month: int = 30
    time_limit_s: float = 300
    mip_gap: float = 0.03
    coverage_share: float = 0.45
    # After the cheapest plan is found, re-solve with its cost held fixed and
    # minimise the quarter-to-quarter change in depot draw, so the profile is
    # steady instead of jagged. Never raises the bill; gets this share of the
    # time limit, and the cost-optimal plan stands if it finds nothing better.
    smooth: bool = True
    smooth_share: float = 0.15

    def __post_init__(self):
        problems = []
        if self.consumption_mode not in CONSUMPTION_MODES:
            problems.append(f"config: consumption_mode must be one of {CONSUMPTION_MODES}")
        if self.end_soc_mode not in END_SOC_MODES:
            problems.append(f"config: end_soc_mode must be one of {END_SOC_MODES}")
        if not 0 <= float(self.reserve_fraction) < 1:
            problems.append("config: reserve_fraction must be in [0, 1)")
        if not float(self.kwh_per_mile) > 0:
            problems.append("config: kwh_per_mile must be positive")
        if int(self.horizon_days) < 1:
            problems.append("config: horizon_days must be at least 1")
        for name in ('day_start', 'start_time'):
            value = getattr(self, name)
            if value is not None:
                try:
                    clock_minutes(value)
                except ValueError as exc:
                    problems.append(f"config: {name} {exc}")
        if problems:
            raise InputError(problems)

    @classmethod
    def from_dict(cls, data):
        return cls(**_known(cls, data or {}, 'config'))


def _known(cls, data, label):
    names = {f.name for f in fields(cls)}
    unknown = sorted(set(data) - names)
    if unknown:
        raise InputError([f"{label}: unknown setting(s) {', '.join(unknown)}; "
                          f"expected some of {', '.join(sorted(names))}"])
    return dict(data)


# --------------------------------------------------------------------------- loading

@dataclass
class Case:
    fleet: pd.DataFrame
    blocks: pd.DataFrame
    depot: Depot
    tariff: Tariff
    config: Config = field(default_factory=Config)


def _yaml(path):
    with open(path) as handle:
        return yaml.safe_load(handle) or {}


def load_case(folder) -> Case:
    """Read buses.csv, blocks.csv, depot.yml, tariff.yml and config.yml (optional)."""
    def path(name):
        return os.path.join(folder, name)

    required = ['buses.csv', 'blocks.csv', 'depot.yml', 'tariff.yml']
    missing = [n for n in required if not os.path.exists(path(n))]
    if missing:
        raise InputError([f"{folder}: missing {n}" for n in missing])

    problems = []
    parts = {}
    loaders = {
        'fleet': lambda: normalize_fleet(pd.read_csv(path('buses.csv'), dtype={'bus_id': str})),
        'blocks': lambda: normalize_blocks(pd.read_csv(path('blocks.csv'),
                                                       dtype={'block_id': str})),
        'depot': lambda: Depot.from_dict(_yaml(path('depot.yml'))),
        'tariff': lambda: Tariff.from_dict(_yaml(path('tariff.yml'))),
        'config': lambda: Config.from_dict(_yaml(path('config.yml'))
                                           if os.path.exists(path('config.yml')) else {}),
    }
    for key, load in loaders.items():
        try:
            parts[key] = load()
        except InputError as exc:
            problems.extend(exc.problems)
    if problems:
        raise InputError(problems)
    return Case(**parts)
