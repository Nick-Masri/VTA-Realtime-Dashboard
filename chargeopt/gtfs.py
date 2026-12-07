"""Build blocks.csv from a GTFS feed.

A GTFS block is the chain of trips one vehicle runs: trips.txt carries a
block_id per trip. For each block on one service_id this takes the first
departure, the last arrival and the summed in-service distance, which is
exactly the blocks.csv shape the scheduler reads.

What GTFS does not carry, and so is not counted:
- deadhead (pull-out, pull-in, and repositioning between trips) - add a
  per-block allowance with deadhead_miles, or edit the CSV;
- layover energy (HVAC while parked) - fold it into kwh_per_mile.

Distance comes from shapes.txt where a trip has a shape, measured
point-to-point (shape_dist_traveled has no fixed unit across agencies), and
from straight lines between stops otherwise.
"""

from __future__ import annotations

import os

import numpy as np
import pandas as pd

from chargeopt.inputs import InputError

EARTH_MILES = 3958.8


def _haversine(lat, lon):
    lat, lon = np.radians(lat), np.radians(lon)
    dlat, dlon = np.diff(lat), np.diff(lon)
    a = np.sin(dlat / 2) ** 2 + np.cos(lat[:-1]) * np.cos(lat[1:]) * np.sin(dlon / 2) ** 2
    return float(np.sum(2 * EARTH_MILES * np.arcsin(np.sqrt(a))))


def _seconds(value):
    h, m, s = (int(x) for x in str(value).strip().split(':'))
    return h * 3600 + m * 60 + s


def _clock(seconds):
    minutes = (int(seconds) // 60) % (24 * 60)
    return f'{minutes // 60:02d}:{minutes % 60:02d}'


def blocks_from_gtfs(feed_dir, service_id=None, deadhead_miles=0.0) -> pd.DataFrame:
    """Return a blocks frame: block_id, start, end, miles, trips."""
    def read(name, **kw):
        path = os.path.join(feed_dir, name)
        if not os.path.exists(path):
            return None
        return pd.read_csv(path, dtype=str, **kw)

    trips = read('trips.txt')
    stop_times = read('stop_times.txt', usecols=lambda c: c in {
        'trip_id', 'arrival_time', 'departure_time', 'stop_id', 'stop_sequence'})
    if trips is None or stop_times is None:
        raise InputError([f"{feed_dir}: a GTFS feed needs trips.txt and stop_times.txt"])
    if 'block_id' not in trips.columns or trips['block_id'].isna().all():
        raise InputError(["gtfs: trips.txt has no block_id, so trips cannot be "
                          "chained into vehicle blocks"])

    services = trips['service_id'].value_counts()
    if service_id is None:
        if len(services) > 1:
            listed = ', '.join(f'{s} ({n} trips)' for s, n in services.head(8).items())
            raise InputError([f"gtfs: several service_ids - choose one with "
                              f"--service-id: {listed}"])
        service_id = services.index[0]
    trips = trips[(trips['service_id'] == str(service_id)) & trips['block_id'].notna()]
    if trips.empty:
        raise InputError([f"gtfs: no blocked trips on service_id {service_id}"])

    st = stop_times[stop_times['trip_id'].isin(trips['trip_id'])].copy()
    st['stop_sequence'] = st['stop_sequence'].astype(int)
    st = st.sort_values(['trip_id', 'stop_sequence'])
    # Untimed intermediate stops are allowed in GTFS; only the ends matter here.
    st['dep'] = st['departure_time'].fillna(st['arrival_time'])
    st['arr'] = st['arrival_time'].fillna(st['departure_time'])
    ends = st.groupby('trip_id').agg(first_dep=('dep', 'first'), last_arr=('arr', 'last'))
    ends['first_dep'] = ends['first_dep'].map(_seconds)
    ends['last_arr'] = ends['last_arr'].map(_seconds)

    miles = {}
    shapes = read('shapes.txt')
    if shapes is not None and 'shape_id' in trips.columns:
        shapes['shape_pt_sequence'] = shapes['shape_pt_sequence'].astype(int)
        shapes = shapes.sort_values(['shape_id', 'shape_pt_sequence'])
        length = {sid: _haversine(g['shape_pt_lat'].astype(float).to_numpy(),
                                  g['shape_pt_lon'].astype(float).to_numpy())
                  for sid, g in shapes.groupby('shape_id')}
        for trip_id, shape_id in zip(trips['trip_id'], trips['shape_id']):
            if shape_id in length:
                miles[trip_id] = length[shape_id]
    missing = [t for t in trips['trip_id'] if t not in miles]
    if missing:
        stops = read('stops.txt')
        if stops is None:
            raise InputError(["gtfs: trips without shapes need stops.txt to measure"])
        where = stops.set_index('stop_id')[['stop_lat', 'stop_lon']].astype(float)
        sub = st[st['trip_id'].isin(missing)].join(where, on='stop_id')
        for trip_id, g in sub.groupby('trip_id'):
            miles[trip_id] = _haversine(g['stop_lat'].to_numpy(), g['stop_lon'].to_numpy())

    trips = trips.join(ends, on='trip_id')
    trips['miles'] = trips['trip_id'].map(miles).fillna(0.0)
    blocks = trips.groupby('block_id').agg(
        start=('first_dep', 'min'), end=('last_arr', 'max'),
        miles=('miles', 'sum'), trips=('trip_id', 'count')).reset_index()
    too_long = blocks[blocks['end'] - blocks['start'] >= 24 * 3600]
    if not too_long.empty:
        raise InputError([f"gtfs: block {b} runs 24 hours or more, which a daily "
                          f"schedule cannot hold" for b in too_long['block_id']])
    blocks = blocks.sort_values('start')
    blocks['start'] = blocks['start'].map(_clock)
    blocks['end'] = blocks['end'].map(_clock)
    blocks['miles'] = (blocks['miles'] + float(deadhead_miles)).round(2)
    return blocks[['block_id', 'start', 'end', 'miles', 'trips']].reset_index(drop=True)
