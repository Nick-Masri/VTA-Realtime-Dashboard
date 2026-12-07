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
