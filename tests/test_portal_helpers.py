from helper import convert_block_time


def test_three_digit_block_times_are_not_read_as_hours_10_to_12():
    got = [convert_block_time(t).strftime('%H:%M')
           for t in ['118P', '104P', '100X', '109X', '1231X', '459P', '1215X']]
    assert got == ['13:18', '13:04', '01:00', '01:09', '00:31', '16:59', '00:15']
