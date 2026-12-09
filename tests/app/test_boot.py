"""P0-8: the portal boots headless, on simulated data, without crashing."""

import pytest

pytest.importorskip("streamlit")

from tests.app.conftest import (BOOTABLE_SECRETS, DUMMY_SECRETS,  # noqa: E402
                                exception_text)

TAB_LABELS = ["Charging plan", "Dashboard", "Vehicles", "History",
              "Energy predictions"]


def _assert_healthy_page(at):
    assert not at.exception, exception_text(at)
    assert any("Demonstration mode" in info.value for info in at.info), \
        "the simulated-data disclosure is missing"
    top_tabs = [tab.label for tab in at.tabs if tab.label in TAB_LABELS]
    assert top_tabs == TAB_LABELS
    assert len(at.subheader) >= 1, "the Dashboard rendered no subheaders"


@pytest.fixture(scope="module")
def booted(pinned_portal):
    """One cold boot with every feed configured but unreachable (no ChargePoint
    credentials). The other app modules rely on this being the healthy path."""
    from tests.app.conftest import new_app

    at = new_app(BOOTABLE_SECRETS)
    at.run()
    return at


def test_boots_on_simulated_data_when_feeds_are_unreachable(booted):
    _assert_healthy_page(booted)
    # st.error is also used for content ("Coach 7501 is unlikely to finish
    # block 476 ..."), so only the failure messages are ruled out.
    failures = [e.value for e in booted.error
                if e.value.startswith(("No vehicle data available",
                                       "Energy prediction unavailable",
                                       "That saved run could not be read"))]
    assert not failures
    # Every integration failure is reported once, in words, not as a trace.
    warnings = [w.value for w in booted.warning]
    assert any(w.startswith("Swiftly API unavailable") for w in warnings), warnings
    assert any(w.startswith("Supabase unavailable") for w in warnings), warnings
    issues = [w for w in warnings if "unavailable" in w]
    assert len(issues) == len(set(issues))


def test_no_secret_reaches_the_page(booted):
    page = "\n".join(str(el.value) for kind in ("info", "warning", "error", "caption",
                                                "markdown", "success")
                     for el in getattr(booted, kind))
    for value in BOOTABLE_SECRETS.values():
        assert value not in page


def test_boots_with_no_secrets(fresh_app):
    # Regression for bug 1c-1: a missing SWIFTLY_AUTH used to raise
    # StreamlitSecretNotFoundError from the Dashboard's get_overview_df().
    at = fresh_app()
    at.run()
    _assert_healthy_page(at)


def test_boots_with_every_secret_set_and_no_network(fresh_app):
    # Regression: building the zeep Client fetches the WSDL, and that used to
    # sit outside the try, so an unreachable ChargePoint crashed the Dashboard.
    at = fresh_app(DUMMY_SECRETS)
    at.run()
    _assert_healthy_page(at)


def test_forced_demo_shows_only_the_plan_and_no_feed_errors(fresh_app):
    """DEMO_MODE on is what a visiting agency sees: the planner alone, the
    disclosure, and none of the expected feed failures."""
    at = fresh_app({**BOOTABLE_SECRETS, "DEMO_MODE": "on"})
    at.run()
    assert not at.exception, exception_text(at)
    assert [tab.label for tab in at.tabs if tab.label in TAB_LABELS] == ["Charging plan"]
    assert any("Demonstration mode" in info.value for info in at.info)
    assert not [w.value for w in at.warning if "unavailable" in w.value]
    assert at.title[0].value == "ChargeOpt"
