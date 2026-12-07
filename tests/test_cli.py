import json
import shutil

import pandas as pd

from chargeopt.cli import main
from chargeopt.gtfs import blocks_from_gtfs


def test_cli_run_writes_schedule_and_summary(tmp_path):
    case = tmp_path / 'case'
    shutil.copytree('examples/demo', case)
    (case / 'config.yml').write_text('horizon_days: 1\ntime_limit_s: 60\n')
    out = tmp_path / 'out'
    assert main(['run', str(case), '--out', str(out)]) == 0
    summary = json.loads((out / 'summary.json').read_text())
    assert summary['solved'] and summary['summary']['covered'] == 5
    s = summary['summary']
    assert s['optimized']['monthly'] <= s['baseline']['monthly']
    assignments = pd.read_csv(out / 'assignments.csv', dtype=str)
    assert assignments['bus_id'].notna().all() and len(assignments) == 5
    schedule = pd.read_csv(out / 'schedule.csv')
    assert len(schedule) == 6 * 96


def test_cli_bad_input_exits_2(tmp_path, capsys):
    shutil.copytree('examples/demo', tmp_path / 'case')
    (tmp_path / 'case' / 'depot.yml').write_text('chargers: 0\ncharger_kw: 49\ngrid_kw: 1\n')
    assert main(['validate', str(tmp_path / 'case')]) == 2
    assert 'chargers must be at least 1' in capsys.readouterr().err


def _feed(folder, services=('WK',)):
    folder.mkdir()
    (folder / 'trips.txt').write_text(
        'route_id,service_id,trip_id,block_id,shape_id\n'
        + ''.join(f'r,{s},t1{s},B1,s1\nr,{s},t2{s},B1,s1\nr,{s},t3{s},B2,\n' for s in services))
    rows = ['trip_id,arrival_time,departure_time,stop_id,stop_sequence']
    for s in services:
        rows += [f't1{s},06:00:00,06:00:00,a,1', f't1{s},07:00:00,07:00:00,b,2',
                 f't2{s},07:30:00,07:30:00,b,1', f't2{s},08:40:00,08:40:00,a,2',
                 f't3{s},23:30:00,23:30:00,a,1', f't3{s},24:45:00,24:45:00,b,2']
    (folder / 'stop_times.txt').write_text('\n'.join(rows) + '\n')
    # One degree of latitude is ~69.1 miles.
    (folder / 'shapes.txt').write_text(
        'shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence\n'
        's1,37.0,-122.0,1\ns1,37.1,-122.0,2\n')
    (folder / 'stops.txt').write_text('stop_id,stop_lat,stop_lon\na,37.0,-122.0\nb,37.2,-122.0\n')
    return folder


def test_gtfs_blocks(tmp_path):
    blocks = blocks_from_gtfs(_feed(tmp_path / 'feed'), deadhead_miles=2).set_index('block_id')
    assert blocks.loc['B1', ['start', 'end', 'trips']].tolist() == ['06:00', '08:40', 2]
    assert abs(blocks.loc['B1', 'miles'] - (2 * 6.91 + 2)) < 0.1
    # Past-midnight times wrap; trips without a shape are measured stop to stop.
    assert blocks.loc['B2', ['start', 'end']].tolist() == ['23:30', '00:45']
    assert abs(blocks.loc['B2', 'miles'] - (13.82 + 2)) < 0.1


def test_gtfs_needs_service_choice(tmp_path, capsys):
    feed = _feed(tmp_path / 'feed', services=('WK', 'SA'))
    assert main(['gtfs-blocks', str(feed), '--out', str(tmp_path / 'b.csv')]) == 2
    assert 'several service_ids' in capsys.readouterr().err
    assert main(['gtfs-blocks', str(feed), '--service-id', 'SA',
                 '--out', str(tmp_path / 'b.csv')]) == 0
    assert len(pd.read_csv(tmp_path / 'b.csv')) == 2
