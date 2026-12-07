import pandas as pd
import pytest

from chargeopt import Config, Depot, InputError, Tariff, load_case
from chargeopt.inputs import clock_minutes, clock_quarter, normalize_blocks, normalize_fleet


@pytest.mark.parametrize('text, minutes', [
    ('05:45', 345), ('17:30', 1050), ('05:45 PM', 1065), ('12:00 AM', 0),
    ('12:15 PM', 735), ('25:10:00', 70), ('6:05', 365),
])
def test_clock_formats(text, minutes):
    assert clock_minutes(text) == minutes


def test_quarter_rounds_up_like_the_original():
    assert clock_quarter('05:45') == 23
    assert clock_quarter('05:46') == 24


@pytest.mark.parametrize('bad', ['5pm', '24:61', '13:00 PM', ''])
def test_bad_clock_rejected(bad):
    with pytest.raises(ValueError):
        clock_minutes(bad)


def test_fleet_accepts_portal_columns():
    df = normalize_fleet(pd.DataFrame({'vehicle': ['7501'], 'soc': ['82%']}),
                         default_battery_kwh=440)
    assert df.loc[0, 'soc_pct'] == 82 and df.loc[0, 'battery_kwh'] == 440


def test_fleet_reports_every_problem_at_once():
    bad = pd.DataFrame({'bus_id': ['1', '1', '2'], 'battery_kwh': [400, -5, 'x'],
                        'soc_pct': [120, 50, 'lots']})
    with pytest.raises(InputError) as err:
        normalize_fleet(bad)
    text = str(err.value)
    for fragment in ('outside 0-100', 'must be positive', "'x' is not a number",
                     "'lots' is not a number", 'duplicate bus_id 1'):
        assert fragment in text


def test_fleet_missing_columns():
    with pytest.raises(InputError, match="missing column 'battery_kwh'"):
        normalize_fleet(pd.DataFrame({'bus_id': ['1'], 'soc_pct': [50]}))


def test_blocks_validation():
    bad = pd.DataFrame({'block_id': ['x', 'x'], 'start': ['06:01', 'soon'],
                        'end': ['06:10', '09:00'], 'miles': [10, 0]})
    with pytest.raises(InputError) as err:
        normalize_blocks(bad)
    text = str(err.value)
    assert 'same quarter-hour' in text
    assert 'not a clock time' in text
    assert 'miles must be positive' in text
    assert 'duplicate block_id x' in text


def test_blocks_accept_portal_columns():
    df = normalize_blocks(pd.DataFrame({'block_id': ['22-04'],
                                        'block_startTime': ['05:45 AM'],
                                        'block_endTime': ['01:45 PM'], 'Mileage': [96]}))
    assert df.loc[0, ['start', 'end', 'start_q', 'end_q']].tolist() == ['05:45', '13:45', 23, 55]


def test_depot_validation():
    with pytest.raises(InputError) as err:
        Depot(chargers=2.5, charger_kw=0, grid_kw='lots', charger_efficiency=1.5)
    text = str(err.value)
    assert 'whole number' in text and 'charger_kw must be positive' in text
    assert 'grid_kw' in text and 'charger_efficiency' in text


def test_tariff_periods_hourly_and_gaps():
    t = Tariff.from_dict({'periods': [{'start': '22:00', 'end': '06:00', 'price': 0.1}],
                          'default_price': 0.3})
    assert t.prices[0] == 0.1 and t.prices[23] == 0.1 and t.prices[24] == 0.3
    assert t.prices[88] == 0.1 and t.prices[87] == 0.3
    hourly = Tariff.from_dict({'hourly': list(range(24))})
    assert hourly.prices[4 * 13 + 2] == 13
    with pytest.raises(InputError, match='no price from 00:00'):
        Tariff.from_dict({'periods': [{'start': '12:00', 'end': '18:00', 'price': 1}]})
    with pytest.raises(InputError, match='hourly needs 24'):
        Tariff.from_dict({'hourly': [1, 2]})


def test_vta_tariff_matches_original_windows():
    p = Tariff.vta_summer().prices
    # 08:15-08:30 off-peak, 08:30 partial, 12:00 peak, 17:45 peak, 18:00 partial,
    # 21:15 partial, 21:30 off-peak - the original's boundaries.
    assert [p[33], p[34], p[48], p[71], p[72], p[85], p[86]] == [
        0.22161, 0.29319, 0.59002, 0.59002, 0.29319, 0.29319, 0.22161]


def test_config_rejects_unknown_and_bad_values():
    with pytest.raises(InputError, match='unknown setting'):
        Config.from_dict({'timelimit': 5})
    with pytest.raises(InputError, match='consumption_mode'):
        Config(consumption_mode='magic')


def test_load_case_lists_missing_files(tmp_path):
    with pytest.raises(InputError) as err:
        load_case(tmp_path)
    assert len(err.value.problems) == 4


def test_examples_load():
    case = load_case('examples/demo')
    assert len(case.fleet) == 6 and len(case.blocks) == 5
    assert case.tariff.prices == Tariff.vta_summer().prices
    load_case('examples/templates')
