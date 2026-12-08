"""Command line: chargeopt run | validate | gtfs-blocks.

    uv run chargeopt validate examples/demo
    uv run chargeopt run examples/demo --out results/
    uv run chargeopt gtfs-blocks path/to/gtfs --service-id WKDY --out blocks.csv

Exit status: 0 solved, 1 no schedule found, 2 bad input.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys

import yaml

from chargeopt.inputs import InputError, load_case


def _load(folder, args):
    case = load_case(folder)
    overrides = {}
    if getattr(args, 'time_limit', None):
        overrides['time_limit_s'] = args.time_limit
    if getattr(args, 'start_time', None):
        overrides['start_time'] = args.start_time
    if overrides:
        # replace() re-runs Config validation, so a bad flag is an InputError
        # (exit 2) like a bad config.yml, not a traceback.
        case.config = dataclasses.replace(case.config, **overrides)
    return case


def _predictor(args, case):
    if not args.model:
        if case.config.consumption_mode != 'fixed':
            print(f"note: consumption_mode is '{case.config.consumption_mode}' but no "
                  f"--model was given; planning on the flat kWh/mile rate", file=sys.stderr)
        return None
    if not args.weather:
        raise InputError(["--model needs --weather (a YAML of the day's weather)"])
    from chargeopt.mapie import MapiePredictor
    with open(args.weather) as handle:
        weather = yaml.safe_load(handle)
    return MapiePredictor(args.model, weather)


def cmd_validate(args):
    case = _load(args.case, args)
    print(f"ok: {len(case.fleet)} buses, {len(case.blocks)} blocks, "
          f"{case.depot.chargers} x {case.depot.charger_kw:g} kW chargers, "
          f"grid {case.depot.grid_kw:g} kW, demand ${case.tariff.demand_charge_per_kw:g}/kW")
    return 0


def cmd_run(args):
    from chargeopt.solver import solve

    case = _load(args.case, args)
    predictor = _predictor(args, case)
    print(f"solving {len(case.fleet)} buses x {len(case.blocks)} blocks over "
          f"{case.config.horizon_days} days (limit {case.config.time_limit_s:g}s) ...",
          file=sys.stderr)
    result = solve(case.fleet, case.blocks, case.depot, case.tariff, case.config,
                   predictor=predictor)

    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, 'summary.json'), 'w') as handle:
        json.dump({
            'status': result.status,
            'solved': result.solved,
            'partial': result.partial,
            'start_quarter': result.start_quarter,
            'solve_seconds': round(result.solve_seconds, 2),
            'objective': result.objective,
            'summary': result.summary,
        }, handle, indent=2)
    print(result.status)
    if not result.solved:
        return 1

    result.schedule_table().to_csv(os.path.join(args.out, 'schedule.csv'), index=False)
    result.assignment_table().to_csv(os.path.join(args.out, 'assignments.csv'), index=False)
    s = result.summary
    print(f"monthly bill   ${s['optimized']['monthly']:>12,.0f}  "
          f"(charge-on-arrival ${s['baseline']['monthly']:,.0f})")
    print(f"monthly saving ${s['monthly_saving']:>12,.0f}  ({s['monthly_saving_pct']:.0f}%)")
    print(f"peak demand    {s['optimized']['peak_kw']:>10,.0f} kW  "
          f"(charge-on-arrival {s['baseline']['peak_kw']:,.0f} kW)")
    print(f"energy basis   {s['consumption']}")
    print(f"wrote {args.out}/schedule.csv, assignments.csv, summary.json")
    return 0


def cmd_gtfs_blocks(args):
    from chargeopt.gtfs import blocks_from_gtfs

    blocks = blocks_from_gtfs(args.feed, args.service_id, args.deadhead_miles)
    blocks.to_csv(args.out, index=False)
    print(f"wrote {len(blocks)} blocks to {args.out} "
          f"({blocks['miles'].sum():,.0f} revenue miles; deadhead "
          f"{'not ' if not args.deadhead_miles else ''}included)")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog='chargeopt', description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)

    run = sub.add_parser('run', help='solve a case folder and write the schedule')
    run.add_argument('case', help='folder with buses.csv, blocks.csv, depot.yml, tariff.yml')
    run.add_argument('--out', default='results', help='output folder (default: results)')
    run.add_argument('--time-limit', type=float, help='seconds for the whole solve')
    run.add_argument('--start-time', help='HH:MM the plan is built at (freezes earlier '
                                          'quarters of day one)')
    run.add_argument('--model', help='MAPIE model pickle, for consumption_mode '
                                     'point/interval (needs the mapie extra)')
    run.add_argument('--weather', help="YAML of the day's weather, for --model")
    run.set_defaults(func=cmd_run)

    validate = sub.add_parser('validate', help='check a case folder without solving')
    validate.add_argument('case')
    validate.set_defaults(func=cmd_validate)

    gtfs = sub.add_parser('gtfs-blocks', help='write blocks.csv from a GTFS feed')
    gtfs.add_argument('feed', help='unzipped GTFS folder')
    gtfs.add_argument('--service-id', help='which service day (required if several)')
    gtfs.add_argument('--deadhead-miles', type=float, default=0.0,
                      help='miles to add to every block for pull-out/pull-in')
    gtfs.add_argument('--out', default='blocks.csv')
    gtfs.set_defaults(func=cmd_gtfs_blocks)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except InputError as exc:
        print(f"input problems:\n{exc}", file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
