"""Consumption predictor fault handling (P1-11)."""

import numpy as np
import pandas as pd
import pytest

from chargeopt.consumption import block_energy


@pytest.fixture
def frames():
    fleet = pd.DataFrame({'bus_id': ['A', 'B'], 'battery_kwh': [400.0, 300.0],
                          'soc_pct': [80, 80], 'kwh_per_mile': [np.nan, np.nan]})
    blocks = pd.DataFrame({'block_id': ['b1', 'b2'], 'miles': [100.0, 50.0]})
    return fleet, blocks


def flat_energy(frames):
    return block_energy(*frames, mode='fixed', kwh_per_mile=2.5)[0]


def _predictor(pred, high=None):
    def predict(pairs, alpha):
        n = len(pairs)
        p = pred(n) if callable(pred) else pred
        return pd.DataFrame({'pred': p, 'high': p if high is None else high})
    return predict


@pytest.mark.parametrize('mode', ['point', 'interval'])
def test_wrong_length_falls_back_to_flat_and_says_so(frames, mode):
    energy, note = block_energy(*frames, mode=mode, predictor=_predictor([10.0, 20.0]))
    assert energy == flat_energy(frames)
    assert 'could not be scored (ValueError)' in note


@pytest.mark.parametrize('bad', [float('nan'), float('inf'), -np.inf])
def test_nan_or_inf_prediction_falls_back(frames, bad):
    energy, note = block_energy(*frames, mode='point',
                                predictor=_predictor([10.0, bad, 10.0, 10.0]))
    assert energy == flat_energy(frames)
    assert 'could not be scored (ValueError)' in note


def test_only_the_column_for_the_mode_is_checked(frames):
    # NaN in 'high' does not matter in point mode, and does in interval mode.
    pred = [10.0] * 4
    p = lambda pairs, alpha: pd.DataFrame({'pred': pred, 'high': [np.nan] * 4})
    energy, note = block_energy(*frames, mode='point', predictor=p)
    assert note == 'consumption model, point prediction'
    assert energy[(0, 0)] == pytest.approx(40.0)
    _, note = block_energy(*frames, mode='interval', predictor=p)
    assert 'could not be scored' in note


def test_missing_column_is_reported_as_keyerror(frames):
    p = lambda pairs, alpha: pd.DataFrame({'pred': [1.0] * 4})
    _, note = block_energy(*frames, mode='interval', predictor=p)
    assert 'could not be scored (KeyError)' in note


def test_predictor_exception_type_is_named(frames):
    def boom(pairs, alpha):
        raise RuntimeError('model gone')
    _, note = block_energy(*frames, mode='point', predictor=boom)
    assert 'could not be scored (RuntimeError)' in note


def test_good_prediction_is_percent_of_each_buses_own_pack(frames):
    energy, note = block_energy(*frames, mode='point',
                                predictor=_predictor([10.0, 20.0, 30.0, 40.0]))
    assert note == 'consumption model, point prediction'
    # pairs run bus-major: (A,b1) (A,b2) (B,b1) (B,b2)
    assert energy == {(0, 0): 40.0, (0, 1): 80.0, (1, 0): 90.0, (1, 1): 120.0}


def test_interval_note_states_the_band(frames):
    _, note = block_energy(*frames, mode='interval', alpha=0.2,
                           predictor=_predictor([5.0] * 4, high=[9.0] * 4))
    assert note == ('consumption model, upper 80% interval '
                    '(about the 90% consumption level)')


def test_predictor_receives_pairs_and_alpha(frames):
    seen = {}

    def spy(pairs, alpha):
        seen.update(pairs=pairs, alpha=alpha)
        return pd.DataFrame({'pred': [1.0] * 4, 'high': [1.0] * 4})
    block_energy(*frames, mode='point', alpha=0.05, predictor=spy)
    assert seen == {'pairs': [('A', 100.0), ('A', 50.0), ('B', 100.0), ('B', 50.0)],
                    'alpha': 0.05}


def test_no_predictor_in_model_mode_notes_it(frames):
    energy, note = block_energy(*frames, mode='point')
    assert energy == flat_energy(frames)
    assert note.endswith('no consumption model was supplied')


def test_per_bus_rate_note_and_nan_default(frames):
    fleet, blocks = frames
    fleet = fleet.assign(kwh_per_mile=[3.0, np.nan])
    energy, note = block_energy(fleet, blocks, mode='fixed', kwh_per_mile=2.0)
    assert energy[(0, 0)] == 300.0 and energy[(1, 0)] == 200.0
    assert note == 'per-bus kWh/mile (2 where not given)'
