import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

from chargeopt import solve
from tests.conftest import make_small_case


@pytest.fixture(scope='module')
def solved():
    fleet, blocks, depot, tariff, config = make_small_case()
    return solve(fleet, blocks, depot, tariff, config), depot, fleet


def test_no_streamlit_needed():
    # In a fresh interpreter: in the app job, collecting tests/app imports
    # Streamlit into this process, so checking sys.modules here would depend
    # on test order rather than on chargeopt.
    code = ("import sys, chargeopt, chargeopt.solver, chargeopt.cli; "
            "assert 'streamlit' not in sys.modules, 'chargeopt imported streamlit'")
    done = subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).parents[1],
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr


def test_small_instance_solves_and_covers_every_block(solved):
    result, _, _ = solved
    assert result.solved, result.status
    assert result.summary['covered'] == result.summary['asked'] == 2
    a = result.assignments
    per_block = a.groupby(['day', 'route'])['assignment'].sum()
    assert (per_block == 1).all()
    # One block per bus per day.
    assert (a.groupby(['day', 'bus'])['assignment'].sum() <= 1).all()


def test_optimized_cost_not_above_baseline(solved):
    s = solved[0].summary
    assert s['optimized']['monthly'] <= s['baseline']['monthly'] + 1e-6
    assert s['monthly_saving'] >= -1e-6


def test_schedule_respects_depot_and_reserve(solved):
    result, depot, fleet = solved
    sched = result.schedule
    per_quarter = sched.groupby('time')
    assert (per_quarter['chargerUse'].sum() <= depot.chargers + 1e-6).all()
    assert (per_quarter['gridPowToB'].sum() <= depot.grid_kw + 1e-6).all()
    floor = sched['bus'].map(lambda b: 0.2 * fleet['battery_kwh'][b])
    assert (sched['eB'] >= floor - 1e-6).all()
    assert result.summary['optimized']['peak_kw'] <= depot.grid_kw + 1e-6


def test_tables_are_by_id(solved):
    result = solved[0]
    table = result.assignment_table()
    assert set(table['block_id']) == {'b1', 'b2'}
    assert table['bus_id'].notna().all()
    sched = result.schedule_table()
    assert set(sched['bus_id']) == {'A', 'B', 'C'} and sched['soc_pct'].max() <= 100


def test_block_beyond_range_is_excluded_and_reported(small_case):
    fleet, blocks, depot, tariff, config = small_case
    blocks = pd.concat([blocks, pd.DataFrame({'block_id': ['epic'], 'start': ['05:00'],
                                              'end': ['20:00'], 'miles': [500]})])
    result = solve(fleet, blocks, depot, tariff, config)
    assert result.solved and result.partial
    assert 'beyond range on one charge: epic' in result.status
    assert 2 not in set(result.assignments['route'])


def test_bus_below_reserve_is_refused_not_crashed(small_case):
    fleet, blocks, depot, tariff, config = small_case
    fleet = fleet.assign(soc_pct=[10, 60, 90])
    result = solve(fleet, blocks, depot, tariff, config)
    assert not result.solved and 'reserve at start: A' in result.status
