"""P1-16: every tab's controls, flipped one at a time on one warm session.

Each step is a rerun of the whole script, so a crash in any tab shows up
whichever control triggered it.
"""

import pytest

pytest.importorskip("streamlit")

from tests.app.conftest import BOOTABLE_SECRETS, exception_text, new_app  # noqa: E402

FAILURE_PREFIXES = ("No vehicle data available", "Energy prediction unavailable",
                    "No vehicle history available", "No history available")


@pytest.fixture(scope="module")
def app(pinned_portal):
    at = new_app(BOOTABLE_SECRETS)
    at.run()
    assert not at.exception, exception_text(at)
    return at


def _spread(options):
    """First, middle and last: one 75xx and two 95xx coaches, at ~1 s a rerun."""
    options = list(options)
    return list(dict.fromkeys([options[0], options[len(options) // 2], options[-1]]))


def _labelled(elements, label):
    found = [el for el in elements if el.label == label]
    assert len(found) == 1, f"expected one widget labelled {label!r}"
    return found[0]


def _assert_clean(at):
    assert not at.exception, exception_text(at)
    failures = [e.value for e in at.error if e.value.startswith(FAILURE_PREFIXES)]
    failures += [i.value for i in at.info if i.value.startswith(FAILURE_PREFIXES)]
    assert not failures


@pytest.mark.parametrize("option", ["Charging History", "Block Drive History"])
def test_history_views(app, option):
    _labelled(app.selectbox, "Select History").set_value(option).run()
    _assert_clean(app)
    if option == "Charging History":
        assert len(app.date_input) >= 2


def test_vehicle_pages(app):
    vehicles = _labelled(app.selectbox, "Select a vehicle")
    for coach in _spread(vehicles.options):
        _labelled(app.selectbox, "Select a vehicle").set_value(coach).run()
        _assert_clean(app)


def test_energy_single_view_coaches(app):
    for coach in _spread(app.selectbox(key="v").options):
        app.selectbox(key="v").set_value(coach).run()
        _assert_clean(app)
        assert any(m.label == "Completion prob." for m in app.metric)


def test_energy_single_view_blocks_and_toggles(app):
    blocks = app.selectbox(key="block").options
    for block in (blocks[0], blocks[-1]):
        app.selectbox(key="block").set_value(block).run()
        _assert_clean(app)

    app.toggle(key="live_single").set_value(False).run()
    _assert_clean(app)
    app.toggle(key="approved_single").set_value(False).run()
    _assert_clean(app)
    every_block = app.selectbox(key="block").options
    assert len(every_block) > len(blocks)
    app.selectbox(key="block").set_value(every_block[-1]).run()
    _assert_clean(app)


@pytest.mark.parametrize("key", ["live_fleet", "approved_fleet"])
def test_energy_fleet_view_toggles(app, key):
    app.toggle(key=key).set_value(False).run()
    _assert_clean(app)
    assert any(m.label == "Blocks assessed" for m in app.metric)
