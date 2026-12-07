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
