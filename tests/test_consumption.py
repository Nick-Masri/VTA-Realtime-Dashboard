import pandas as pd

from chargeopt.consumption import block_energy
from chargeopt.inputs import normalize_blocks, normalize_fleet

FLEET = normalize_fleet(pd.DataFrame({'bus_id': ['1', '2'], 'battery_kwh': [400, 200],
                                      'soc_pct': [50, 50], 'kwh_per_mile': [None, 3.0]}))
BLOCKS = normalize_blocks(pd.DataFrame({'block_id': ['a'], 'start': ['06:00'],
                                        'end': ['10:00'], 'miles': [10]}))


def test_flat_rate_with_per_bus_override():
    energy, note = block_energy(FLEET, BLOCKS, 'fixed', kwh_per_mile=2.0)
    assert energy == {(0, 0): 20.0, (1, 0): 30.0}
    assert 'per-bus' in note


def test_model_mode_without_predictor_falls_back_and_says_so():
    energy, note = block_energy(FLEET, BLOCKS, 'interval')
    assert energy[(0, 0)] == 25.0
    assert 'no consumption model' in note


def test_predictor_percent_is_scaled_per_pack():
    def predictor(pairs, alpha):
        return pd.DataFrame({'pred': [5.0] * len(pairs), 'high': [10.0] * len(pairs)})
    energy, note = block_energy(FLEET, BLOCKS, 'interval', predictor=predictor)
    assert energy == {(0, 0): 40.0, (1, 0): 20.0}
    assert 'upper 90% interval' in note
    energy, _ = block_energy(FLEET, BLOCKS, 'point', predictor=predictor)
    assert energy[(0, 0)] == 20.0


def test_failing_predictor_falls_back():
    def broken(pairs, alpha):
        raise RuntimeError('no weather')
    energy, note = block_energy(FLEET, BLOCKS, 'interval', predictor=broken)
    assert energy[(0, 0)] == 25.0 and 'could not be scored (RuntimeError)' in note
