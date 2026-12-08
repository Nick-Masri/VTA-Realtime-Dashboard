import streamlit as st
import pandas as pd
import os
from zeep import Client
from zeep.transports import Transport
from zeep.wsse.username import UsernameToken
from zeep.helpers import serialize_object
import pydeck as pdk
import datetime

from calls import demo_state
from calls.chargepoint_mock import mock_active_sessions, mock_past_sessions, mock_stations


def _credentials_present():
    try:
        return bool(st.secrets["CHARGEPOINT_KEY"] and st.secrets["CHARGEPOINT_PASSWD"])
    except Exception:
        return False


def _demo_notice(operation):
    del operation
    demo_state.mark('chargers')

@st.cache_resource
def chargepoint_client():
    # Import required modules
    from dotenv import load_dotenv

    # Load environment variables
    load_dotenv()
    license_key = st.secrets["CHARGEPOINT_KEY"]
    password = st.secrets["CHARGEPOINT_PASSWD"]
    # Define the API endpoint URL
    url = "https://webservices.chargepoint.com/cp_api_5.1.wsdl"

    # Create a Zeep client with proper authentication
    wsse = UsernameToken(license_key, password)
    # Without a bound transport, fetching and parsing the WSDL against a dead
    # account can stall the whole page before the mock fallback is reached.
    transport = Transport(timeout=10, operation_timeout=10)
    client = Client(url, wsse=wsse, transport=transport)
    return client

def _client():
    """The zeep client, or None if it cannot be built.

    Building it fetches the WSDL, so an unreachable host or a bad account fails
    here, before any per-station try; callers then fall back to the mock."""
    try:
        return chargepoint_client()
    except Exception:
        _demo_notice('client')
        return None


def chargepoint_locations():
    addresses = {
        # station 1-4
        'loc 1': 'Holger Way, San Jose, California, 95134, United States',
        # station 5
        'loc 2': 'Coyote Creek Trail, San Jose, California, 95134, United States',
    }

    station_ids = {
        'VTA / STATION #1': '1:1804421',
        'VTA / STATION #2': '1:1695951',
        'VTA / STATION #3': '1:1804511',
        'VTA / STATION #4': '1:1804551',
        'VTA / STATION #5': '1:1696131',
        # 'VTA STATION #6': '1:162215',
    }

    return (addresses, station_ids)

@st.cache_data(show_spinner=False, ttl=datetime.timedelta(minutes=5))
def chargepoint_active_sessions():
    if not _credentials_present():
        _demo_notice('no credentials')
        return mock_active_sessions()

    (addresses, station_ids) = chargepoint_locations()
    client = _client()
    if client is None:
        return mock_active_sessions()
    df = pd.DataFrame()
    for name, station_id in station_ids.items():
        queryString = {
            'stationID': station_id,
            'activeSessionsOnly': True
        }
        try:
            data = client.service.getChargingSessionData(queryString)
        except Exception:
            _demo_notice('getChargingSessionData')
            return mock_active_sessions()
        charging_data = data['ChargingSessionData']
        charge_data = serialize_object(charging_data)
        charge_df = pd.json_normalize(charge_data)
        if len(charge_df) > 0:
            charge_df['stationName'] = name
            charge_df['Charging'] = True
            charge_df = charge_df[["stationName", "Energy", "startTime", "endTime", 
                                   "totalChargingDuration", "totalSessionDuration",
                                      "startBatteryPercentage", 
                                      "stopBatteryPercentage", "Charging",
                                      "vehiclePortMAC"
                                    #   "stopBatteryPercentage", "endedBy"
                                      ]]
            temp = charge_df
        else:
            temp = {"stationName": name,
                    # "chargingData": charging_data, 
                    "Charging": True if len(charging_data) > 0 else False}
            
        df = pd.concat([df, pd.DataFrame(temp, index=[0])], ignore_index=True)
    return df.copy()

@st.cache_data(show_spinner=False, ttl=datetime.timedelta(hours=2))
def chargepoint_past_sessions(start_date, end_date):
    if not _credentials_present():
        _demo_notice('no credentials')
        return mock_past_sessions(start_date, end_date)

    (addresses, station_ids) = chargepoint_locations()
    client = _client()
    if client is None:
        return mock_past_sessions(start_date, end_date)
    df = pd.DataFrame()
    for name, station_id in station_ids.items():
        queryString = {
            'stationID': station_id,
            'fromTimeStamp': start_date,
            'toTimeStamp': end_date,
        }
        try:
            data = client.service.getChargingSessionData(queryString)
        except Exception:
            _demo_notice('getChargingSessionData')
            return mock_past_sessions(start_date, end_date)
        charging_data = data['ChargingSessionData']
        charge_data = serialize_object(charging_data)
        charge_df = pd.json_normalize(charge_data)
        if len(charge_df) > 0:
            charge_df['stationName'] = name
            
            df = pd.concat([df, charge_df], ignore_index=True)
    return df

@st.cache_data(show_spinner=False, ttl=datetime.timedelta(hours=2))
def chargepoint_stations():
    if not _credentials_present():
        _demo_notice('no credentials')
        return mock_stations()

    client = _client()
    if client is None:
        return mock_stations()
    usageSearchQuery = {
        'stationModel': 'CPE250C-500-CCS1-CHD',
    }
    try:
        response = client.service.getStations(usageSearchQuery)
    except Exception:
        _demo_notice('getStations')
        return mock_stations()

    
    # st.write(response['stationData'])
    data = serialize_object(response)
    # df = pd.json_normalize(data['stationData'])
    df = pd.json_normalize(data['stationData'], 'Port', ['stationName', 'Address', 'networkStatus'])

    df = df.sort_values('stationName')
    df = df[["stationName",
                    "Address",
                    "Status",
                    "networkStatus",
                    "Voltage",
                    "Current",
                    "Power",
                    "Geo.Lat",
                    "Geo.Long"]]

    return df

# currently unused
def chargepoint_map(df):
    positions = df[['stationName', 'Geo.Lat', 'Geo.Long']]
    positions = positions.rename(columns={'Geo.Lat': 'LAT', 'Geo.Long': 'LON'})
    positions['LAT'] = positions['LAT'].astype(float)
    positions['LON'] = positions['LON'].astype(float)

    # Calculate the center latitude and longitude
    center_lat = (positions['LAT'].min() + positions['LAT'].max()) / 2
    center_lon = (positions['LON'].min() + positions['LON'].max()) / 2

    # Create the PyDeck Deck
    deck = pdk.Deck(
        tooltip={"text": "{stationName}"},
        map_style=None,
        initial_view_state=pdk.ViewState(
            latitude=center_lat,
            longitude=center_lon,
            zoom=19,
            pitch=50,
        ),
        layers=[pdk.Layer(
                'ScatterplotLayer',
                data=positions,
                get_position='[LON, LAT]',
                get_color='[200, 30, 0, 160]',
                get_radius=1.8,
                pickable=True,
                filled=True
            )])


    # Render the PyDeck Deck using Streamlit
    st.pydeck_chart(deck)

