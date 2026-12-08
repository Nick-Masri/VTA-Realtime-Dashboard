"""The VTA portal's adapter onto chargeopt.solve().

The portal hands over its own frames - buses as (vehicle, '85%' soc, status),
blocks with block_startTime / block_endTime / Mileage, a charger list - plus
per-run scenario overrides of config.yml. This turns them into the generic
inputs, solves, and keeps the old ChargeOpt surface (status string, start
quarter, .summary) so the Streamlit pages and the demo cache are unchanged.

What is VTA-specific and lives only here: the single pack size and charger
settings from config.yml, the summer weekday tariff, the MAPIE consumption
model as the default basis, and the run log written under chargeopt/outputs/.
"""

import os
from datetime import datetime

import pandas as pd
import yaml

from chargeopt.consumption import block_energy
from chargeopt.inputs import (Config, Depot, InputError, Tariff, clock_quarter,
                              normalize_blocks, normalize_fleet)
from chargeopt.solver import SOLVED_PREFIXES, is_partial, is_solved, solve  # noqa: F401

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, 'config.yml')
OUTPUTS = os.path.join(HERE, 'outputs')

# The portal's defaults, kept from before the solver was split out.
TIME_LIMIT_SECONDS = 300
CONSUMPTION_MODE = 'interval'
CONSUMPTION_ALPHA = 0.1


def load_config():
    with open(CONFIG_PATH) as handle:
        return yaml.safe_load(handle)


def portal_predictor():
    """The MAPIE model as the portal scores it (cached, with today's weather
    from Visual Crossing). None if the app's modules cannot be imported."""
    try:
        from components.consumption_model import predict_batch
    except Exception:
        return None
    return predict_batch


def one_charge_blocks(bus_ids, miles, scenario=None, predictor='portal'):
    """For each block, whether at least one of these buses could run it on a
    single depot charge - the screen solve() applies before planning, on the
    same energy basis. Lets the form leave impossible blocks unticked instead
    of offering them and reporting them back as beyond range."""
    scenario = scenario or {}
    if len(bus_ids) == 0 or len(miles) == 0:
        return [False] * len(miles)
    cfg = load_config()
    eb_max = float(scenario.get('ebMaxKwh') or cfg['ebMaxKwh'])
    fleet = normalize_fleet(pd.DataFrame({'bus_id': [str(b) for b in bus_ids],
                                          'battery_kwh': eb_max, 'soc_pct': 100}))
    blocks = pd.DataFrame({'miles': [float(m) for m in miles]})
    config = Config()
    energy, _ = block_energy(
        fleet, blocks, scenario.get('consumption_mode') or CONSUMPTION_MODE,
        scenario.get('consumption_alpha') or CONSUMPTION_ALPHA, config.kwh_per_mile,
        portal_predictor() if predictor == 'portal' else predictor)
    usable = eb_max * (1 - config.reserve_fraction)
    return [any(energy[(b, r)] < usable for b in range(len(fleet)))
            for r in range(len(blocks))]


def _unique_block_ids(routes):
    """The live feed can list one block id more than once (a block split
    into pieces, or a repeat). The old solver treated rows as separate duties
    and so does this: repeats become '476', '476 (2)', ... so the strict
    validator accepts them and messages can still tell them apart."""
    if 'block_id' not in routes.columns:
        return routes
    ids = routes['block_id'].astype(str)
    seen = ids.groupby(ids).cumcount()
    out = routes.copy()
    out['block_id'] = [i if n == 0 else f'{i} ({n + 1})' for i, n in zip(ids, seen)]
    return out


class ChargeOpt:
    def __init__(self, buses, routes, chargers, scenario=None, start_time=None,
                 predictor='portal', write_outputs=True):
        self.buses = buses
        self.routes = routes
        self.chargers = chargers
        # Per-run overrides of config.yml, so "what if we added two chargers"
        # is a question the tool answers rather than a file edit.
        self.scenario = scenario or {}
        # When the plan is built; quarters before it on day one are frozen.
        self.startTime = start_time or datetime.now()
        self.predictor = portal_predictor() if predictor == 'portal' else predictor
        self.write_outputs = write_outputs
        self.summary = None
        self.result = None
        self.case_name = None

    def _setting(self, key, default):
        # An explicit zero is a real answer, so None is the only fallback.
        value = self.scenario.get(key)
        return default if value is None else value

    def solve(self):
        start_clock = self.startTime.strftime('%I:%M %p')
        start_quarter = clock_quarter(start_clock)
        if len(self.buses) == 0:
            return "No buses selected", start_quarter
        if len(self.routes) == 0:
            return "No blocks selected", start_quarter

        cfg = load_config()
        num_chargers = self._setting('numChargers', len(self.chargers))
        if num_chargers < 1:
            return "No chargers selected", start_quarter

        eb_max = self._setting('ebMaxKwh', cfg['ebMaxKwh'])
        fleet = pd.DataFrame({
            'bus_id': [str(v) for v in self.buses.iloc[:, 0]],
            'battery_kwh': float(eb_max),
            'soc_pct': list(self.buses.iloc[:, 1]),
        })
        depot = Depot(chargers=num_chargers,
                      charger_kw=self._setting('chargerPower', cfg['chargerPower']),
                      grid_kw=self._setting('gridMaxPower', cfg['gridMaxPower']),
                      charger_efficiency=self._setting('chargerEff', cfg['chargerEff']))
        tariff = Tariff.vta_summer(
            self._setting('demandChargePerKw', cfg.get('demandChargePerKw', 0.0)),
            self.scenario.get('tariff'))
        config = Config(
            consumption_mode=self._setting('consumption_mode', CONSUMPTION_MODE),
            consumption_alpha=self._setting('consumption_alpha', CONSUMPTION_ALPHA),
            price_demand=bool(self._setting('price_demand', True)),
            start_time=start_clock,
            time_limit_s=TIME_LIMIT_SECONDS,
        )

        try:
            result = solve(fleet, _unique_block_ids(self.routes), depot, tariff, config,
                           predictor=self.predictor)
        except InputError as exc:
            # Said on the page like any other reason there is no schedule.
            return f"Input problems: {'; '.join(exc.problems)}", start_quarter
        self.result = result
        if result.summary is not None:
            # The portal's scenario table records the rate overrides it was given.
            result.summary['scenario']['tariff'] = dict(self.scenario.get('tariff') or {})
        self.summary = result.summary
        if result.solved and self.write_outputs:
            self._write_outputs()
        return result.status, result.start_quarter

    def results_row(self):
        """The one-line run record the results view shows under 'Input Details'."""
        result = self.result
        blocks = normalize_blocks(_unique_block_ids(self.routes))
        routes = pd.DataFrame({
            'block_id': blocks['block_id'],
            'block_startTime': blocks['start_q'],
            'block_endTime': blocks['end_q'],
            'Mileage': blocks['miles'],
        })
        return {
            'case_name': self.case_name,
            'numBuses': len(result.fleet),
            'ebMaxKwh': float(result.fleet['battery_kwh'].iloc[0]),
            'numChargers': result.summary['scenario']['chargers'],
            'chargerPower': result.summary['scenario']['charger_kw'],
            'routes': str(routes),
            'gridMaxPower': result.summary['scenario']['grid_kw'],
            'obj_val': result.objective,
            'sol_time': round(result.solve_seconds, 2),
            'date': datetime.now().strftime('%m/%d/%Y'),
        }

    def artifacts(self):
        """The tables show_results draws from, straight from the solve rather
        than re-read from disk."""
        if not self.result or not self.result.solved:
            return None
        return {
            'results_row': self.results_row(),
            # Column order of the files the portal has always written; row
            # order is the solver's (time-major), as before.
            'assignments': self.result.assignments[['bus', 'day', 'route', 'assignment']],
            'schedule': self.result.schedule[['bus', 'time', 'powerCB', 'gridPowToB', 'eB',
                                              'chargerUse']],
        }

    def _write_outputs(self):
        """The run log the portal has always kept, under chargeopt/outputs/."""
        self.case_name = f'chargeopt_{datetime.now().strftime("%m-%d-%Y_%H-%M-%S")}'
        os.makedirs(OUTPUTS, exist_ok=True)
        art = self.artifacts()
        art['schedule'].to_csv(os.path.join(OUTPUTS, f'{self.case_name}.csv'), index=False)
        art['assignments'].to_csv(
            os.path.join(OUTPUTS, f'assignments_{self.case_name}.csv'), index=False)

        log = os.path.join(OUTPUTS, 'results.csv')
        row = pd.DataFrame([self.results_row()])
        try:
            row = pd.concat([pd.read_csv(log), row], ignore_index=True)
        except FileNotFoundError:
            pass
        row.to_csv(log, index=False)
