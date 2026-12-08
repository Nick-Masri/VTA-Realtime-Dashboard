"""ChargeOpt scenario overrides, results_row and the run log (tmp OUTPUTS only)."""
import os
from datetime import datetime

import pandas as pd
import pytest

from chargeopt import demo, optimization
from chargeopt.optimization import ChargeOpt, is_solved

START = datetime(2026, 9, 22, 21, 5)


def make(scenario=None, write_outputs=False, **frames):
    buses, blocks, chargers = demo.fleet()
    buses = frames.get('buses', buses)
    blocks = frames.get('blocks', blocks)
    chargers = frames.get('chargers', chargers)
    return ChargeOpt(buses, blocks, chargers,
                     scenario={'consumption_mode': 'fixed', **(scenario or {})},
                     start_time=START, predictor=None, write_outputs=write_outputs)


@pytest.fixture(scope='module')
def solved(tmp_path_factory):
    """One shared solve, with a sliced fleet so it is quick."""
    buses, blocks, chargers = demo.fleet()
    opt = make(buses=buses.iloc[:3], blocks=blocks.iloc[:2],
               scenario={'demandChargePerKw': 0, 'tariff': {'peak': 0.5}})
    status, start = opt.solve()
    assert is_solved(status), status
    return opt


def test_zero_chargers_is_a_status():
    status, start = make({'numChargers': 0}).solve()
    assert status == 'No chargers selected' and start == 85


def test_no_buses_and_no_blocks_are_statuses():
    buses, blocks, chargers = demo.fleet()
    assert make(buses=buses.iloc[:0]).solve()[0] == 'No buses selected'
    assert make(blocks=blocks.iloc[:0]).solve()[0] == 'No blocks selected'


def test_setting_treats_zero_as_an_answer_and_none_as_missing():
    opt = make({'a': 0, 'b': None})
    assert opt._setting('a', 20) == 0
    assert opt._setting('b', 20) == 20
    assert opt._setting('missing', 20) == 20


def test_explicit_zero_demand_charge_is_honoured(solved):
    assert solved.summary['demand_charge_per_kw'] == 0
    assert solved.summary['scenario']['demand_per_kw'] == 0
    fig = solved.summary['optimized']
    assert fig['monthly'] == pytest.approx(fig['energy_cost_day'] * 30)


def test_tariff_overrides_reach_the_solve_and_are_recorded(solved):
    assert solved.summary['scenario']['tariff'] == {'peak': 0.5}


def test_tariff_override_reaches_vta_summer(monkeypatch):
    seen = {}
    real = optimization.Tariff.vta_summer

    def spy(demand, rates=None):
        seen.update(demand=demand, rates=rates)
        return real(demand, rates)

    monkeypatch.setattr(optimization.Tariff, 'vta_summer', staticmethod(spy))
    buses, blocks, _ = demo.fleet()
    opt = make(buses=buses.iloc[:1], blocks=blocks.iloc[:1],
               scenario={'tariff': {'peak': 0.9}, 'demandChargePerKw': 7})
    opt.solve()
    assert seen == {'demand': 7, 'rates': {'peak': 0.9}}


def test_scenario_depot_overrides_in_summary(solved):
    sc = solved.summary['scenario']
    assert sc['chargers'] == 4 and sc['charger_kw'] == 49 and sc['grid_kw'] == 500
    assert sc['basis'] == 'fixed'


def test_artifacts_none_before_a_solve():
    assert make().artifacts() is None


def test_results_row_keys(solved):
    solved.case_name = 'x'
    row = solved.results_row()
    assert set(row) == {'case_name', 'numBuses', 'ebMaxKwh', 'numChargers', 'chargerPower',
                        'routes', 'gridMaxPower', 'obj_val', 'sol_time', 'date'}
    assert row['numBuses'] == 3 and row['ebMaxKwh'] == 440
    assert row['numChargers'] == 4 and row['gridMaxPower'] == 500


def test_write_outputs_to_tmp(solved, tmp_path, monkeypatch):
    out = tmp_path / 'outputs'
    monkeypatch.setattr(optimization, 'OUTPUTS', str(out))
    solved._write_outputs()
    name = solved.case_name
    assert name.startswith('chargeopt_')
    assert sorted(os.listdir(out)) == sorted([f'{name}.csv', f'assignments_{name}.csv',
                                              'results.csv'])
    assert len(pd.read_csv(out / 'results.csv')) == 1
    solved._write_outputs()   # same second is fine: the log appends
    log = pd.read_csv(out / 'results.csv')
    assert len(log) == 2 and log['numBuses'].tolist() == [3, 3]
    assert list(pd.read_csv(out / f'{name}.csv').columns) == [
        'bus', 'time', 'powerCB', 'gridPowToB', 'eB', 'chargerUse']
    assert not os.path.exists(os.path.join(optimization.HERE, 'outputs', f'{name}.csv'))
