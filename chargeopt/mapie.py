"""The MAPIE energy-consumption model as a chargeopt predictor, without Streamlit.

The bundled model (ML_models/mapie_energy_consumption_model.sav) was trained
on VTA's fleet: it takes the coach number and the day's weather as features
and predicts consumption as a percentage of pack capacity. Another agency's
buses are outside its training data, so use it only for VTA or after
retraining; the flat kWh/mile basis is the portable default.

Loading the pickle needs the optional extra: ``uv sync --extra mapie``
(scikit-learn 1.2.2, Python <= 3.11).
"""

from __future__ import annotations

import pickle
from datetime import date

import numpy as np
import pandas as pd

WEATHER_KEYS = ('cloudcover', 'humidity', 'visibility', 'winddir', 'windspeed',
                'feelslikemin', 'solarradiation', 'precipcover')


def features(coach, miles, weather, today):
    """Feature order the model was trained on. Block id is not an input -
    a block only enters the model through its mileage."""
    return [
        weather['cloudcover'], coach, weather['humidity'], miles,
        weather['visibility'], weather['winddir'], weather['windspeed'],
        weather['feelslikemin'], weather['solarradiation'], weather['precipcover'],
        today.month, today.day,
    ]


class MapiePredictor:
    """predictor(pairs, alpha) -> DataFrame(pred, low, high) in % of pack."""

    def __init__(self, model_path, weather, today=None):
        missing = [k for k in WEATHER_KEYS if k not in weather]
        if missing:
            raise ValueError(f"weather is missing {', '.join(missing)}")
        with open(model_path, 'rb') as handle:
            self.model = pickle.load(handle)
        self.weather = weather
        self.today = today or date.today()

    def __call__(self, pairs, alpha=0.1):
        rows = np.array([features(float(coach), float(miles), self.weather, self.today)
                         for coach, miles in pairs]).astype(np.float32)
        pred, interval = self.model.predict(rows, alpha=alpha)
        return pd.DataFrame({'pred': pred, 'low': interval[:, 0, 0],
                             'high': interval[:, 1, 0]})
