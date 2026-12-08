"""Charge scheduling for battery-electric bus depots.

    from chargeopt import load_case, solve
    case = load_case('examples/demo')
    result = solve(case.fleet, case.blocks, case.depot, case.tariff, case.config)
    result.summary['monthly_saving']

See docs/chargeopt.md for the input format.
"""

from chargeopt.inputs import (Case, Config, Depot, InputError, Tariff, load_case,
                              normalize_blocks, normalize_fleet)
from chargeopt.solver import Result, is_partial, is_solved, solve

__all__ = ['Case', 'Config', 'Depot', 'InputError', 'Result', 'Tariff', 'is_partial',
           'is_solved', 'load_case', 'normalize_blocks', 'normalize_fleet', 'solve']
