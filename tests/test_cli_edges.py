"""CLI edge cases (P1-8)."""

import json
import shutil

import pytest

from chargeopt.cli import main


@pytest.fixture
def case(tmp_path):
    folder = tmp_path / 'case'
    shutil.copytree('examples/demo', folder)
    (folder / 'config.yml').write_text('horizon_days: 1\ntime_limit_s: 60\n')
    return folder


def test_model_without_weather_exits_2_with_a_message(case, tmp_path, capsys):
    code = main(['run', str(case), '--out', str(tmp_path / 'out'), '--model', 'm.sav'])
    assert code == 2
    assert '--model needs --weather' in capsys.readouterr().err
    assert not (tmp_path / 'out').exists()


def test_validate_prints_the_one_line_summary(case, capsys):
    assert main(['validate', str(case)]) == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith('ok: ') and out.count('\n') == 0
    assert ' buses, ' in out and ' blocks, ' in out and 'kW chargers, grid ' in out
    assert 'demand $' in out and out.endswith('/kW')


def test_validate_reports_every_problem_together(case, capsys):
    (case / 'depot.yml').write_text('chargers: 0\ncharger_kw: -1\ngrid_kw: 100\n')
    (case / 'config.yml').write_text('end_soc_mode: nope\n')
    assert main(['validate', str(case)]) == 2
    err = capsys.readouterr().err
    assert 'chargers must be at least 1' in err and 'charger_kw must be positive' in err
    assert 'end_soc_mode' in err


def test_missing_case_files_exit_2(tmp_path, capsys):
    (tmp_path / 'empty').mkdir()
    assert main(['validate', str(tmp_path / 'empty')]) == 2
    assert 'missing buses.csv' in capsys.readouterr().err


def test_start_time_reaches_the_config_without_solving(case):
    from chargeopt.cli import _load, build_parser
    args = build_parser().parse_args(['run', str(case), '--start-time', '10:00',
                                      '--time-limit', '12'])
    loaded = _load(args.case, args)
    assert loaded.config.start_time == '10:00' and loaded.config.time_limit_s == 12


@pytest.mark.xfail(strict=True, raises=ValueError,
                   reason="cli._load assigns --start-time after Config validation, so a bad "
                          "value escapes as a ValueError traceback instead of exit 2")
def test_bad_start_time_exits_2(case, tmp_path, capsys):
    assert main(['run', str(case), '--out', str(tmp_path / 'o'),
                 '--start-time', '25:99']) == 2
    assert 'start_time' in capsys.readouterr().err


def test_consumption_mode_without_model_notes_it_on_stderr(case, tmp_path, capsys):
    from chargeopt.cli import _predictor, build_parser
    (case / 'config.yml').write_text('consumption_mode: interval\nhorizon_days: 1\n')
    from chargeopt.inputs import load_case
    args = build_parser().parse_args(['run', str(case)])
    assert _predictor(args, load_case(case)) is None
    assert "consumption_mode is 'interval' but no --model" in capsys.readouterr().err


def test_gtfs_blocks_command_writes_csv_and_reports(tmp_path, capsys):
    from tests.test_gtfs_edges import TWO_STOPS, feed
    f = feed(tmp_path / 'f', 'route_id,service_id,trip_id,block_id\nr,WK,t1,B1\n', TWO_STOPS)
    out = tmp_path / 'blocks.csv'
    assert main(['gtfs-blocks', str(f), '--out', str(out), '--deadhead-miles', '2']) == 0
    assert 'wrote 1 blocks' in capsys.readouterr().out
    assert out.read_text().splitlines()[0] == 'block_id,start,end,miles,trips'
    assert main(['gtfs-blocks', str(tmp_path / 'nope'), '--out', str(out)]) == 2


def test_run_with_start_time_writes_summary_json_with_its_keys(case, tmp_path):
    out = tmp_path / 'out'
    assert main(['run', str(case), '--out', str(out), '--start-time', '10:00',
                 '--time-limit', '30']) in (0, 1)
    summary = json.loads((out / 'summary.json').read_text())
    assert set(summary) == {'status', 'solved', 'partial', 'start_quarter',
                            'solve_seconds', 'objective', 'summary'}
    assert summary['start_quarter'] == 40
