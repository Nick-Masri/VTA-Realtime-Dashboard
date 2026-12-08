"""The monthly bill is priced on steady-state service days, not on every day
of the solve. A first day that is already over when the plan is built has no
service; averaging it in diluted the demo's daily cost by a third."""
import pandas as pd
import pytest

from chargeopt import Config, solve
from tests.conftest import make_small_case


def _run(**config):
    fleet, blocks, depot, tariff, _ = make_small_case()
    # Solved to (near) optimality, so the two runs below compare plans, not
    # two incumbents inside a 3% gap.
    cfg = Config(time_limit_s=60, mip_gap=1e-6, **config)
    return solve(fleet, blocks, depot, tariff, cfg)


@pytest.fixture(scope='module')
def runs():
    return {
        # Two full operating days.
        'full': _run(horizon_days=2),
        # Built at 23:00: day 0 is frozen past both pull-outs, so it runs no
        # service, followed by the same two operating days.
        'late': _run(horizon_days=3, start_time='23:00'),
    }


def test_day_without_service_is_not_billed(runs):
    full, late = runs['full'], runs['late']
    assert full.solved and late.solved
    assert full.summary['service_days'] == late.summary['service_days'] == 2
    assert late.summary['asked'] == full.summary['asked'] == 4
    for key in ('energy_cost_day', 'peak_kw', 'monthly'):
        assert late.summary['optimized'][key] == pytest.approx(
            full.summary['optimized'][key], rel=1e-3), key


def test_per_day_cost_matches_the_service_days_in_the_schedule(runs):
    late = runs['late']
    sched = late.schedule.copy()
    _, _, _, tariff, _ = make_small_case()
    sched['window'] = (sched['time'] - 12) // 96
    sched['cost'] = 0.25 * sched['gridPowToB'] * sched['time'].map(
        lambda t: tariff.prices[t % 96])
    per_window = sched.groupby('window')['cost'].sum()
    assert per_window.loc[0] == pytest.approx(0.0, abs=1e-6)
    assert late.summary['optimized']['energy_cost_day'] == pytest.approx(
        per_window.loc[[1, 2]].mean(), rel=1e-6)
    # The old basis spread the same spend over all three days.
    assert late.summary['optimized']['energy_cost_day'] > per_window.sum() / 3 * 1.2
