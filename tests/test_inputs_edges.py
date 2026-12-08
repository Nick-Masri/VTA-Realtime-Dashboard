"""Edge cases for chargeopt.inputs (P2-8)."""

import pandas as pd
import pytest

from chargeopt import Config, Tariff
from chargeopt.inputs import (VTA_SUMMER, InputError, clock_minutes, clock_quarter,
                              quarter_clock)


def test_quarter_clock_wraps_past_a_day_and_pads():
    assert quarter_clock(0) == '00:00'
    assert quarter_clock(95) == '23:45'
    assert quarter_clock(96) == '00:00'
    assert quarter_clock(97) == '00:15'
    assert quarter_clock(45) == '11:15'


def test_quarter_clock_round_trips_clock_quarter():
    for q in range(96):
        assert clock_quarter(quarter_clock(q)) == q


def test_clock_minutes_accepts_timestamp_and_ignores_date_and_seconds():
    assert clock_minutes(pd.Timestamp('2026-01-05 17:30:45')) == 17 * 60 + 30
    assert clock_minutes(pd.Timestamp('2026-01-05 00:00')) == 0


def test_clock_minutes_gtfs_overflow_and_12_hour_forms():
    assert clock_minutes('25:10:00') == 70
    assert clock_minutes('24:00') == 0
    assert clock_minutes('12:00 AM') == 0
    assert clock_minutes('12:30 pm') == 12 * 60 + 30
    assert clock_minutes('5:45 PM') == 17 * 60 + 45


@pytest.mark.parametrize('bad', ['13:00 PM', '0:30 AM', '10:60', 'noon', '', '1730'])
def test_clock_minutes_rejects_malformed(bad):
    with pytest.raises(ValueError):
        clock_minutes(bad)


def test_clock_quarter_rounds_up():
    assert clock_quarter('05:50') == 24
    assert clock_quarter('06:00') == 24
    assert clock_quarter('06:01') == 25
    assert clock_quarter('23:50') == 96  # rounds to the next day's boundary


def test_tariff_quarter_hourly_must_have_96_prices():
    ok = Tariff.from_dict({'quarter_hourly': [0.2] * 96, 'demand_charge_per_kw': 5})
    assert len(ok.prices) == 96 and ok.demand_charge_per_kw == 5
    with pytest.raises(InputError, match='need 96 quarter-hour prices, got 95'):
        Tariff.from_dict({'quarter_hourly': [0.2] * 95})


def test_tariff_negative_or_missing_price_is_an_error():
    with pytest.raises(InputError, match='non-negative'):
        Tariff.from_dict({'quarter_hourly': [0.2] * 95 + [-0.01]})
    with pytest.raises(InputError, match='non-negative'):
        Tariff.from_dict({'quarter_hourly': [0.2] * 95 + [None]})
    with pytest.raises(InputError, match='non-negative'):
        Tariff.from_dict({'quarter_hourly': [0.2] * 95 + [float('nan')]})


def test_tariff_negative_demand_charge_is_an_error():
    with pytest.raises(InputError, match='must not be negative'):
        Tariff.from_dict({'hourly': [0.2] * 24, 'demand_charge_per_kw': -1})


def test_tariff_hourly_needs_24_and_expands_to_quarters():
    with pytest.raises(InputError, match='hourly needs 24'):
        Tariff.from_dict({'hourly': [0.1] * 23})
    t = Tariff.from_dict({'hourly': list(range(24))})
    assert t.prices[:8] == [0, 0, 0, 0, 1, 1, 1, 1] and t.prices[95] == 23


def test_tariff_needs_a_price_source_and_a_default_for_gaps():
    with pytest.raises(InputError, match="give one of"):
        Tariff.from_dict({})
    with pytest.raises(InputError, match='no price from 00:00'):
        Tariff.from_dict({'periods': [{'start': '06:00', 'end': '07:00', 'price': 0.3}]})


def test_tariff_period_wrapping_midnight_and_first_match_wins():
    t = Tariff.from_dict({'periods': [{'start': '22:00', 'end': '06:00', 'price': 0.1},
                                      {'start': '05:00', 'end': '08:00', 'price': 0.9}],
                          'default_price': 0.5})
    assert t.prices[23 * 4] == 0.1 and t.prices[0] == 0.1
    assert t.prices[5 * 4] == 0.1  # inside the first (wrapping) period; first match wins
    assert t.prices[6 * 4] == 0.9 and t.prices[8 * 4] == 0.5


def test_tariff_period_missing_fields_reports_each():
    with pytest.raises(InputError) as err:
        Tariff.from_dict({'periods': [{'start': '06:00'}, {'end': '07:00'}],
                          'default_price': 0.1})
    assert len(err.value.problems) == 2


def test_vta_summer_none_rate_keeps_the_default():
    base = Tariff.vta_summer()
    kept = Tariff.vta_summer(rates={'peak': None})
    assert kept.prices == base.prices
    assert base.prices[13 * 4] == VTA_SUMMER['peak']
    assert base.prices[3 * 4] == VTA_SUMMER['offpeak']
    assert base.prices[10 * 4] == VTA_SUMMER['partial']


def test_vta_summer_override_applies_only_to_its_period():
    base = Tariff.vta_summer()
    t = Tariff.vta_summer(demand_charge_per_kw=0, rates={'peak': 1.0, 'offpeak': None})
    assert t.demand_charge_per_kw == 0
    assert t.prices[13 * 4] == 1.0
    assert t.prices[3 * 4] == base.prices[3 * 4]


def test_vta_summer_zero_peak_is_an_override_not_a_skip():
    # None means "not given"; 0 is a real answer.
    assert Tariff.vta_summer(rates={'peak': 0}).prices[13 * 4] == 0.0


def test_config_rejects_bad_modes_and_fractions():
    with pytest.raises(InputError, match='end_soc_mode'):
        Config(end_soc_mode='x')
    with pytest.raises(InputError, match='consumption_mode'):
        Config(consumption_mode='magic')
    with pytest.raises(InputError, match='reserve_fraction'):
        Config(reserve_fraction=1)
    with pytest.raises(InputError, match='reserve_fraction'):
        Config(reserve_fraction=-0.1)
    Config(reserve_fraction=0)  # zero is allowed


def test_config_other_validation_collects_all_problems():
    with pytest.raises(InputError) as err:
        Config(kwh_per_mile=0, horizon_days=0, day_start='25:99', start_time='soon')
    assert len(err.value.problems) == 4


def test_config_unparseable_field_value_and_unknown_key():
    with pytest.raises(InputError, match='start_time'):
        Config.from_dict({'start_time': 'tomorrow-ish'})
    with pytest.raises(InputError, match='unknown setting.*bogus'):
        Config.from_dict({'bogus': 1})
    assert Config.from_dict(None).horizon_days == 3
