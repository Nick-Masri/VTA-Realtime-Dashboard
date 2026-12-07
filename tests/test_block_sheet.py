"""The real block sheet, swept through the portal's time parsing and the
chargeopt block validator (P0-1, P0-11)."""

import pandas as pd
import pytest

from chargeopt.inputs import normalize_blocks
from chargeopt.optimization import _unique_block_ids
from helper import convert_block_time

CSV = 'data_files/block_miles.csv'


@pytest.fixture(scope='module')
def sheet():
    return pd.read_csv(CSV, header=1, delimiter=';')


def _hours(start, end):
    """Duration in hours, wrapped past midnight as the optimizer does."""
    return ((end - start).total_seconds() / 3600) % 24


def opt_form_blocks(sheet):
    """The block frame components/optimization.py builds, step for step."""
    df = sheet[['BLOCK', 'TOTAL MILES', 'PULL OUT', 'PULL IN']]
    df = df[df['TOTAL MILES'] > 0].loc[50:79]
    blocks = df.copy()
    blocks['Select'] = False
    blocks.columns = ['block_id', 'Mileage', 'block_startTime', 'block_endTime', 'Select']
    blocks['block_id'] = blocks['block_id'].astype(str)
    blocks['id'] = blocks['block_id'].str[:2]
    blocks['block_startTime'] = blocks['block_startTime'].apply(convert_block_time)
    blocks['block_endTime'] = blocks['block_endTime'].apply(convert_block_time)
    blocks = blocks.sort_values('Mileage', ascending=True)
    return blocks, blocks.dropna(axis=1)


def test_every_pull_out_and_pull_in_parses(sheet):
    bad = [(i, col, sheet.at[i, col]) for i in sheet.index for col in ('PULL OUT', 'PULL IN')
           if convert_block_time(sheet.at[i, col]) is None]
    assert not bad, f'unparseable times: {bad}'


def test_every_duration_wraps_to_a_plausible_length(sheet):
    # The 118P bug read 1:18 PM as 11:08 PM, giving blocks of about 24 h.
    too_long = []
    for i, row in sheet.iterrows():
        h = _hours(convert_block_time(row['PULL OUT']), convert_block_time(row['PULL IN']))
        assert 0 <= h < 24
        if h >= 20:
            too_long.append((i, row['BLOCK'], row['PULL OUT'], row['PULL IN'], round(h, 1)))
    assert not too_long, f'implausibly long blocks: {too_long}'


def test_form_frame_keeps_every_column_and_row():
    sheet = pd.read_csv(CSV, header=1, delimiter=';')
    raw, kept = opt_form_blocks(sheet)
    assert len(raw) == 30
    assert list(kept.columns) == list(raw.columns), \
        f'dropna(axis=1) lost {set(raw.columns) - set(kept.columns)}'
    assert len(kept) == 30
    assert kept[['block_startTime', 'block_endTime']].notna().all().all()


def test_parsed_duration_equals_the_sheets_own_platform_time(sheet):
    """Independent check on convert_block_time: PULL OUT -> PULL IN must equal
    the sheet's TOTAL PLAT column (H:MM) for every row. A mis-read such as
    118P as 11:08 PM breaks this by hours."""
    off = []
    for i, row in sheet.iterrows():
        h, m = str(row['TOTAL PLAT']).split(':')
        want = int(h) + int(m) / 60
        got = _hours(convert_block_time(row['PULL OUT']), convert_block_time(row['PULL IN']))
        if abs(got - want) > 1 / 60:
            off.append((i, row['BLOCK'], row['PULL OUT'], row['PULL IN'], round(got, 2), want))
    assert not off, off


def test_approved_blocks_are_a_plausible_length():
    """The plan said every approved block is under 12 h, but the real sheet
    has approved blocks of 12-14.6 h (their TOTAL PLAT agrees, so it is the
    data, not the parser). The 118P bug gave ~24 h, so 16 h still catches it."""
    _, kept = opt_form_blocks(pd.read_csv(CSV, header=1, delimiter=';'))
    hours = kept.apply(lambda r: _hours(r['block_startTime'], r['block_endTime']), axis=1)
    assert (hours > 0).all()
    assert (hours < 16).all(), hours[hours >= 16]


def test_approved_blocks_reach_the_solver_with_unique_ids():
    _, kept = opt_form_blocks(pd.read_csv(CSV, header=1, delimiter=';'))
    # The sheet repeats a block id across service types; the validator is strict.
    assert kept['block_id'].duplicated().any()
    out = _unique_block_ids(kept)
    assert out['block_id'].is_unique
    blocks = normalize_blocks(out)  # must not raise InputError
    assert len(blocks) == 30
    assert (blocks['miles'] > 0).all()
    assert blocks['start_q'].between(0, 96).all() and blocks['end_q'].between(0, 96).all()


def test_unique_block_ids_numbering_and_input_untouched():
    frame = pd.DataFrame({'block_id': ['476', '476', '475', '476'], 'x': range(4)})
    before = frame.copy()
    out = _unique_block_ids(frame)
    assert out['block_id'].tolist() == ['476', '476 (2)', '475', '476 (3)']
    pd.testing.assert_frame_equal(frame, before)
    assert out['x'].tolist() == [0, 1, 2, 3]


def test_unique_block_ids_without_block_id_column_is_passthrough():
    frame = pd.DataFrame({'a': [1, 2]})
    assert _unique_block_ids(frame) is frame
