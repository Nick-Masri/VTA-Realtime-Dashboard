import requests
import pandas as pd
import streamlit as st
import datetime
import data
from calls import demo_state

@st.cache_data(show_spinner=False, ttl=datetime.timedelta(minutes=5))
def swiftly_call_active_blocks():
    # Fetch data from API
    url = "https://api.goswift.ly/real-time/vta/active-blocks"
    try:
        token = st.secrets["SWIFTLY_AUTH"]
    except Exception:
        # No key configured (no secrets file, or the key missing from it).
        # Same fallback as a failed request, without calling the API; not
        # noted as an issue, as with ChargePoint's missing credentials.
        return pd.DataFrame()
    headers = {"Authorization": token}

    try:
        response = requests.get(url, headers=headers, timeout=15)
        response.raise_for_status()
        block_data = response.json()["data"]["blocksByRoute"]
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        # Swiftly is a live third-party feed; a bad response must not take the
        # whole portal down. Callers fall back to the Supabase block history.
        demo_state.note_issue(f"Swiftly API unavailable, using stored block history ({exc})")
        return pd.DataFrame()

    return pd.DataFrame(block_data)

@st.cache_data(show_spinner=False, max_entries=1)
def swiftly_active_blocks():
    df = swiftly_call_active_blocks()
    if len(df) > 0:
        exploded_df = df.explode("block").reset_index(drop=True)
        block_df = pd.DataFrame(exploded_df["block"].to_list()).add_prefix("block_")

        df = pd.concat([exploded_df, block_df], axis=1).drop("block", axis=1)
        df = df.explode('block_vehicle')
        vehicle_df = df.block_vehicle.apply(pd.Series).rename(columns={"id": "coach"})
        route_df = df.block_trip.apply(pd.Series)
        df = pd.concat([df, vehicle_df, route_df], axis=1)
        df = df[['id', 'block_id', 'block_startTime', 'block_endTime', 'coach', 'isPredictable', 'schAdhSecs']]

        df['block_endTime'] = pd.to_datetime(df['block_endTime'], errors='coerce', format='%H:%M:%S')
        df['predictedArrival'] = df['block_endTime'] + pd.to_timedelta(df['schAdhSecs'], unit='s')
        df['coach'] = df['coach'].astype(str)
        df.drop(columns=['isPredictable', 'schAdhSecs'], inplace=True)
        ebuses = data.ebuses
        df = df[df.coach.isin(ebuses)]

        return df
    else:
        return None