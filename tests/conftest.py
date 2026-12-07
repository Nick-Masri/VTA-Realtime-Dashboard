import os

import pandas as pd
import pytest

from chargeopt import Config, Depot, Tariff


def make_small_case():
    """Three buses, two blocks, two chargers, one day: solves in seconds."""
    fleet = pd.DataFrame({'bus_id': ['A', 'B', 'C'], 'battery_kwh': [400, 400, 300],
                          'soc_pct': [80, 60, 90]})
    blocks = pd.DataFrame({'block_id': ['b1', 'b2'], 'start': ['06:00', '07:30'],
                           'end': ['14:00', '16:00'], 'miles': [90, 70]})
    depot = Depot(chargers=2, charger_kw=60, grid_kw=200)
    tariff = Tariff.from_dict({
        'demand_charge_per_kw': 15,
        'periods': [{'start': '16:00', 'end': '21:00', 'price': 0.45}],
        'default_price': 0.15,
    })
    config = Config(horizon_days=1, time_limit_s=60)
    return fleet, blocks, depot, tariff, config


@pytest.fixture
def small_case():
    return make_small_case()


def pytest_addoption(parser):
    parser.addoption('--runslow', action='store_true', default=False,
                     help='also run tests marked slow (or set RUN_SLOW=1)')


def _run_slow(config):
    return (config.getoption('--runslow')
            or os.environ.get('RUN_SLOW', '').lower() in ('1', 'true', 'yes'))


def pytest_collection_modifyitems(config, items):
    if _run_slow(config):
        return
    skip = pytest.mark.skip(reason='slow: use --runslow or RUN_SLOW=1')
    for item in items:
        if 'slow' in item.keywords:
            item.add_marker(skip)
