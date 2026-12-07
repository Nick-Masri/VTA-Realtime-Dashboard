"""Savings regression golden: examples/demo, flat 2.5 kWh/mile, one day.

The golden (tests/golden/demo_fixed_1day.json) was written from a real solve,
not typed in. To regenerate after an intended model change, solve
examples/demo with horizon_days=1, time_limit_s=60, check the run reports
proved=True, and copy the summary's figures and assignment_table() over the
JSON. Say in the commit why the numbers moved.

Tolerances, derived rather than guessed:

* Optimized bill. For a one-day plan with the demand charge priced, the cost
  pass minimises  z = energy_day + (D / 30) * peak,  and the summary reports
  monthly = 30 * energy_day + D * peak = 30 * z. HiGHS stops once
  (z - bound) / z <= g (Config.mip_gap = 0.03), so any proved run satisfies
  OPT <= z <= OPT / (1 - g). Two proved runs - the golden's and today's - are
  therefore within a factor 1 / (1 - g) of each other in either direction:
      golden * (1 - g) <= monthly <= golden / (1 - g)      (about -3.0%/+3.09%)
  This only holds when the run reached the gap, so `proved` is asserted first:
  a run stopped by the time limit carries no such guarantee.

* Baseline. Charge-on-arrival is a deterministic simulation of the duties the
  optimizer chose, so it has no gap: given the same block assignment it must
  reproduce the golden to rounding (1e-6). Tied optima can legitimately hand
  a block to a different bus, and the gap does not bound how that moves the
  baseline, so the exact check runs only when the assignment matches.

* Saving. baseline - optimized, so it inherits both: exact baseline minus the
  optimized interval above.
"""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from chargeopt import load_case, solve

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = json.loads((Path(__file__).parent / 'golden' / 'demo_fixed_1day.json').read_text())
TOL = 1e-6


@pytest.fixture(scope='module')
def demo():
    case = load_case(ROOT / 'examples' / 'demo')
    assert case.config.consumption_mode == 'fixed'
    config = replace(case.config, horizon_days=1, time_limit_s=60)
    result = solve(case.fleet, case.blocks, case.depot, case.tariff, config)
    return result, case, config


def _assignment(result):
    table = result.assignment_table()
    return dict(zip(table['block_id'], table['bus_id']))


def test_demo_covers_every_block_and_reaches_the_gap(demo):
    result, _, config = demo
    assert result.solved, result.status
    s = result.summary
    assert s['covered'] == s['asked'] == GOLDEN['asked'] == 5
    assert s['gap'] == config.mip_gap == GOLDEN['mip_gap']
    assert s['proved'], ('the cost pass stopped on the time limit, so the gap bound '
                         'below does not apply: ' + result.status)


def test_optimized_monthly_within_the_gap_of_the_golden(demo):
    result, _, config = demo
    g = config.mip_gap
    s = result.summary
    # The premise of the bound: monthly is 30x the objective the gap applies to.
    assert s['optimized']['monthly'] == pytest.approx(
        config.days_per_month * result.objective, abs=TOL)
    golden = GOLDEN['optimized']['monthly']
    assert golden * (1 - g) - TOL <= s['optimized']['monthly'] <= golden / (1 - g) + TOL


def test_energy_bought_matches_hand_arithmetic(demo):
    # Six 440 kWh packs at 82, 61, 94, 45, 73, 88 %: deficits sum to 690.8 kWh.
    # Five blocks, 96 + 88 + 112 + 104 + 78 = 478 miles * 2.5 = 1195 kWh.
    # Charge-on-arrival refills every pack and every block: (690.8 + 1195) / 0.94
    # at the meter, whichever bus runs which block.
    result = demo[0]
    s = result.summary
    assert s['baseline']['energy_kwh'] == pytest.approx((690.8 + 1195) / 0.94, abs=TOL)
    # The plan ends each bus at its starting charge (end_soc_mode 'start'), so
    # it must at least buy back what the blocks used.
    assert s['optimized']['energy_kwh'] >= 1195 / 0.94 - TOL


def test_baseline_matches_golden_for_the_same_duties(demo):
    result = demo[0]
    if _assignment(result) != GOLDEN['assignment']:
        pytest.skip(f'tied optimum chose different duties {_assignment(result)}; the '
                    'baseline is only pinned for the golden assignment')
    base = result.summary['baseline']
    for key, value in GOLDEN['baseline'].items():
        assert base[key] == pytest.approx(value, abs=TOL), key


def test_saving_positive_and_within_derived_band(demo):
    result, _, config = demo
    g = config.mip_gap
    s = result.summary
    assert s['monthly_saving'] > 0
    assert s['optimized']['peak_kw'] < s['baseline']['peak_kw']
    base = s['baseline']['monthly']
    golden_opt = GOLDEN['optimized']['monthly']
    assert base - golden_opt / (1 - g) - TOL <= s['monthly_saving'] \
        <= base - golden_opt * (1 - g) + TOL
