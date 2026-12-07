import pytest

from helper import convert_block_time


def test_three_digit_block_times_are_not_read_as_hours_10_to_12():
    got = [convert_block_time(t).strftime('%H:%M')
           for t in ['118P', '104P', '100X', '109X', '1231X', '459P', '1215X']]
    assert got == ['13:18', '13:04', '01:00', '01:09', '00:31', '16:59', '00:15']


def test_convert_block_time_rejects_malformed_values():
    for bad in ['nan', None, 1215, '1215', '1360P', '0P', '1300A', 'xyzP']:
        assert convert_block_time(bad) is None, bad


def test_convert_block_time_noon_and_midnight_edges():
    # X = after midnight (AM); 12 AM is hour 0, 12 PM is hour 12.
    assert convert_block_time('1200X').strftime('%H:%M') == '00:00'
    assert convert_block_time('1200P').strftime('%H:%M') == '12:00'
    assert convert_block_time('1159P').strftime('%H:%M') == '23:59'


@pytest.mark.xfail(strict=True, raises=IndexError,
                   reason="convert_block_time('') raises IndexError instead of returning None "
                          "(time_str[-1] on an empty string)")
def test_convert_block_time_empty_string_is_invalid_not_a_crash():
    assert convert_block_time('') is None
