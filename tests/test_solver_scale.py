"""Nightly tier: fleet-scale solve budget and the full three-day example.

Both are @pytest.mark.slow (skipped on PRs once the harness registers the
marker). They solve at the documented defaults - 3 days, 300 s - because the
point is to catch a model change that makes the real-size problem slow or
lose coverage, which the one-day PR-tier cases cannot see.
"""

import json

import pandas as pd
import pytest

from chargeopt import Config, Depot, Tariff, solve
from chargeopt.cli import main as cli_main
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.slow


def _fleet_case():
    """The docs' benchmark shape: ten 440 kWh buses, eight blocks, three days,
    on the demo depot (four 49 kW chargers, 500 kW feed) and VTA summer tariff.
    Fixed numbers, no randomness."""
    fleet = pd.DataFrame({
        'bus_id': [f'{7501 + i}' for i in range(10)],
        'battery_kwh': [440] * 10,
        'soc_pct': [82, 61, 94, 55, 73, 88, 67, 79, 91, 70],
    })
    blocks = pd.DataFrame({
        'block_id': [f'B{i + 1}' for i in range(8)],
        'start': ['05:15', '05:45', '06:15', '06:45', '07:30', '09:00', '14:00', '15:30'],
        'end': ['13:15', '14:00', '14:30', '15:15', '16:00', '17:30', '22:00', '23:15'],
        # 2.5 kWh/mile: 175-300 kWh, all inside the 352 kWh a pack can give.
        'miles': [96, 88, 112, 104, 78, 70, 120, 90],
    })
    depot = Depot(chargers=4, charger_kw=49, grid_kw=500)
    return fleet, blocks, depot, Tariff.vta_summer()


def test_fleet_scale_solves_and_covers_within_budget():
    fleet, blocks, depot, tariff = _fleet_case()
    config = Config()  # defaults: 3 days, 300 s, mip_gap 0.03
    assert config.horizon_days == 3 and config.time_limit_s == 300
    result = solve(fleet, blocks, depot, tariff, config)
    assert result.solved, result.status
    s = result.summary
    assert s['asked'] == 8 * 3
    assert s['covered'] == s['asked'], result.status
    # The docs quote 110-125 s for the ten-bus case and a 300 s ceiling;
    # 240 s leaves headroom for a loaded runner while catching a regression.
    assert result.solve_seconds < 240, result.solve_seconds
    assert s['monthly_saving'] > 0


def test_full_demo_three_day_cli_run(tmp_path):
    out = tmp_path / 'out'
    assert cli_main(['run', str(ROOT / 'examples' / 'demo'), '--out', str(out)]) == 0
    summary = json.loads((out / 'summary.json').read_text())
    s = summary['summary']
    assert summary['solved'] is True, summary['status']
    assert s['asked'] == 5 * 3
    assert s['covered'] == s['asked']
    assert s['monthly_saving'] > 0
