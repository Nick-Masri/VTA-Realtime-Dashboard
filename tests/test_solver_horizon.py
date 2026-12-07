"""Planning-horizon behaviour: carry-over, start_time, windows, end SOC,
demand pricing, partial coverage.

The solves are tiny (two buses, one block) and all run once, in one
module-scoped fixture, at about 10 s in total locally. Where two runs are
compared, the bound is derived from the MIP gap, not guessed:

HiGHS stops when (incumbent - bound) / incumbent <= mip_gap = g, so a
reported objective z satisfies OPT <= z <= OPT / (1 - g). If run A's feasible
set contains run B's (A is a relaxation of B), OPT_A <= OPT_B <= z_B, hence
    z_A <= z_B / (1 - g).
That is the only ordering the solver guarantees; anything tighter is luck.
"""

import pandas as pd
import pytest

from chargeopt import Config, Depot, Tariff, is_partial, is_solved, solve
from chargeopt.cli import main as cli_main
from chargeopt.solver import _window_blocks

TOL = 1e-6
DT = 0.25
DAY_START = 12  # 03:00, Config default

TARIFF = Tariff.from_dict({
    'demand_charge_per_kw': 15,
    'periods': [{'start': '16:00', 'end': '21:00', 'price': 0.45}],
    'default_price': 0.15,
})
DEPOT = Depot(chargers=2, charger_kw=60, grid_kw=200)
FLEET = pd.DataFrame({'bus_id': ['A', 'B'], 'battery_kwh': [400, 400],
                      'soc_pct': [70, 50]})
ONE_BLOCK = pd.DataFrame({'block_id': ['b1'], 'start': ['06:00'], 'end': ['14:00'],
                          'miles': [80]})


def _config(**kw):
    return Config(**{'horizon_days': 1, 'time_limit_s': 30, **kw})


@pytest.fixture(scope='module')
def runs():
    one_bus = FLEET.iloc[:1]
    overlapping = pd.DataFrame({'block_id': ['b1', 'b2'], 'start': ['06:00', '07:00'],
                                'end': ['14:00', '15:00'], 'miles': [60, 60]})
    owl = pd.DataFrame({'block_id': ['day', 'owl'], 'start': ['06:00', '01:00'],
                        'end': ['14:00', '05:00'], 'miles': [40, 30]})
    cases = {
        # P1-1 + P1-2 in one solve: day 1 frozen until 10:00, so its 06:00
        # block is not offered; day 2 runs in full.
        'carry': (FLEET, ONE_BLOCK, _config(horizon_days=2, start_time='10:00')),
        'start': (FLEET, ONE_BLOCK, _config()),
        'reserve': (FLEET, ONE_BLOCK, _config(end_soc_mode='reserve')),
        'fraction': (FLEET, ONE_BLOCK, _config(end_soc_mode='fraction',
                                               end_soc_fraction=0.9)),
        'unpriced': (FLEET, ONE_BLOCK, _config(price_demand=False)),
        'partial': (one_bus, overlapping, _config()),
        'owl': (FLEET, owl, _config()),
    }
    return {name: solve(f, b, DEPOT, TARIFF, c) for name, (f, b, c) in cases.items()}


def _bus(result, b, column):
    s = result.schedule
    return s[s['bus'] == b].set_index('time')[column].sort_index()


def _meter_peak(result):
    return result.schedule.groupby('time')['gridPowToB'].sum().max()


# --------------------------------------------------------------------------- carry-over, start_time

def test_start_time_freezes_the_morning(runs):
    r = runs['carry']
    assert r.solved, r.status
    assert r.start_quarter == 40  # 10:00
    frozen = range(DAY_START, 40)  # absolute quarters 03:00..09:45 of day 1
    for b, cap, soc in ((0, 400, 0.7), (1, 400, 0.5)):
        use = _bus(r, b, 'chargerUse').loc[frozen.start:frozen.stop - 1]
        eB = _bus(r, b, 'eB').loc[frozen.start:frozen.stop - 1]
        assert use.max() < 0.5
        assert (eB - cap * soc).abs().max() < TOL


def test_block_already_gone_is_not_offered_on_day_one(runs):
    r = runs['carry']
    # Two days, one block a day, but day 1's 06:00 pull-out is before 10:00.
    assert r.summary['asked'] == 1 and r.summary['covered'] == 1
    # Filed under the calendar day it departs in (0-based): day 2.
    assert set(r.assignments['day']) == {1}
    assert r.assignment_table()['day'].tolist() == [2]


def test_day_two_opens_where_day_one_closed(runs):
    r = runs['carry']
    day1_last = DAY_START + 95
    for b in (0, 1):
        eB = _bus(r, b, 'eB')
        assert eB[day1_last + 1] == pytest.approx(eB[day1_last], abs=TOL)
    # Two full windows of rows.
    assert r.schedule['time'].min() == DAY_START
    assert r.schedule['time'].max() == DAY_START + 2 * 96 - 1


# --------------------------------------------------------------------------- _window_blocks (pure)

def test_window_blocks_places_a_past_midnight_block():
    # 23:30 -> 00:45 is quarters 94 -> 3. In the 03:00 window it sits at
    # 94 - 1 - 12 = 81 and lasts (3 - 94) mod 96 = 5 quarters.
    assert _window_blocks(DAY_START, [94], [3], 0) == {0: (81, 86)}
    # The second day's window places it identically.
    assert _window_blocks(DAY_START + 96, [94], [3], 0) == {0: (81, 86)}


def test_window_blocks_drops_a_block_running_past_the_window_end():
    # 01:00 -> 05:00 straddles the 03:00 boundary: it would start at window
    # quarter 87 and return at 103 > 95, so its energy could not be deducted.
    assert _window_blocks(DAY_START, [4], [20], 0) == {}


def test_window_blocks_frozen_excludes_earlier_departures():
    # Frozen to 10:00 (28 quarters into the window): 06:00 (q24 -> 11) is
    # gone, 10:30 (q42 -> 29) is still offered.
    assert _window_blocks(DAY_START, [24, 42], [56, 60], 28) == {1: (29, 47)}


@pytest.mark.xfail(strict=True, reason=(
    "BUG: a block that crosses the 03:00 operating-day boundary is dropped by "
    "_window_blocks and never mentioned: the status reads 'all N block-days "
    "covered' while the block was never offered (only beyond-range blocks are "
    "reported). An agency with owl service would be told everything is covered."))
def test_block_that_fits_no_window_is_reported(runs):
    r = runs['owl']
    assert r.solved
    assert 'owl' in r.status


# --------------------------------------------------------------------------- end-of-horizon SOC

def test_end_soc_modes_hold_their_targets(runs):
    for b, cap, soc in ((0, 400, 0.7), (1, 400, 0.5)):
        assert _bus(runs['start'], b, 'eB').iloc[-1] >= cap * soc - TOL
        assert _bus(runs['reserve'], b, 'eB').iloc[-1] >= 0.2 * cap - TOL
        assert _bus(runs['fraction'], b, 'eB').iloc[-1] >= 0.9 * cap - TOL


def test_end_soc_modes_cost_in_order(runs):
    # Targets: reserve 80 kWh <= start (280, 200) <= fraction 360 kWh, so each
    # run is a relaxation of the next; see the module docstring for the bound.
    g = Config().mip_gap
    z = {k: runs[k].objective for k in ('reserve', 'start', 'fraction')}
    assert all(runs[k].solved for k in z)
    assert z['reserve'] <= z['start'] / (1 - g) + TOL
    assert z['start'] <= z['fraction'] / (1 - g) + TOL


# --------------------------------------------------------------------------- demand pricing

def test_unpriced_plan_does_not_beat_the_priced_bill(runs):
    # The unpriced schedule is feasible for the priced model with its peak
    # variable at the unpriced schedule's meter peak m_U, so
    #   E_P + d * peak_P = z_P <= (E_U + d * m_U) / (1 - g).
    # And the priced schedule is feasible for the unpriced model, so
    #   E_U <= E_P / (1 - g).
    priced, unpriced = runs['start'], runs['unpriced']
    assert unpriced.solved, unpriced.status
    assert unpriced.summary['scenario']['peak_priced'] is False
    g = Config().mip_gap
    d = TARIFF.demand_charge_per_kw / Config().days_per_month
    e_p = priced.summary['optimized']['energy_cost_day']
    e_u = unpriced.summary['optimized']['energy_cost_day']
    m_u = _meter_peak(unpriced)
    assert priced.objective <= (e_u + d * m_u) / (1 - g) + TOL
    assert e_u <= e_p / (1 - g) + TOL
    # The story the demo tells, on this case: pricing the peak flattens it.
    assert _meter_peak(priced) <= m_u + TOL


@pytest.mark.xfail(strict=True, reason=(
    "BUG: with price_demand=False the cost objective has no peak term, so the "
    "solver's free `peak` variable (bounds 0..grid_kw) is reported as peak_kw "
    "instead of the meter's real peak; here 200 kW reported vs ~64 kW drawn. "
    "monthly = energy*30 + demand*peak_kw is overstated accordingly. The "
    "committed demo_cache/no-demand-charge bundle shows it: peak_kw 500.0 vs a "
    "208.5 kW schedule peak, about $5,830/month too high."))
def test_unpriced_run_reports_the_meter_peak(runs):
    r = runs['unpriced']
    assert r.summary['optimized']['peak_kw'] == pytest.approx(_meter_peak(r), abs=TOL)


# --------------------------------------------------------------------------- partial coverage

def test_one_bus_two_overlapping_blocks_is_partial_not_infeasible(runs):
    r = runs['partial']
    assert is_solved(r.status) and r.solved, r.status
    assert r.status.startswith(('Optimal solution found', 'Stopped at'))
    assert is_partial(r.status)
    assert 'covered 1 of 2 block-days' in r.status
    assert 'no bus for day' in r.status
    assert r.summary is not None
    assert r.summary['covered'] == 1 and r.summary['asked'] == 2
    table = r.assignment_table()
    assert table['bus_id'].isna().sum() == 1


@pytest.mark.xfail(strict=True, reason=(
    "BUG: the 'no bus for day N' status uses the 0-based calendar index, so a "
    "one-day plan reads 'no bus for day 0: b1'. assignment_table() reports the "
    "same block-day as day 1."))
def test_partial_status_names_the_day_one_based(runs):
    r = runs['partial']
    missing = r.assignment_table().query('bus_id.isna()', engine='python')
    day, block = int(missing['day'].iloc[0]), missing['block_id'].iloc[0]
    assert day == 1
    assert f'no bus for day {day}: {block}' in r.status


# --------------------------------------------------------------------------- every block beyond range

def _beyond_range_case():
    blocks = pd.DataFrame({'block_id': ['long'], 'start': ['05:00'], 'end': ['22:00'],
                           'miles': [200]})  # 500 kWh at 2.5 kWh/mile
    return FLEET, blocks


def test_every_block_beyond_range_is_a_status_not_a_crash():
    fleet, blocks = _beyond_range_case()
    r = solve(fleet, blocks, DEPOT, TARIFF, _config())
    # 400 kWh packs with a 20% reserve give 320 kWh.
    assert r.status.startswith('Every block needs more than the 320 kWh')
    assert 'long' in r.status
    assert not r.solved and r.summary is None


def test_cli_exits_1_when_every_block_is_beyond_range(tmp_path):
    fleet, blocks = _beyond_range_case()
    case = tmp_path / 'case'
    case.mkdir()
    fleet.to_csv(case / 'buses.csv', index=False)
    blocks.to_csv(case / 'blocks.csv', index=False)
    (case / 'depot.yml').write_text('chargers: 2\ncharger_kw: 60\ngrid_kw: 200\n')
    (case / 'tariff.yml').write_text(f'demand_charge_per_kw: 15\nhourly: {[0.15] * 24}\n')
    (case / 'config.yml').write_text('horizon_days: 1\ntime_limit_s: 30\n')
    assert cli_main(['run', str(case), '--out', str(tmp_path / 'out')]) == 1
