"""Freeze the format of chargeopt/demo_cache/ (read-only; never writes).

Another session renders a demo video from these files, so the file set, CSV
headers and meta.json keys are a contract. `scenario.peak_priced` exists in
only one bundle, so the summary is checked as a required subset.
"""
import json
import os

import pytest

from chargeopt import demo
from chargeopt.optimization import is_solved

FILES = {'assignments.csv', 'blocks.csv', 'buses.csv', 'chargers.csv',
         'meta.json', 'schedule.csv'}
HEADERS = {
    'assignments.csv': 'bus,day,route,assignment',
    'schedule.csv': 'bus,time,powerCB,gridPowToB,eB,chargerUse',
    'buses.csv': 'vehicle,soc,status',
    'blocks.csv': 'block_id,block_startTime,block_endTime,Mileage',
    'chargers.csv': 'stationName',
}
META_KEYS = {'label', 'blurb', 'results', 'startTimeNum', 'summary', 'results_row',
             'built_at'}
SUMMARY_KEYS = {'demand_charge_per_kw', 'consumption', 'proved', 'gap', 'covered', 'asked',
                'optimized', 'baseline', 'monthly_saving', 'monthly_saving_pct', 'scenario'}
FIGURE_KEYS = {'energy_cost_day', 'peak_kw', 'energy_kwh', 'cost_per_kwh', 'monthly'}
SCENARIO_KEYS = {'chargers', 'charger_kw', 'grid_kw', 'demand_per_kw', 'basis'}
ROW_KEYS = {'case_name', 'numBuses', 'ebMaxKwh', 'numChargers', 'chargerPower', 'routes',
            'gridMaxPower', 'obj_val', 'sol_time', 'date'}
SLUGS = ['as-built', 'two-more-chargers', 'no-demand-charge']


def check_bundle_dir(folder):
    """The on-disk contract for one bundle folder."""
    assert set(os.listdir(folder)) == FILES
    for name, header in HEADERS.items():
        with open(os.path.join(folder, name)) as handle:
            assert handle.readline().strip() == header, name
    with open(os.path.join(folder, 'meta.json')) as handle:
        meta = json.load(handle)
    assert set(meta) == META_KEYS
    assert isinstance(meta['startTimeNum'], int) and not isinstance(meta['startTimeNum'], bool)
    assert is_solved(meta['results'])
    summary = meta['summary']
    assert SUMMARY_KEYS <= set(summary)
    assert SCENARIO_KEYS <= set(summary['scenario'])
    for side in ('optimized', 'baseline'):
        assert FIGURE_KEYS <= set(summary[side])
    assert ROW_KEYS <= set(meta['results_row'])
    return meta


def check_consistency(summary):
    """The monthly maths the page shows: energy x days + demand x peak."""
    rate = summary['demand_charge_per_kw']
    for side in ('optimized', 'baseline'):
        fig = summary[side]
        assert fig['monthly'] == pytest.approx(
            fig['energy_cost_day'] * 30 + rate * fig['peak_kw'], rel=1e-9)
        assert fig['energy_kwh'] > 0 and fig['cost_per_kwh'] > 0
    saved = summary['baseline']['monthly'] - summary['optimized']['monthly']
    assert summary['monthly_saving'] == pytest.approx(saved, rel=1e-9)
    assert summary['monthly_saving_pct'] == pytest.approx(
        100 * saved / summary['baseline']['monthly'], rel=1e-9)
    assert summary['covered'] == summary['asked'] == 10


def test_scenarios_are_the_three_committed_bundles():
    assert [s['slug'] for s in demo.SCENARIOS] == SLUGS
    assert [s['slug'] for s in demo.available()] == SLUGS


@pytest.mark.parametrize('slug', SLUGS)
def test_bundle_files_and_meta(slug):
    meta = check_bundle_dir(os.path.join(demo.CACHE_DIR, slug))
    check_consistency(meta['summary'])


def test_peak_priced_is_optional_and_only_false_when_present():
    seen = {}
    for slug in SLUGS:
        with open(os.path.join(demo.CACHE_DIR, slug, 'meta.json')) as handle:
            scenario = json.load(handle)['summary']['scenario']
        seen[slug] = scenario.get('peak_priced')
    assert seen['no-demand-charge'] is False
    assert seen['as-built'] in (None, True) and seen['two-more-chargers'] in (None, True)


@pytest.mark.parametrize('slug', SLUGS)
def test_load_gives_the_frames_the_page_reads(slug):
    bundle = demo.load(slug)
    assert bundle is not None and is_solved(bundle['results'])
    assert list(bundle['buses'].columns) == ['vehicle', 'soc', 'status']
    assert list(bundle['blocks'].columns) == [
        'block_id', 'block_startTime', 'block_endTime', 'Mileage']
    assert list(bundle['chargers'].columns) == ['stationName']
    art = bundle['artifacts']
    assert list(art['assignments'].columns) == ['bus', 'day', 'route', 'assignment']
    assert list(art['schedule'].columns) == [
        'bus', 'time', 'powerCB', 'gridPowToB', 'eB', 'chargerUse']
    assert isinstance(bundle['startTimeNum'], int)
    assert ROW_KEYS <= set(art['results_row'])
    # The fixed fleet every scenario is run against.
    buses, blocks, chargers = demo.fleet()
    assert len(bundle['buses']) == len(buses) == 6
    assert len(bundle['blocks']) == len(blocks) == 5
    # The page parses these as strings ('82%') and clock strings.
    assert bundle['buses']['soc'].str.endswith('%').all()
    assert bundle['blocks']['block_startTime'].str.contains('AM|PM').all()


def test_scenarios_differ_where_they_should():
    figs = {s: demo.load(s)['summary'] for s in SLUGS}
    assert figs['as-built']['scenario']['chargers'] == 4
    assert figs['two-more-chargers']['scenario']['chargers'] == 6
    assert figs['no-demand-charge']['scenario'].get('peak_priced') is False
