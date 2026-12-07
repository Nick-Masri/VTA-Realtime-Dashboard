"""The portal's ChargeOpt surface still works on top of solve()."""
from datetime import datetime

from chargeopt import demo
from chargeopt.optimization import ChargeOpt, is_solved


def test_demo_cache_still_loads():
    for spec in demo.available():
        bundle = demo.load(spec['slug'])
        assert bundle is not None and is_solved(bundle['results'])
        assert list(bundle['artifacts']['schedule'].columns) == [
            'bus', 'time', 'powerCB', 'gridPowToB', 'eB', 'chargerUse']


def test_chargeopt_adapter_on_demo_fleet():
    buses, blocks, chargers = demo.fleet()
    opt = ChargeOpt(buses, blocks, chargers, scenario={'consumption_mode': 'fixed'},
                    start_time=datetime(2026, 9, 22, 21, 5), predictor=None,
                    write_outputs=False)
    status, start = opt.solve()
    assert is_solved(status) and start == 85
    assert opt.summary['covered'] == opt.summary['asked'] == 10
    art = opt.artifacts()
    assert list(art['assignments'].columns) == ['bus', 'day', 'route', 'assignment']
    assert art['results_row']['ebMaxKwh'] == 440
    # The caller's frames are not rewritten in place any more.
    assert blocks['block_startTime'].iloc[0] == '05:45 AM'


def test_repeated_block_ids_from_the_live_feed_are_kept_apart():
    buses, blocks, chargers = demo.fleet()
    blocks = blocks.iloc[[0, 0, 1]].reset_index(drop=True)
    blocks.loc[1, ['block_startTime', 'block_endTime']] = ['03:30 PM', '06:00 PM']
    blocks.loc[[0, 1], 'Mileage'] = [40.0, 40.0]
    opt = ChargeOpt(buses, blocks, chargers, scenario={'consumption_mode': 'fixed'},
                    start_time=datetime(2026, 9, 22, 0, 0), predictor=None,
                    write_outputs=False)
    status, _ = opt.solve()
    assert is_solved(status), status
    assert opt.summary['asked'] == 9


def test_bad_input_becomes_a_status_not_an_exception():
    buses, blocks, chargers = demo.fleet()
    blocks.loc[0, 'Mileage'] = -1
    opt = ChargeOpt(buses, blocks, chargers, predictor=None, write_outputs=False)
    status, _ = opt.solve()
    assert not is_solved(status) and 'miles must be positive' in status


def test_one_charge_screen_matches_the_solver():
    from chargeopt.optimization import one_charge_blocks
    # 440 kWh with a 20% reserve leaves 352 kWh: 140.8 mi at 2.5 kWh/mi.
    mask = one_charge_blocks(['7501', '7502'], [100, 140, 141, 163],
                             scenario={'consumption_mode': 'fixed'}, predictor=None)
    assert mask == [True, True, False, False]
