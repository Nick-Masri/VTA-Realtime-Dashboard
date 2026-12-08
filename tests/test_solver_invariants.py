"""The schedule obeys the model's physics, and every dollar re-derives from it.

One small case (tests.conftest.make_small_case: 3 buses, 2 blocks, 1 day) is
solved once for the module. Everything below reads only Result.schedule,
Result.assignments, the inputs and the tariff, and recomputes with its own
arithmetic: nothing is taken from the solver's internals except the quarter
conventions written out in docs/optimization.md.

Quarter conventions (docs/optimization.md, "Battery dynamics"; solver._window_blocks):
- schedule['time'] is an absolute quarter: w0 + i, with w0 = day_start (03:00 = 12).
- A block with clock quarters (start_q, end_q) occupies its bus from quarter
  start_q - 1 through end_q - 1 inclusive (_window_blocks places it at
  departure - 1 and keeps its length). Readiness is checked at start_q - 1
  and the block's energy leaves the pack at end_q - 1.
- eB[t] = eB[t-1] + dt * powerCB[t-1] - (energy of a block returning at t).
"""

import pytest

from chargeopt import solve
from tests.conftest import make_small_case

DT = 0.25
TOL = 1e-6


@pytest.fixture(scope='module')
def case():
    fleet, blocks, depot, tariff, config = make_small_case()
    result = solve(fleet, blocks, depot, tariff, config)
    assert result.solved, result.status
    return result, depot, tariff, config


def _busy(result):
    """{bus: [(depart_quarter, return_quarter, kWh)]} from the assignments."""
    blocks = result.blocks
    fleet = result.fleet
    out = {}
    for _, row in result.assignments[result.assignments['assignment'] == 1].iterrows():
        block = blocks.iloc[int(row['route'])]
        bus = int(row['bus'])
        kwh = float(block['miles']) * 2.5  # Config default kwh_per_mile, fixed mode
        rate = fleet['kwh_per_mile'].iloc[bus]
        if rate == rate:  # per-bus override, not NaN
            kwh = float(block['miles']) * float(rate)
        out.setdefault(bus, []).append((int(block['start_q']) - 1, int(block['end_q']) - 1,
                                         kwh))
    return out


def _series(result, bus, column):
    s = result.schedule
    return s[s['bus'] == bus].set_index('time')[column].sort_index()


# --------------------------------------------------------------------------- physics

def test_energy_balance_every_quarter(case):
    result = case[0]
    busy = _busy(result)
    cap = result.fleet['battery_kwh'].to_numpy(dtype=float)
    soc = result.fleet['soc_pct'].to_numpy(dtype=float) / 100
    for b in range(len(cap)):
        eB = _series(result, b, 'eB')
        p = _series(result, b, 'powerCB')
        times = list(eB.index)
        assert eB.iloc[0] == pytest.approx(cap[b] * soc[b], abs=TOL)
        drops = {end: kwh for _, end, kwh in busy.get(b, [])}
        for prev, t in zip(times, times[1:]):
            expected = eB[prev] + DT * p[prev] - drops.get(t, 0.0)
            assert eB[t] == pytest.approx(expected, abs=TOL), (b, t)


def test_pack_receives_eff_of_what_the_meter_sees(case):
    result, depot = case[0], case[1]
    s = result.schedule
    assert (s['powerCB'] - depot.charger_efficiency * s['gridPowToB']).abs().max() < TOL


def test_power_only_while_plugged_in_and_never_above_rated(case):
    result, depot = case[0], case[1]
    s = result.schedule
    use = s['chargerUse'].round()
    assert ((use - s['chargerUse']).abs() < TOL).all(), 'chargerUse is not integral'
    assert (s['powerCB'] <= depot.charger_kw * use + TOL).all()
    assert (s['powerCB'] >= -TOL).all() and (s['gridPowToB'] >= -TOL).all()


def test_no_charging_while_out_on_a_block(case):
    result = case[0]
    for b, trips in _busy(result).items():
        use = _series(result, b, 'chargerUse')
        for depart, back, _ in trips:
            assert use.loc[depart:back].max() < 0.5, (b, depart, back)


def test_bus_holds_reserve_plus_block_at_departure(case):
    result = case[0]
    cap = result.fleet['battery_kwh'].to_numpy(dtype=float)
    for b, trips in _busy(result).items():
        eB = _series(result, b, 'eB')
        for depart, _, kwh in trips:
            assert eB[depart] >= 0.2 * cap[b] + kwh - TOL


def test_each_bus_ends_at_least_where_it_started(case):
    # end_soc_mode 'start' (the default).
    result = case[0]
    cap = result.fleet['battery_kwh'].to_numpy(dtype=float)
    soc = result.fleet['soc_pct'].to_numpy(dtype=float) / 100
    for b in range(len(cap)):
        assert _series(result, b, 'eB').iloc[-1] >= cap[b] * soc[b] - TOL


def test_charging_sessions_are_capped_and_at_least_an_hour(case):
    result, _, _, config = case
    for b in range(len(result.fleet)):
        use = _series(result, b, 'chargerUse').round().astype(int).tolist()
        # A plug-in at quarter 0 counts as a transition (first_change row).
        transitions = use[0] + sum(abs(x - y) for x, y in zip(use, use[1:]))
        assert transitions <= 2 * config.charge_windows_per_day, b
        assert sum(use) == 0 or sum(use) >= 4, b


def test_peak_covers_every_quarter(case):
    result = case[0]
    per_q = result.schedule.groupby('time')['gridPowToB'].sum()
    assert result.summary['optimized']['peak_kw'] >= per_q.max() - TOL


# --------------------------------------------------------------------------- money

def _repriced(result, tariff):
    per_q = result.schedule.groupby('time')['gridPowToB'].sum()
    cost = sum(DT * tariff.prices[int(t) % 96] * kw for t, kw in per_q.items())
    return cost, DT * per_q.sum(), per_q.max()


def test_reported_optimized_figures_reprice_from_the_schedule(case):
    result, _, tariff, config = case
    s = result.summary
    o = s['optimized']
    cost, kwh, peak = _repriced(result, tariff)
    days = config.horizon_days
    assert o['energy_cost_day'] == pytest.approx(cost / days, abs=TOL)
    assert o['energy_kwh'] == pytest.approx(kwh, abs=TOL)
    # The demand charge must be billed on what the meter saw.
    assert o['peak_kw'] == pytest.approx(peak, abs=TOL)
    assert o['cost_per_kwh'] == pytest.approx(cost / kwh, abs=TOL)


def test_monthly_saving_and_rates_are_consistent(case):
    result, _, tariff, config = case
    s = result.summary
    demand = tariff.demand_charge_per_kw
    assert s['demand_charge_per_kw'] == demand
    for side in ('optimized', 'baseline'):
        f = s[side]
        assert f['monthly'] == pytest.approx(
            f['energy_cost_day'] * config.days_per_month + demand * f['peak_kw'], abs=TOL)
        assert f['cost_per_kwh'] == pytest.approx(
            f['energy_cost_day'] * config.horizon_days / f['energy_kwh'], abs=TOL)
    saving = s['baseline']['monthly'] - s['optimized']['monthly']
    assert s['monthly_saving'] == pytest.approx(saving, abs=TOL)
    assert s['monthly_saving_pct'] == pytest.approx(100 * saving / s['baseline']['monthly'],
                                                    abs=TOL)


def test_objective_is_the_daily_bill(case):
    # The cost pass minimises energy + (demand / days_per_month) * peak.
    result, _, tariff, config = case
    o = result.summary['optimized']
    daily_demand = tariff.demand_charge_per_kw / config.days_per_month
    assert result.objective == pytest.approx(
        o['energy_cost_day'] * config.horizon_days + daily_demand * o['peak_kw'], abs=TOL)
