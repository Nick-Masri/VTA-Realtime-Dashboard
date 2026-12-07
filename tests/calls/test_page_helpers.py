import pytest

st = pytest.importorskip("streamlit")
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from components import optimization  # noqa: E402
from page_files import dashboard  # noqa: E402


def _utc_naive(hours_ago):
    ts = pd.Timestamp.now(tz='UTC') - pd.Timedelta(hours=hours_ago)
    return ts.tz_localize(None)


def _soc_frame(rows):
    """rows: (vehicle, soc, hours_since_last_transmission)"""
    return pd.DataFrame({
        'vehicle': [r[0] for r in rows],
        'soc': [r[1] for r in rows],
        'odometer': ['1,000'] * len(rows),
        'status': ['Idle'] * len(rows),
        'last_transmission': [_utc_naive(r[2]) for r in rows],
        'created_at': [pd.Timestamp.now(tz='UTC')] * len(rows),
    })


# ------------------------------------------------------ make_transmission_hrs
@pytest.mark.parametrize("hours, expected", [
    (0.5, "30 minutes"),
    (1.5, "1 hour"),
    (30, "1 day"),
    (800, "1 month"),
])
def test_last_seen_strings(hours, expected):
    out = dashboard.make_transmission_hrs(_soc_frame([('7501', 50, hours)]))
    assert out['last_seen'].iloc[0].strip() == expected


def test_last_seen_hours_and_transmission_hrs_are_integers():
    out = dashboard.make_transmission_hrs(_soc_frame([('7501', 50, 5.5)]))
    assert out['last_seen'].iloc[0].strip() == "5 hours"
    assert out['transmission_hrs'].iloc[0] == 5


# ---------------------------------------------------------- get_overview_df
def _active(coaches):
    return pd.DataFrame({'coach': coaches, 'id': ['22'] * len(coaches),
                         'block_id': ['22-01'] * len(coaches)})


def _sessions(rows):
    """rows: (vehicle, currentSOC)"""
    return pd.DataFrame({'vehicle': [r[0] for r in rows],
                         'currentSOC': [r[1] for r in rows],
                         'stationName': ['Station 1'] * len(rows),
                         'totalSessionDuration': ['1 hour'] * len(rows)})


def _overview(monkeypatch, soc, active=None, sessions=None):
    monkeypatch.setattr(dashboard, 'active_info', lambda: (active, soc, sessions))
    return dashboard.get_overview_df()


def test_status_driving_charging_idle_offline(monkeypatch):
    soc = _soc_frame([('7501', 60, 0.5), ('7502', 70, 0.5), ('7503', 80, 3), ('7504', 90, 30)])
    serving, charging, idle, offline, df = _overview(
        monkeypatch, soc, active=_active(['7501']), sessions=_sessions([('7502', 72)]))
    status = dict(zip(df['vehicle'], df['status']))
    assert status == {'7501': 'Driving', '7502': 'Charging', '7503': 'Idle', '7504': 'Offline'}
    assert list(serving['coach']) == ['7501']
    assert list(charging['vehicle']) == ['7502']
    assert list(idle['vehicle']) == ['7503']
    assert list(offline['vehicle']) == ['7504']


def test_idle_boundary_is_24_hours(monkeypatch):
    soc = _soc_frame([('7501', 50, 23.9), ('7502', 50, 25.0)])
    *_, df = _overview(monkeypatch, soc)
    status = dict(zip(df['vehicle'], df['status']))
    assert status == {'7501': 'Idle', '7502': 'Offline'}


def test_driving_wins_over_charging(monkeypatch):
    soc = _soc_frame([('7501', 50, 0.5)])
    *_, df = _overview(monkeypatch, soc, active=_active(['7501']),
                       sessions=_sessions([('7501', 60)]))
    assert df['status'].iloc[0] == 'Driving'


@pytest.mark.parametrize("current, expected", [(72, 72), (100, 100), (130, 100), (0, 0), (-5, 40)])
def test_charging_soc_clamp(monkeypatch, current, expected):
    soc = _soc_frame([('7501', 40, 0.5)])
    _, charging, *_ = _overview(monkeypatch, soc, sessions=_sessions([('7501', current)]))
    assert charging['soc'].iloc[0] == expected


def test_no_data_gives_all_none(monkeypatch):
    assert _overview(monkeypatch, None) == (None, None, None, None, None)
    assert _overview(monkeypatch, pd.DataFrame())[-1] is None


# -------------------------------------------------------- timeline helpers
def _twodim(buses=('A', 'B'), quarters=96 * 2, plugged=()):
    rows = [(b, t, 1 if (b, t) in plugged else 0)
            for b in buses for t in range(quarters)]
    return pd.DataFrame(rows, columns=['bus', 'time', 'chargerUse'])


def _assign(bus, route, day):
    return pd.DataFrame({'bus': [bus], 'day': [day], 'route': [route], 'assignment': [1]})


@pytest.mark.parametrize("start, end, s_q, e_q", [
    ("06:00", "14:00", 24, 56),
    ("1:30 AM", "3:15 AM", 6, 13),   # %I:%M %p strings from the live path
])
@pytest.mark.parametrize("day", [0, 1])
def test_label_states_marks_assigned_bus_driving(start, end, s_q, e_q, day):
    blocks = pd.DataFrame({'block_startTime': [start], 'block_endTime': [end]})
    out = optimization._label_states(_twodim(), _assign('A', 0, day), blocks,
                                     {'A': '7501', 'B': '7502'})
    driving = out[(out['bus'] == 'A') & (out['state'] == 'Driving')]['time']
    lo, hi = s_q - 1 + 96 * day, e_q - 1 + 96 * day
    assert list(driving) == list(range(lo, hi + 1))
    assert (out[out['bus'] == 'B']['state'] == 'Unplugged').all()
    assert set(out['coach']) == {'7501', '7502'}


def test_label_states_plugged_in_and_ignores_unassigned_and_out_of_range_rows():
    blocks = pd.DataFrame({'block_startTime': ['06:00'], 'block_endTime': ['08:00']})
    assignments = pd.concat([
        _assign('A', 0, 0),
        _assign('B', 5, 0),                      # route beyond the block list: skipped
        pd.DataFrame({'bus': ['B'], 'day': [0], 'route': [0], 'assignment': [0]}),
    ])
    out = optimization._label_states(_twodim(plugged={('B', 2)}), assignments, blocks,
                                     {'A': 'a', 'B': 'b'})
    assert out[(out.bus == 'B') & (out.time == 2)]['state'].iloc[0] == 'Plugged in'
    assert (out[out.bus == 'B']['state'] != 'Driving').all()
    assert (out[out.bus == 'A']['state'] == 'Driving').sum() == 9  # quarters 23..31


def test_label_states_accepts_integer_quarters():
    blocks = pd.DataFrame({'block_startTime': [24], 'block_endTime': [28]})
    out = optimization._label_states(_twodim(), _assign('A', 0, 0), blocks, {'A': 'a', 'B': 'b'})
    assert list(out[(out.bus == 'A') & (out.state == 'Driving')]['time']) == [23, 24, 25, 26, 27]


def _states(coach, pairs):
    return pd.DataFrame({'coach': coach, 'time': [t for t, _ in pairs],
                         'state': [s for _, s in pairs]})


def test_compress_merges_runs():
    states = _states('a', [(0, 'Driving'), (1, 'Driving'), (2, 'Driving'),
                           (3, 'Unplugged'), (4, 'Unplugged')])
    out = optimization._compress(states, pd.Timestamp('2026-12-02'))
    assert out[['coach', 'start', 'end', 'state']].values.tolist() == [
        ['a', 0, 3, 'Driving'], ['a', 3, 5, 'Unplugged']]
    assert out['from'].iloc[1] == pd.Timestamp('2026-12-02 00:45')
    assert out['to'].iloc[1] == pd.Timestamp('2026-12-02 01:15')


def test_compress_breaks_on_gap_even_with_same_state():
    states = _states('a', [(0, 'Driving'), (1, 'Driving'), (5, 'Driving'), (6, 'Driving')])
    out = optimization._compress(states, pd.Timestamp('2026-12-02'))
    assert out[['start', 'end']].values.tolist() == [[0, 2], [5, 7]]


def test_compress_keeps_coaches_separate():
    states = pd.concat([_states('a', [(0, 'Driving'), (1, 'Driving')]),
                        _states('b', [(0, 'Driving'), (1, 'Driving')])])
    out = optimization._compress(states, pd.Timestamp('2026-12-02'))
    assert out['coach'].tolist() == ['a', 'b']
