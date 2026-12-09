"""The charge-scheduling MILP and its public entry point, solve().

Formulation and the reasons behind it are in docs/optimization.md. In short:
rolling 24-hour windows anchored to the operating day, each solved in two
passes - coverage first, then time-of-use energy plus demand charge - on
Pyomo with the in-process APPSI HiGHS backend. A charge-on-arrival
simulation on the same duties gives the baseline the saving is quoted against.

No Streamlit, no working-directory paths: everything comes in as arguments.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Optional

import pandas as pd
import pyomo.environ as pyo
from pyomo.contrib.appsi.base import TerminationCondition
from pyomo.contrib.appsi.solvers import Highs

from chargeopt.baseline import charge_on_arrival
from chargeopt.consumption import block_energy
from chargeopt.inputs import (QUARTERS_PER_DAY, Config, Depot, Tariff, clock_minutes,
                              clock_quarter, normalize_blocks, normalize_fleet,
                              quarter_clock)

WINDOW = QUARTERS_PER_DAY
DT = 0.25  # hours per quarter

# The binding difficulty here is finding any feasible schedule, not closing
# the gap, so HiGHS is pushed well past its default heuristic effort of 0.05.
HIGHS_OPTIONS = {
    'mip_heuristic_effort': 0.5,
    'mip_detect_symmetry': True,
    'presolve': 'on',
}

# Statuses that mean a schedule was produced. Test with is_solved rather than
# comparing strings, so the wording can carry caveats - a dropped block, a
# remaining gap - without a results view falling through to nothing.
SOLVED_PREFIXES = ('Optimal solution found', 'Stopped at', 'Schedule found')


def is_solved(status):
    return bool(status) and str(status).startswith(SOLVED_PREFIXES)


def is_partial(status):
    """Solved, but with something the operator needs to know about."""
    text = str(status)
    return is_solved(status) and (
        'unserved' in text
        or 'no bus available' in text
        or 'no bus for' in text
        or 'beyond range' in text
        or 'not planned' in text
        or text.startswith('Stopped')
        or text.startswith('Schedule found')
    )


@dataclass
class _Sizes:
    B: int
    cap: list           # usable pack, kWh, per bus
    floor: list         # reserve, kWh, per bus
    charger_kw: float
    grid_kw: float
    chargers: int
    eff: float
    demand_rate: float  # $/kW charged per day of plan
    dt: float = DT
    # Behind the meter. pv is kW per quarter of the clock day; storage is off
    # when st_kwh or st_kw is 0. st_eta is one-way (sqrt of round trip).
    pv: list = field(default_factory=lambda: [0.0] * WINDOW)
    st_kwh: float = 0.0
    st_kw: float = 0.0
    st_eta: float = 1.0
    st_e0: float = 0.0
    st_floor: float = 0.0


@dataclass
class Result:
    """What solve() returns.

    schedule and assignments use bus and block *indices* (row order of the
    fleet and blocks given), the shape the portal and the demo cache store.
    schedule_table() and assignment_table() give the same data by id and
    clock time, for people.
    """
    status: str
    start_quarter: int
    fleet: pd.DataFrame
    blocks: pd.DataFrame
    schedule: pd.DataFrame = field(default_factory=pd.DataFrame)
    assignments: pd.DataFrame = field(default_factory=pd.DataFrame)
    summary: Optional[dict] = None
    # Per quarter: meter draw, solar used / available, storage in, out, held.
    site: pd.DataFrame = field(default_factory=pd.DataFrame)
    objective: Optional[float] = None
    solve_seconds: float = 0.0

    @property
    def solved(self):
        return is_solved(self.status) and self.summary is not None

    @property
    def partial(self):
        return is_partial(self.status)

    def schedule_table(self):
        """One row per bus per quarter-hour: when it is plugged in and its charge."""
        if self.schedule.empty:
            return pd.DataFrame()
        df = self.schedule.copy()
        cap = self.fleet['battery_kwh'].to_numpy()
        df['bus_id'] = self.fleet['bus_id'].to_numpy()[df['bus']]
        # Calendar days, 1-based; the last operating day runs past midnight.
        df['day'] = df['time'] // WINDOW + 1
        df['clock'] = df['time'].map(quarter_clock)
        df['plugged_in'] = (df['chargerUse'] > 0.5).astype(int)
        df['grid_kw'] = df['gridPowToB'].round(3)
        df['pack_kw'] = df['powerCB'].round(3)
        df['energy_kwh'] = df['eB'].round(3)
        df['soc_pct'] = (100 * df['eB'] / cap[df['bus']]).round(2)
        return df[['bus_id', 'day', 'clock', 'plugged_in', 'grid_kw', 'pack_kw',
                   'energy_kwh', 'soc_pct']].sort_values(['bus_id', 'day', 'clock'],
                                                         kind='stable')

    def assignment_table(self):
        """Which bus runs which block on which day; unserved blocks have no bus."""
        if self.assignments.empty:
            return pd.DataFrame(columns=['day', 'block_id', 'bus_id', 'start', 'end'])
        df = self.assignments
        rows = []
        for (day, route), group in df.groupby(['day', 'route'], sort=True):
            buses = group.loc[group['assignment'] == 1, 'bus'].tolist()
            block = self.blocks.iloc[int(route)]
            rows.append({
                'day': int(day) + 1, 'block_id': block['block_id'],
                'bus_id': self.fleet['bus_id'].iloc[buses[0]] if buses else None,
                'start': block['start'], 'end': block['end'],
            })
        return pd.DataFrame(rows)


# --------------------------------------------------------------------------- model

def _end_target(soc, cap, floor, config):
    if config.end_soc_mode == 'reserve':
        return floor
    if config.end_soc_mode == 'fraction':
        return cap * config.end_soc_fraction
    return cap * soc


def _window_blocks(w0, departure, arrival, frozen):
    """Where each block falls inside the operating day starting at quarter w0.

    Blocks recur daily, so every window holds one occurrence of each. A block
    already under way when the plan is built cannot be crewed now, and one
    whose return lands past the window's end would never have its energy
    deducted; neither is offered.
    """
    placed = {}
    for r in range(len(departure)):
        start = int((departure[r] - 1 - w0) % WINDOW)
        length = int((arrival[r] - departure[r]) % WINDOW)
        if start >= frozen and start + length < WINDOW:
            placed[r] = (start, start + length)
    return placed


def _smooth(m, cost_expr, B, run, budget):
    """Third pass: hold the found cost, minimise total variation of the meter.

    Lexicographic - the cost is capped at what the cost pass reached, so this
    only chooses among equally cheap plans (min sum |G_i - G_(i-1)|, linearised
    with one slack per step). Every binary - who is plugged in when, who runs
    which block - is held at the cost pass's choice, so only charging power is
    reshaped and the pass is a pure LP: solved to optimality in well under a
    second rather than spending the window's leftover time on a bound that
    never closes. If it finds nothing, the cost-pass solution is put back.
    """
    found = pyo.value(cost_expr)
    later = pyo.RangeSet(1, WINDOW - 1)

    def draw(i):
        return m.grid[i]

    kept = [(v, v.value) for v in m.component_data_objects(pyo.Var)]
    fixed = [v for v in m.component_data_objects(pyo.Var) if v.is_binary() and not v.fixed]
    for v in fixed:
        v.fix(round(v.value or 0))
    m.cost_cap = pyo.Constraint(expr=cost_expr <= found + 1e-5 * abs(found) + 1e-6)
    m.ramp = pyo.Var(later, bounds=(0, None))
    m.ramp_up = pyo.Constraint(later, rule=lambda m, i: m.ramp[i] >= draw(i) - draw(i - 1))
    m.ramp_down = pyo.Constraint(later, rule=lambda m, i: m.ramp[i] >= draw(i - 1) - draw(i))
    for i in later:
        m.ramp[i].set_value(abs(pyo.value(draw(i)) - pyo.value(draw(i - 1))))
    m.cost_obj.deactivate()
    m.smooth_obj = pyo.Objective(expr=sum(m.ramp[i] for i in later), sense=pyo.minimize)

    result = run(budget, floor=1)
    if result.best_feasible_objective is not None:
        result.solution_loader.load_vars()
    else:
        for v, value in kept:
            v.set_value(value, skip_validation=True)
    for v in fixed:
        v.unfix()


def _solve_window(w0, soc_at_start, placed, energy, prices, budget, s: _Sizes,
                  config: Config, frozen=0, pv=None):
    """One rolling day. Returns the schedule, or None if nothing was found."""
    B, cap, floor = s.B, s.cap, s.floor
    pCB_ub, dt, eff = s.charger_kw, s.dt, s.eff
    runnable = sorted(placed)
    parked_seed_ok = config.end_soc_mode in ('start', 'reserve')

    m = pyo.ConcreteModel()
    m.B = pyo.RangeSet(0, B - 1)
    m.I = pyo.RangeSet(0, WINDOW - 1)
    m.R = pyo.Set(initialize=runnable, ordered=True)

    # powerCB is what reaches the pack; gridPowToB is what the meter sees.
    m.powerCB = pyo.Var(m.B, m.I, bounds=(0, pCB_ub))
    m.gridPowToB = pyo.Var(m.B, m.I, bounds=(0, pCB_ub / eff))
    m.eB = pyo.Var(m.B, m.I, bounds=lambda m, b, i: (floor[b], cap[b]))
    m.chargerUse = pyo.Var(m.B, m.I, domain=pyo.Binary)
    m.T1 = pyo.Var(m.B, m.I, domain=pyo.Binary)
    m.T2 = pyo.Var(m.B, m.I, domain=pyo.Binary)
    m.change = pyo.Var(m.B, m.I, domain=pyo.Binary)
    m.charging = pyo.Var(m.B, domain=pyo.Binary)
    m.assignment = pyo.Var(m.B, m.R, domain=pyo.Binary)
    m.unserved = pyo.Var(m.R, domain=pyo.Binary)
    # Highest depot draw over the window, priced in the cost pass so the plan
    # flattens its own peak rather than only chasing cheap quarters.
    m.peak = pyo.Var(bounds=(0, s.grid_kw))

    # The site behind the meter. What the meter sees (grid) is bus charging
    # plus storage charging, less the solar used and the storage discharged.
    # It cannot run backwards: solar the site cannot use is curtailed.
    pv = list(pv) if pv is not None else [0.0] * WINDOW
    st_kw = s.st_kw if s.st_kwh > 0 else 0.0
    m.grid = pyo.Var(m.I, bounds=(0, s.grid_kw))
    m.solar = pyo.Var(m.I, bounds=lambda m, i: (0, pv[i]))
    m.st_in = pyo.Var(m.I, bounds=(0, st_kw))
    m.st_out = pyo.Var(m.I, bounds=(0, st_kw))
    m.st_e = pyo.Var(m.I, bounds=(s.st_floor, max(s.st_kwh, s.st_floor)))

    later = pyo.RangeSet(1, WINDOW - 1)

    m.change_link = pyo.Constraint(m.B, m.I, rule=lambda m, b, i:
                                   m.change[b, i] == m.T1[b, i] + m.T2[b, i])
    m.use_link_1 = pyo.Constraint(m.B, later, rule=lambda m, b, i:
                                  m.T1[b, i] - m.T2[b, i]
                                  == m.chargerUse[b, i] - m.chargerUse[b, i - 1])
    m.use_link_2 = pyo.Constraint(m.B, later, rule=lambda m, b, i:
                                  m.change[b, i] <= m.chargerUse[b, i - 1] + m.chargerUse[b, i])
    m.use_link_3 = pyo.Constraint(m.B, later, rule=lambda m, b, i:
                                  m.change[b, i] <= 2 - m.chargerUse[b, i - 1] - m.chargerUse[b, i])
    m.first_change = pyo.Constraint(m.B, rule=lambda m, b:
                                    m.change[b, 0] == m.chargerUse[b, 0])
    m.change_cap = pyo.Constraint(m.B, rule=lambda m, b:
                                  sum(m.change[b, i] for i in m.I)
                                  <= 2 * config.charge_windows_per_day)
    m.daily_min = pyo.Constraint(m.B, rule=lambda m, b:
                                 sum(m.chargerUse[b, i] for i in m.I) >= 4 * m.charging[b])
    m.daily_max = pyo.Constraint(m.B, rule=lambda m, b:
                                 sum(m.chargerUse[b, i] for i in m.I) <= WINDOW * m.charging[b])
    # Power is free between zero and rated whenever the bus is plugged in -
    # the lever that actually shaves a peak.
    m.power_gate = pyo.Constraint(m.B, m.I, rule=lambda m, b, i:
                                  m.powerCB[b, i] <= pCB_ub * m.chargerUse[b, i])
    m.charger_count = pyo.Constraint(m.I, rule=lambda m, i:
                                     sum(m.chargerUse[b, i] for b in m.B) <= s.chargers)
    m.meter = pyo.Constraint(m.I, rule=lambda m, i:
                             m.grid[i] + m.solar[i] + m.st_out[i]
                             == sum(m.gridPowToB[b, i] for b in m.B) + m.st_in[i])
    # Stationary battery: same bookkeeping as a bus pack, and it must end the
    # day holding what it started with, or the plan would drain it for free.
    st_eta = s.st_eta
    m.st_open = pyo.Constraint(expr=m.st_e[0] == s.st_e0)
    m.st_balance = pyo.Constraint(later, rule=lambda m, i:
                                  m.st_e[i] == m.st_e[i - 1]
                                  + dt * (st_eta * m.st_in[i - 1] - m.st_out[i - 1] / st_eta))
    m.st_close = pyo.Constraint(expr=m.st_e[WINDOW - 1]
                                + dt * (st_eta * m.st_in[WINDOW - 1]
                                        - m.st_out[WINDOW - 1] / st_eta) >= s.st_e0)
    # The depot is billed for what it draws; the pack receives eff of it.
    m.charger_supply = pyo.Constraint(m.B, m.I, rule=lambda m, b, i:
                                      m.powerCB[b, i] == eff * m.gridPowToB[b, i])
    m.peak_def = pyo.Constraint(m.I, rule=lambda m, i: m.grid[i] <= m.peak)

    returns_at = {}
    departs_at = {}
    for r, (start, end) in placed.items():
        returns_at.setdefault(end, []).append(r)
        departs_at.setdefault(start, []).append(r)

    m.battery = pyo.ConstraintList()
    m.route_requirement = pyo.ConstraintList()
    m.opening = pyo.ConstraintList()
    for b in range(B):
        held = cap[b] * soc_at_start[b]
        m.opening.add(m.eB[b, 0] == held)
        # The stretch of this window already in the past when the plan is
        # built: nothing can be scheduled into it.
        for i in range(frozen):
            m.opening.add(m.eB[b, i] == held)
            m.opening.add(m.powerCB[b, i] == 0)
            m.opening.add(m.gridPowToB[b, i] == 0)
            m.opening.add(m.chargerUse[b, i] == 0)
        m.opening.add(m.eB[b, WINDOW - 1]
                      >= _end_target(soc_at_start[b], cap[b], floor[b], config))
        for i in range(WINDOW):
            if i > 0:
                drop = sum(energy[(b, r)] * m.assignment[b, r]
                           for r in returns_at.get(i, []))
                m.battery.add(m.eB[b, i] == m.eB[b, i - 1] + dt * m.powerCB[b, i - 1] - drop)
            need = sum(energy[(b, r)] * m.assignment[b, r]
                       for r in departs_at.get(i, []))
            m.route_requirement.add(m.eB[b, i] >= floor[b] + need)
    for i in range(frozen):
        m.opening.add(m.st_in[i] == 0)
        m.opening.add(m.st_out[i] == 0)

    m.coverage = pyo.ConstraintList()
    for b in range(B):
        for r, (start, end) in placed.items():
            for i in range(start, min(end + 1, WINDOW)):
                m.coverage.add(m.chargerUse[b, i] + m.assignment[b, r] <= 1)

    # A window whose blocks have all departed still has to be solved - the
    # fleet charges through it - but its coverage rows would reduce to
    # trivial truths, which Pyomo rejects.
    if runnable:
        m.route_covered = pyo.Constraint(m.R, rule=lambda m, r:
                                         sum(m.assignment[b, r] for b in m.B)
                                         + m.unserved[r] == 1)
        m.one_route_each = pyo.Constraint(m.B, rule=lambda m, b:
                                          sum(m.assignment[b, r] for r in m.R) <= 1)
        m.full_coverage = pyo.Constraint(expr=sum(m.unserved[r] for r in runnable) == 0)

    energy_cost = dt * sum(prices[i] * m.grid[i] for i in range(WINDOW))
    m.coverage_obj = pyo.Objective(
        expr=sum(m.unserved[r] for r in runnable) if runnable else 0,
        sense=pyo.minimize)
    m.cost_obj = pyo.Objective(expr=energy_cost + s.demand_rate * m.peak,
                               sense=pyo.minimize)
    m.cost_obj.deactivate()

    def run(limit, warmstart=False, floor=5):
        solver = Highs()
        solver.config.warmstart = warmstart
        solver.config.time_limit = max(limit, floor)
        solver.config.mip_gap = config.mip_gap
        solver.config.load_solution = False
        solver.config.stream_solver = False
        for option, value in HIGHS_OPTIONS.items():
            solver.highs_options[option] = value
        return solver.solve(m)

    def seed_parked():
        m.peak.set_value(0)
        for b in range(B):
            held = cap[b] * soc_at_start[b]
            for i in range(WINDOW):
                m.eB[b, i].set_value(held)
                m.powerCB[b, i].set_value(0)
                m.gridPowToB[b, i].set_value(0)
                for var in (m.chargerUse, m.T1, m.T2, m.change):
                    var[b, i].set_value(0)
            m.charging[b].set_value(0)
            for r in runnable:
                m.assignment[b, r].set_value(0)
        for i in range(WINDOW):
            m.grid[i].set_value(0)
            m.solar[i].set_value(0)
            m.st_in[i].set_value(0)
            m.st_out[i].set_value(0)
            m.st_e[i].set_value(s.st_e0)
        for r in runnable:
            m.unserved[r].set_value(1)

    share = config.coverage_share
    began = time.time()
    result = run(budget * share)
    if result.best_feasible_objective is None:
        if runnable:
            m.full_coverage.deactivate()
        if parked_seed_ok:
            seed_parked()
        spent = time.time() - began
        result = run(budget * share - spent + budget * 0.1, warmstart=parked_seed_ok)
        if result.best_feasible_objective is None:
            return None
    result.solution_loader.load_vars()

    if runnable:
        m.coverage_level = pyo.Constraint(
            expr=sum(m.unserved[r] for r in runnable)
            <= sum(round(pyo.value(m.unserved[r])) for r in runnable))
    m.coverage_obj.deactivate()
    m.cost_obj.activate()

    reserve = budget * config.smooth_share if config.smooth else 0.0
    cost_result = run(budget - reserve - (time.time() - began), warmstart=True)
    optimal = cost_result.termination_condition == TerminationCondition.optimal
    if cost_result.best_feasible_objective is not None:
        cost_result.solution_loader.load_vars()
    else:
        optimal = False

    if config.smooth and cost_result.best_feasible_objective is not None:
        _smooth(m, energy_cost + s.demand_rate * m.peak, B, run,
                min(reserve, budget - (time.time() - began)))

    rows = []
    for i in range(WINDOW):
        for b in range(B):
            rows.append({'time': w0 + i, 'bus': b,
                         'powerCB': pyo.value(m.powerCB[b, i]),
                         'gridPowToB': pyo.value(m.gridPowToB[b, i]),
                         'eB': pyo.value(m.eB[b, i]),
                         'chargerUse': pyo.value(m.chargerUse[b, i])})

    meter = [max(0.0, pyo.value(m.grid[i])) for i in range(WINDOW)]
    energy_spend = dt * sum(prices[i] * meter[i] for i in range(WINDOW))
    # The meter's peak, from the draw itself. m.peak is only an upper bound on
    # it: when the demand charge is not priced nothing pulls it down, and it
    # was reported as the grid limit.
    peak_kw = max(meter)
    site = [{'time': w0 + i, 'grid_kw': meter[i],
             'solar_kw': pyo.value(m.solar[i]), 'solar_available_kw': pv[i],
             'storage_in_kw': pyo.value(m.st_in[i]), 'storage_out_kw': pyo.value(m.st_out[i]),
             'storage_kwh': pyo.value(m.st_e[i])} for i in range(WINDOW)]

    return {
        'rows': rows,
        'site': site,
        'end_soc': {b: pyo.value(m.eB[b, WINDOW - 1]) / cap[b] for b in range(B)},
        'served': {r: [b for b in range(B) if pyo.value(m.assignment[b, r]) > 0.5]
                   for r in runnable},
        'unserved': [r for r in runnable if pyo.value(m.unserved[r]) > 0.5],
        'energy_cost': energy_spend,
        'peak_kw': peak_kw,
        # Energy bought from the grid; solar used is reported beside it.
        'energy_kwh': dt * sum(meter),
        'solar_kwh': dt * sum(row['solar_kw'] for row in site),
        'solar_available_kwh': dt * sum(pv),
        'cost': energy_spend + s.demand_rate * peak_kw,
        'optimal': optimal,
    }


def _service_days(window_stats):
    """Indices of the operating days that offered the full block set.

    Falls back to every day when none offered anything, so a plan with no
    service still reports its (charging-only) cost.
    """
    full = max((w['offered'] for w in window_stats), default=0)
    if full == 0:
        return list(range(len(window_stats)))
    return [k for k, w in enumerate(window_stats) if w['offered'] == full]


def _steady(window_stats, service):
    """Energy cost per day, kWh and peak over the chosen days."""
    days = [window_stats[k] for k in service]
    energy_cost = sum(d['energy_cost'] for d in days)
    return {
        'energy_cost': energy_cost,
        'energy_cost_day': energy_cost / len(days) if days else 0.0,
        'energy_kwh': sum(d['energy_kwh'] for d in days),
        'peak_kw': max((d['peak_kw'] for d in days), default=0.0),
        'solar_kwh': sum(d.get('solar_kwh', 0.0) for d in days),
        'solar_available_kwh': sum(d.get('solar_available_kwh', 0.0) for d in days),
    }


# --------------------------------------------------------------------------- entry point

def solve(fleet: pd.DataFrame, blocks: pd.DataFrame, depot: Depot, tariff: Tariff,
          config: Optional[Config] = None,
          predictor: Optional[Callable] = None) -> Result:
    """Schedule charging and block assignments for a depot.

    fleet   buses: bus_id, battery_kwh, soc_pct[, kwh_per_mile]
    blocks  block_id, start, end, miles (clock times; blocks repeat daily)
    depot   charger count, charger kW, grid cap
    tariff  quarter-hour energy prices and the monthly demand charge
    config  planning and solver settings (Config() if omitted)
    predictor  optional consumption model for consumption_mode point/interval

    Bad inputs raise chargeopt.InputError listing every problem. A model with
    no schedule returns a Result whose status says why and whose summary is
    None, so a caller can show the reason rather than catch an exception.
    """
    config = config or Config()
    fleet = normalize_fleet(fleet)
    blocks = normalize_blocks(blocks)

    start_quarter = 0 if config.start_time is None else clock_quarter(config.start_time)
    day_start = clock_minutes(config.day_start) // 15

    def failed(status):
        return Result(status, start_quarter, fleet, blocks)

    B = len(fleet)
    R = len(blocks)
    cap = fleet['battery_kwh'].tolist()
    floor = [c * config.reserve_fraction for c in cap]
    demand_rate = (tariff.demand_charge_per_kw / config.days_per_month
                   if config.price_demand else 0.0)
    sizes = _Sizes(B=B, cap=cap, floor=floor, charger_kw=depot.charger_kw,
                   grid_kw=depot.grid_kw, chargers=depot.chargers,
                   eff=depot.charger_efficiency, demand_rate=demand_rate)
    if depot.has_storage:
        sizes.st_kwh, sizes.st_kw = depot.storage_kwh, depot.storage_kw
        sizes.st_eta = depot.storage_efficiency ** 0.5
        sizes.st_e0 = depot.storage_kwh * depot.storage_soc
        sizes.st_floor = depot.storage_kwh * depot.storage_reserve

    block_labels = blocks['block_id'].tolist()
    departure = blocks['start_q'].to_numpy()
    arrival = blocks['end_q'].to_numpy()
    energy, consumption_note = block_energy(
        fleet, blocks, config.consumption_mode, config.consumption_alpha,
        config.kwh_per_mile, predictor)

    # A block no bus can run on one charge is impossible for the fleet, not
    # merely awkward. Screened per bus, since packs and consumption differ.
    too_long = [r for r in range(R)
                if all(energy[(b, r)] >= cap[b] - floor[b] for b in range(B))]
    excluded_note = ''
    # Route indices are reported against the block list the caller handed in.
    original_index = list(range(R))
    if too_long:
        names = ', '.join(block_labels[r] for r in too_long)
        keep = [r for r in range(R) if r not in too_long]
        if not keep:
            usable = max(c - f for c, f in zip(cap, floor))
            return failed(f"Every block needs more than the {usable:.0f} kWh a "
                          f"pack can give: {names}")
        departure = departure[keep]
        arrival = arrival[keep]
        energy = {(b, new_r): energy[(b, old_r)]
                  for b in range(B) for new_r, old_r in enumerate(keep)}
        block_labels = [block_labels[r] for r in keep]
        original_index = keep
        excluded_note = f" - beyond range on one charge: {names}"

    soc = {b: float(fleet['soc_pct'].iloc[b]) / 100 for b in range(B)}
    too_low = [fleet['bus_id'].iloc[b] for b in range(B) if cap[b] * soc[b] < floor[b]]
    if too_low:
        return failed(f"Below the {config.reserve_fraction:.0%} reserve at start: "
                      f"{', '.join(too_low)}")

    # A block still out when the operating day turns over fits no window, so
    # it is never offered. Say so: otherwise the status would read "all
    # covered" for an agency whose owl service was never planned.
    fits = _window_blocks(day_start, departure, arrival, 0)
    crossing = [block_labels[r] for r in range(len(departure)) if r not in fits]
    if crossing:
        excluded_note += (f" - not planned, out across the {quarter_clock(day_start)} "
                          f"start of the operating day (move day_start): "
                          f"{', '.join(crossing)}")

    days = int(config.horizon_days)
    prices = list(tariff.prices) * (days + 2)
    solar = depot.solar_profile * (days + 2)
    sizes.pv = depot.solar_profile

    schedule, assignments, site = [], [], []
    missed = {}
    asked = 0
    cost = 0.0
    window_stats = []
    all_optimal = True
    # The baseline runs from the same opening charge and the same duties.
    soc_at_start = dict(soc)
    windows = []
    began = time.time()
    limit = float(config.time_limit_s)

    for day in range(days):
        w0 = day_start + day * WINDOW
        frozen = max(0, min(start_quarter - w0, WINDOW))
        placed = _window_blocks(w0, departure, arrival, frozen)
        asked += len(placed)

        left = limit - (time.time() - began)
        budget = max(left / (days - day), 10)
        out = _solve_window(w0, soc, placed, energy, prices[w0:w0 + WINDOW], budget,
                            sizes, config, frozen, pv=solar[w0:w0 + WINDOW])
        if out is None:
            return failed(f"No schedule found for day {day + 1} within {limit:g}s")

        schedule.extend(out['rows'])
        cost += out['cost']
        window_stats.append({'offered': len(placed), 'energy_cost': out['energy_cost'],
                             'energy_kwh': out['energy_kwh'], 'peak_kw': out['peak_kw'],
                             'solar_kwh': out['solar_kwh'],
                             'solar_available_kwh': out['solar_available_kwh']})
        site.extend(out['site'])
        all_optimal = all_optimal and out['optimal']
        windows.append((w0, frozen, placed, out['served']))
        soc = out['end_soc']

        # A block is filed under the calendar day it departs in.
        for r, (start, _) in placed.items():
            calendar_day = (w0 + start) // WINDOW
            for b in range(B):
                assignments.append({
                    'day': calendar_day, 'bus': b, 'route': original_index[r],
                    'assignment': 1 if b in out['served'][r] else 0})
        for r in out['unserved']:
            calendar_day = (w0 + placed[r][0]) // WINDOW
            missed.setdefault(calendar_day, []).append(block_labels[r])

    solve_seconds = time.time() - began
    unfilled = sum(len(v) for v in missed.values())

    base = charge_on_arrival(soc_at_start, windows, energy, prices, sizes, WINDOW)
    demand_month = tariff.demand_charge_per_kw
    per_month = config.days_per_month

    # The monthly bill is priced on steady-state service days only: the
    # operating days that offered the full block set. Each one ends with every
    # bus at least as charged as it started, so it is a closed cycle that can
    # repeat. A first day that is mostly in the past when the plan is built
    # runs little or no service; averaging it in diluted the daily cost by a
    # third in the demo, and its charge-on-arrival top-up from the opening
    # state of charge is a one-off, not a daily cost. See docs/optimization.md.
    service = _service_days(window_stats)
    opt = _steady(window_stats, service)
    # Charge-on-arrival's first simulated day also refills every pack from the
    # opening state of charge - a one-off catch-up. From the next day it starts
    # full, having charged overnight, which is its steady state. Counting that
    # catch-up would flatter the saving, so it is left out when another
    # service day exists.
    bas = _steady(base['windows'], [k for k in service if k > 0] or service)

    # Energy scales with the days; the demand charge is levied once on the
    # highest peak of a service day.
    def monthly(steady):
        return steady['energy_cost_day'] * per_month + demand_month * steady['peak_kw']

    # Charge-on-arrival fills every pack while the plan charges only to its
    # end target, so the rate paid per kWh is the like-for-like number.
    def rate(total, kwh):
        return total / kwh if kwh > 0 else 0.0
    summary = {
        'demand_charge_per_kw': demand_month,
        'consumption': consumption_note,
        # False means a window ran out of time and returned its best find.
        'proved': all_optimal,
        'gap': config.mip_gap,
        'scenario': {
            'peak_priced': bool(config.price_demand),
            'chargers': depot.chargers,
            'charger_kw': depot.charger_kw,
            'grid_kw': depot.grid_kw,
            'demand_per_kw': demand_month,
            'basis': config.consumption_mode,
            'tariff': {'name': tariff.name},
            'solar_kwh_day': DT * sum(depot.solar_profile),
            'storage_kwh': depot.storage_kwh if depot.has_storage else 0.0,
            'storage_kw': depot.storage_kw if depot.has_storage else 0.0,
        },
        'covered': asked - unfilled,
        'asked': asked,
        # How many operating days the money figures are averaged over, and
        # the energy figures summed over.
        'service_days': len(service),
        'optimized': {
            'energy_cost_day': opt['energy_cost_day'],
            'peak_kw': opt['peak_kw'],
            'energy_kwh': opt['energy_kwh'],
            'cost_per_kwh': rate(opt['energy_cost'], opt['energy_kwh']),
            'monthly': monthly(opt),
            'solar_kwh': opt['solar_kwh'],
            'solar_used_pct': (100 * opt['solar_kwh'] / opt['solar_available_kwh']
                               if opt['solar_available_kwh'] > 0 else None),
        },
        'baseline': {
            'energy_cost_day': bas['energy_cost_day'],
            'peak_kw': bas['peak_kw'],
            'energy_kwh': bas['energy_kwh'],
            'cost_per_kwh': rate(bas['energy_cost'], bas['energy_kwh']),
            'monthly': monthly(bas),
            'solar_kwh': bas['solar_kwh'],
        },
    }
    saved = summary['baseline']['monthly'] - summary['optimized']['monthly']
    summary['monthly_saving'] = saved
    summary['monthly_saving_pct'] = (100 * saved / summary['baseline']['monthly']
                                     if summary['baseline']['monthly'] > 0 else 0.0)

    if unfilled:
        # Calendar days are 0-based internally; reported 1-based, as in
        # assignment_table().
        per_day = '; '.join(f"day {d + 1}: {', '.join(missed[d])}"
                            for d in sorted(missed))
        covered = (f" - covered {asked - unfilled} of {asked} block-days, "
                   f"no bus for {per_day}")
    else:
        covered = f" - all {asked} block-days covered"
    status = ("Optimal solution found" if all_optimal
              else f"Stopped at {limit:g}s with a feasible solution")

    return Result(
        status=status + covered + excluded_note,
        start_quarter=start_quarter,
        fleet=fleet,
        blocks=blocks,
        schedule=pd.DataFrame(schedule, columns=['time', 'bus', 'powerCB', 'gridPowToB',
                                                 'eB', 'chargerUse']),
        assignments=pd.DataFrame(assignments, columns=['day', 'bus', 'route', 'assignment']),
        summary=summary,
        site=pd.DataFrame(site),
        objective=cost,
        solve_seconds=solve_seconds,
    )
