import pytest

st = pytest.importorskip("streamlit")
import pandas as pd  # noqa: E402

from calls import chargepoint_mock, supabase_mock  # noqa: E402
from components.chargers import format_active_sessions  # noqa: E402

pytestmark = pytest.mark.usefixtures("frozen_clock")

# Columns supabase_soc() returns after its own post-processing.
SOC_COLUMNS = ['soc', 'vehicle', 'odometer', 'status', 'last_transmission', 'created_at']


def test_mock_soc_columns_match_supabase_soc():
    df = supabase_mock.mock_soc()
    assert list(df.columns) == SOC_COLUMNS
    assert sorted(df['vehicle']) == supabase_mock.COACHES
    assert df['vehicle'].map(type).eq(str).all()
    assert df['soc'].between(0, 100).all()
    assert set(df['status']) <= {'Driving', 'Idle'}


def test_mock_soc_feeds_make_transmission_hrs():
    from page_files.dashboard import make_transmission_hrs

    out = make_transmission_hrs(supabase_mock.mock_soc())
    assert {'last_seen', 'transmission_hrs'} <= set(out.columns)
    assert (out['transmission_hrs'] <= 1).all()  # frozen "now" vs minutes of jitter


def test_mock_blocks_active_has_columns_get_active_blocks_needs():
    df = supabase_mock.mock_blocks(active=True)
    needed = {'coach', 'id', 'block_id', 'block_startTime', 'block_endTime',
              'predictedArrival', 'created_at'}
    assert needed <= set(df.columns)
    assert len(df) == 4
    # get_active_blocks strips the offset and localizes; it must parse
    assert pd.to_datetime(df['predictedArrival']).notna().all()


def test_mock_blocks_history_has_same_columns_and_finished_blocks():
    active = supabase_mock.mock_blocks(active=True)
    hist = supabase_mock.mock_blocks(active=False)
    assert list(hist.columns) == list(active.columns)
    assert len(hist) > 0


def test_mock_location_columns():
    df = supabase_mock.mock_active_location()
    assert {'coach', 'lat', 'long', 'speed', 'created_at'} <= set(df.columns)
    assert len(df) == len(supabase_mock.COACHES)


def test_mock_soc_history_columns_and_single_vehicle():
    df = supabase_mock.mock_soc_history(vehicle='7501', days=2)
    assert set(df['vehicle']) == {'7501'}
    assert {'soc', 'vehicle', 'odometer', 'status', 'fault', 'last_transmission',
            'created_at'} <= set(df.columns)
    assert str(df['created_at'].dt.tz) == 'US/Pacific'
    assert supabase_mock.mock_soc_history(vehicle='nope') is None


@pytest.mark.parametrize("build", [
    supabase_mock.mock_soc,
    lambda: supabase_mock.mock_blocks(active=True),
    lambda: supabase_mock.mock_blocks(active=False),
    supabase_mock.mock_active_location,
    lambda: supabase_mock.mock_soc_history(days=1),
    chargepoint_mock.mock_stations,
    chargepoint_mock.mock_active_sessions,
    lambda: chargepoint_mock.mock_past_sessions('2026-11-20', '2026-11-25'),
])
def test_mocks_are_deterministic_across_two_calls(build):
    pd.testing.assert_frame_equal(build(), build())


def test_mock_active_sessions_columns_and_stations():
    df = chargepoint_mock.mock_active_sessions()
    assert len(df) == len(chargepoint_mock._STATION_SITES)
    assert {'stationName', 'Charging'} <= set(df.columns)
    assert df['Charging'].any()


def test_mock_active_sessions_pass_through_format_active_sessions():
    sessions = chargepoint_mock.mock_active_sessions()
    active = sessions[sessions['Charging'] == True]  # noqa: E712
    out = format_active_sessions(active)
    assert len(out) == len(active)
    assert (out['vehicle'] != 'Unknown').all()
    assert out['currentSOC'].between(0, 100).all()
    assert {'Idle', 'currentSOC', 'startTime'} <= set(out.columns)


def test_mock_stations_columns_match_chargepoint_stations():
    df = chargepoint_mock.mock_stations()
    assert list(df.columns) == ['stationName', 'Address', 'Status', 'networkStatus',
                                'Voltage', 'Current', 'Power', 'Geo.Lat', 'Geo.Long']


def test_charging_buses_are_never_out_on_a_block():
    out_on_block = set(supabase_mock.in_service())
    charging = set(chargepoint_mock._currently_charging().values())
    assert not out_on_block & charging
