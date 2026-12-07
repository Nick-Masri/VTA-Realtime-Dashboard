"""MapiePredictor loads the bundled pickle and agrees with the portal (app env)."""
import os
from datetime import date

import numpy as np
import pytest

pytest.importorskip('sklearn')
pytest.importorskip('streamlit')

from chargeopt.mapie import WEATHER_KEYS, MapiePredictor  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL = os.path.join(ROOT, 'ML_models', 'mapie_energy_consumption_model.sav')
WEATHER = {'cloudcover': 40.0, 'humidity': 70.0, 'visibility': 9.0, 'winddir': 180.0,
           'windspeed': 8.0, 'feelslikemin': 45.0, 'solarradiation': 120.0,
           'precipcover': 5.0}
PAIRS = [(7501, 100), (9501, 140)]


def test_missing_weather_key_is_named():
    weather = {k: v for k, v in WEATHER.items() if k != 'humidity'}
    with pytest.raises(ValueError, match='humidity'):
        MapiePredictor(MODEL, weather)


def test_model_loads_and_predicts_a_sane_interval():
    assert set(WEATHER) == set(WEATHER_KEYS)
    out = MapiePredictor(MODEL, WEATHER, today=date(2026, 12, 7))(PAIRS)
    assert len(out) == 2
    assert np.isfinite(out[['pred', 'low', 'high']].to_numpy()).all()
    assert (out['low'] <= out['pred']).all() and (out['pred'] <= out['high']).all()
    assert ((out[['pred', 'low', 'high']] >= 0) & (out[['pred', 'low', 'high']] <= 100)).all().all()


def test_agrees_with_the_portal_predict_batch(monkeypatch):
    import streamlit as st

    from components import consumption_model as cm

    st.cache_data.clear()
    monkeypatch.setattr(cm, 'get_todays_weather', lambda: dict(WEATHER))
    monkeypatch.setattr(cm, 'PKL_PATH', MODEL)
    st.cache_resource.clear()
    try:
        portal = cm.predict_batch(PAIRS, alpha=0.1)
        mine = MapiePredictor(MODEL, WEATHER)(PAIRS, alpha=0.1)
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()
    np.testing.assert_allclose(portal['pred'], mine['pred'])
    np.testing.assert_allclose(portal['low'], mine['low'])
    np.testing.assert_allclose(portal['high'], mine['high'])
