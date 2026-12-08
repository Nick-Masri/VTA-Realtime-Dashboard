import datetime

import pytest

st = pytest.importorskip("streamlit")
import pandas as pd  # noqa: E402
import requests  # noqa: E402

from calls import chargepoint, demo_state, swiftly, visual_crossing  # noqa: E402

KEY = "vc-SECRET-key-123"


# ------------------------------------------------------------------ swiftly
def test_swiftly_request_failure_gives_empty_frame_and_issue(monkeypatch, set_secrets, issues):
    set_secrets(SWIFTLY_AUTH="token")

    def boom(*a, **k):
        raise requests.ConnectionError("no route")

    monkeypatch.setattr(swiftly.requests, "get", boom)
    df = swiftly.swiftly_call_active_blocks()
    assert isinstance(df, pd.DataFrame) and df.empty
    assert len(issues) == 1 and "Swiftly API unavailable" in issues[0]


def test_swiftly_bad_payload_gives_empty_frame(monkeypatch, set_secrets, issues):
    set_secrets(SWIFTLY_AUTH="token")

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"unexpected": 1}

    monkeypatch.setattr(swiftly.requests, "get", lambda *a, **k: R())
    assert swiftly.swiftly_call_active_blocks().empty
    assert len(issues) == 1


def test_swiftly_active_blocks_is_none_when_feed_is_empty(monkeypatch, set_secrets):
    set_secrets(SWIFTLY_AUTH="token")
    monkeypatch.setattr(swiftly.requests, "get",
                        lambda *a, **k: (_ for _ in ()).throw(requests.Timeout("t")))
    assert swiftly.swiftly_active_blocks() is None


def test_swiftly_missing_secret_falls_back_without_calling_the_api(monkeypatch, issues):
    # conftest installs empty secrets
    def no_network(*a, **k):
        raise AssertionError("Swiftly was called without a key")

    monkeypatch.setattr(swiftly.requests, "get", no_network)
    df = swiftly.swiftly_call_active_blocks()
    assert isinstance(df, pd.DataFrame) and df.empty
    assert swiftly.swiftly_active_blocks() is None
    assert issues == []


# ------------------------------------------------------------ visual crossing
def _normals():
    return dict(zip(visual_crossing._FIELDS,
                    visual_crossing._CLIMATOLOGY[datetime.date.today().month]))


def _everything_noted():
    parts = list(demo_state._store()["issues"])
    parts.append(repr(demo_state._store()))
    return " ".join(parts)


def test_weather_without_key_uses_seasonal_normals():
    out = visual_crossing.get_todays_weather()
    assert out == _normals()
    assert "weather" in demo_state.simulated_sources()
    assert visual_crossing.weather_is_estimated() is True


def test_weather_request_failure_uses_normals_and_hides_key(monkeypatch, set_secrets, issues):
    set_secrets(VISUAL_CROSSING_KEY=KEY)

    def boom(url, params=None, **k):
        raise requests.ConnectionError(f"HTTPSConnectionPool: {url}?key={params['key']}")

    monkeypatch.setattr(visual_crossing.requests, "get", boom)
    out = visual_crossing.get_todays_weather()
    assert out == _normals()
    assert "weather" in demo_state.simulated_sources()
    assert KEY not in _everything_noted()
    assert KEY not in repr(out)


def test_weather_http_error_hides_key(monkeypatch, set_secrets):
    set_secrets(VISUAL_CROSSING_KEY=KEY)

    class R:
        def raise_for_status(self):
            raise requests.HTTPError(f"401 for url: https://x/?key={KEY}")

    monkeypatch.setattr(visual_crossing.requests, "get", lambda *a, **k: R())
    assert visual_crossing.get_todays_weather() == _normals()
    assert KEY not in _everything_noted()


def test_weather_bad_payload_uses_normals(monkeypatch, set_secrets):
    set_secrets(VISUAL_CROSSING_KEY=KEY)

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"days": []}

    monkeypatch.setattr(visual_crossing.requests, "get", lambda *a, **k: R())
    assert visual_crossing.get_todays_weather() == _normals()


def test_weather_success_returns_first_day_and_marks_nothing(monkeypatch, set_secrets):
    set_secrets(VISUAL_CROSSING_KEY=KEY)

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"days": [{"humidity": 55}, {"humidity": 1}]}

    monkeypatch.setattr(visual_crossing.requests, "get", lambda *a, **k: R())
    assert visual_crossing.get_todays_weather() == {"humidity": 55}
    assert "weather" not in demo_state.simulated_sources()


def test_normals_cover_every_month_with_every_field():
    assert sorted(visual_crossing._CLIMATOLOGY) == list(range(1, 13))
    assert all(len(v) == len(visual_crossing._FIELDS)
               for v in visual_crossing._CLIMATOLOGY.values())


# --------------------------------------------------------------- chargepoint
def test_chargepoint_without_credentials_returns_mock_and_marks(frozen_clock):
    from calls.chargepoint_mock import mock_active_sessions

    out = chargepoint.chargepoint_active_sessions()
    pd.testing.assert_frame_equal(out, mock_active_sessions())
    assert "chargers" in demo_state.simulated_sources()


def test_chargepoint_half_configured_credentials_are_missing(set_secrets, frozen_clock):
    set_secrets(CHARGEPOINT_KEY="k", CHARGEPOINT_PASSWD="")
    assert chargepoint._credentials_present() is False
    chargepoint.chargepoint_stations()
    assert "chargers" in demo_state.simulated_sources()


def test_chargepoint_past_sessions_without_credentials_is_mock(frozen_clock):
    out = chargepoint.chargepoint_past_sessions("2026-11-20", "2026-11-25")
    assert not out.empty
    assert "chargers" in demo_state.simulated_sources()


def test_chargepoint_service_error_falls_back_to_mock(monkeypatch, set_secrets, frozen_clock):
    set_secrets(CHARGEPOINT_KEY="k", CHARGEPOINT_PASSWD="p")

    class Svc:
        def getChargingSessionData(self, q):
            raise RuntimeError("soap fault")

    class Client:
        service = Svc()

    monkeypatch.setattr(chargepoint, "chargepoint_client", lambda: Client())
    out = chargepoint.chargepoint_active_sessions()
    assert "Charging" in out.columns
    assert "chargers" in demo_state.simulated_sources()
