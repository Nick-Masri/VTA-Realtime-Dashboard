"""Edge cases for chargeopt.gtfs.blocks_from_gtfs (P2-7)."""

import pytest

from chargeopt.gtfs import blocks_from_gtfs
from chargeopt.inputs import InputError


def feed(folder, trips, stop_times, stops='stop_id,stop_lat,stop_lon\na,37.0,-122.0\nb,37.2,-122.0\n',
         shapes=None):
    folder.mkdir()
    (folder / 'trips.txt').write_text(trips)
    (folder / 'stop_times.txt').write_text(
        'trip_id,arrival_time,departure_time,stop_id,stop_sequence\n' + stop_times)
    if stops is not None:
        (folder / 'stops.txt').write_text(stops)
    if shapes is not None:
        (folder / 'shapes.txt').write_text(shapes)
    return folder


TWO_STOPS = 't1,06:00:00,06:00:00,a,1\nt1,07:00:00,07:00:00,b,2\n'


def test_missing_trips_or_stop_times_is_an_input_error(tmp_path):
    (tmp_path / 'f').mkdir()
    with pytest.raises(InputError, match='needs trips.txt and stop_times.txt'):
        blocks_from_gtfs(tmp_path / 'f')


def test_no_block_id_column_is_an_error(tmp_path):
    f = feed(tmp_path / 'f', 'route_id,service_id,trip_id\nr,WK,t1\n', TWO_STOPS)
    with pytest.raises(InputError, match='no block_id'):
        blocks_from_gtfs(f)


def test_block_id_column_present_but_all_empty_is_an_error(tmp_path):
    f = feed(tmp_path / 'f', 'route_id,service_id,trip_id,block_id\nr,WK,t1,\n', TWO_STOPS)
    with pytest.raises(InputError, match='no block_id'):
        blocks_from_gtfs(f)


def test_block_of_24_hours_or_more_is_an_error(tmp_path):
    f = feed(tmp_path / 'f', 'route_id,service_id,trip_id,block_id\nr,WK,t1,B1\n',
             't1,05:00:00,05:00:00,a,1\nt1,29:00:00,29:00:00,b,2\n')
    with pytest.raises(InputError, match='block B1 runs 24 hours or more'):
        blocks_from_gtfs(f)


def test_block_just_under_24_hours_wraps_instead(tmp_path):
    f = feed(tmp_path / 'f', 'route_id,service_id,trip_id,block_id\nr,WK,t1,B1\n',
             't1,05:00:00,05:00:00,a,1\nt1,28:59:00,28:59:00,b,2\n')
    row = blocks_from_gtfs(f).iloc[0]
    assert (row['start'], row['end']) == ('05:00', '04:59')


def test_untimed_intermediate_stops_are_ignored(tmp_path):
    f = feed(tmp_path / 'f', 'route_id,service_id,trip_id,block_id\nr,WK,t1,B1\n',
             't1,06:00:00,06:00:00,a,1\nt1,,,m,2\nt1,07:15:00,07:15:00,b,3\n',
             stops='stop_id,stop_lat,stop_lon\na,37.0,-122.0\nm,37.1,-122.0\nb,37.2,-122.0\n')
    row = blocks_from_gtfs(f).iloc[0]
    assert (row['start'], row['end'], row['trips']) == ('06:00', '07:15', 1)
    assert row['miles'] == pytest.approx(13.82, abs=0.1)


def test_arrival_only_and_departure_only_end_stops(tmp_path):
    f = feed(tmp_path / 'f', 'route_id,service_id,trip_id,block_id\nr,WK,t1,B1\n',
             't1,,06:10:00,a,1\nt1,07:20:00,,b,2\n')
    row = blocks_from_gtfs(f).iloc[0]
    assert (row['start'], row['end']) == ('06:10', '07:20')


def test_trip_without_shape_and_no_stops_txt_is_an_error(tmp_path):
    f = feed(tmp_path / 'f', 'route_id,service_id,trip_id,block_id,shape_id\nr,WK,t1,B1,\n',
             TWO_STOPS, stops=None)
    with pytest.raises(InputError, match='need stops.txt'):
        blocks_from_gtfs(f)


def test_stops_txt_is_not_needed_when_every_trip_has_a_shape(tmp_path):
    f = feed(tmp_path / 'f', 'route_id,service_id,trip_id,block_id,shape_id\nr,WK,t1,B1,s1\n',
             TWO_STOPS, stops=None,
             shapes='shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence\n'
                    's1,37.0,-122.0,1\ns1,37.1,-122.0,2\n')
    assert blocks_from_gtfs(f).iloc[0]['miles'] == pytest.approx(6.91, abs=0.05)


def test_several_services_need_a_choice(tmp_path):
    f = feed(tmp_path / 'f', 'route_id,service_id,trip_id,block_id\nr,WK,t1,B1\nr,SA,t2,B2\n',
             TWO_STOPS + 't2,08:00:00,08:00:00,a,1\nt2,09:00:00,09:00:00,b,2\n')
    with pytest.raises(InputError, match='several service_ids'):
        blocks_from_gtfs(f)
    assert blocks_from_gtfs(f, service_id='SA')['block_id'].tolist() == ['B2']


def test_unknown_service_id_is_an_error(tmp_path):
    f = feed(tmp_path / 'f', 'route_id,service_id,trip_id,block_id\nr,WK,t1,B1\n', TWO_STOPS)
    with pytest.raises(InputError, match='no blocked trips on service_id NOPE'):
        blocks_from_gtfs(f, service_id='NOPE')


def test_trips_without_a_block_are_dropped_and_deadhead_is_added(tmp_path):
    f = feed(tmp_path / 'f', 'route_id,service_id,trip_id,block_id\nr,WK,t1,B1\nr,WK,t9,\n',
             TWO_STOPS + 't9,09:00:00,09:00:00,a,1\nt9,09:30:00,09:30:00,b,2\n')
    out = blocks_from_gtfs(f, deadhead_miles=3)
    assert out['block_id'].tolist() == ['B1']
    assert out['miles'].iloc[0] == pytest.approx(13.82 + 3, abs=0.1)


def test_blocks_come_back_sorted_by_start(tmp_path):
    f = feed(tmp_path / 'f', 'route_id,service_id,trip_id,block_id\nr,WK,t1,B1\nr,WK,t2,B2\n',
             't1,09:00:00,09:00:00,a,1\nt1,10:00:00,10:00:00,b,2\n'
             't2,06:00:00,06:00:00,a,1\nt2,07:00:00,07:00:00,b,2\n')
    assert blocks_from_gtfs(f)['block_id'].tolist() == ['B2', 'B1']
