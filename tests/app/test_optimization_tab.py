"""P0-9, P2-1, P2-6: the Optimization tab, i.e. the money an agency is shown."""

import time

import pytest

pytest.importorskip("streamlit")

from chargeopt import demo  # noqa: E402
from chargeopt.optimization import is_partial, is_solved  # noqa: E402
from tests.app.conftest import (BOOTABLE_SECRETS, SUBMIT_KEY,  # noqa: E402
                                exception_text, new_app)

SPECS = demo.available()


def _status_texts(at):
    return ([("success", s.value) for s in at.success]
            + [("warning", w.value) for w in at.warning]
            + [("error", e.value) for e in at.error])


def _metric(at, label):
    found = [m.value for m in at.metric if m.label == label]
    assert len(found) == 1, f"expected one {label!r} metric, got {found}"
    return found[0]


def _expected_status_kind(results):
    if not is_solved(results):
        return "error"
    return "warning" if is_partial(results) else "success"


@pytest.fixture(scope="module")
def opt_app(pinned_portal):
    """One warm session shared by the demo-button clicks (CI budget, §4 item 2)."""
    at = new_app(BOOTABLE_SECRETS)
    at.run()
    assert not at.exception, exception_text(at)
    return at


def test_demo_bundles_are_present():
    assert [s["slug"] for s in SPECS] == ["as-built", "two-more-chargers",
                                          "no-demand-charge"]


@pytest.mark.parametrize("slug", [s["slug"] for s in SPECS])
def test_demo_button_renders_status_and_monthly_bill(opt_app, slug):
    bundle = demo.load(slug)
    assert bundle is not None

    opt_app.button(key=f"demo_{slug}").click().run()

    assert not opt_app.exception, exception_text(opt_app)
    kind = _expected_status_kind(bundle["results"])
    assert (kind, bundle["results"]) in _status_texts(opt_app)
    monthly = bundle["summary"]["optimized"]["monthly"]
    assert _metric(opt_app, "Monthly bill") == f"${monthly:,.0f}"


def test_as_built_monthly_bill_is_the_quoted_figure(opt_app):
    """The number in the demo video and the pitch: guards an accidental rebuild."""
    opt_app.button(key="demo_as-built").click().run()
    assert _metric(opt_app, "Monthly bill") == "$12,426"


def test_two_demo_runs_are_compared(fresh_app):
    at = fresh_app(BOOTABLE_SECRETS)
    at.run()
    at.button(key="demo_as-built").click().run()
    assert not any("Scenarios compared" in md.value for md in at.markdown)
    at.button(key="demo_no-demand-charge").click().run()
    assert not at.exception, exception_text(at)
    assert any("Scenarios compared" in md.value for md in at.markdown)


@pytest.mark.xfail(strict=True, reason=(
    "Bug 1c-4: opt_form assigns data.dash_column_config to a local and then "
    "overwrites its 'soc', 'status' and 'last_seen' entries, so the module-wide "
    "Dashboard config turns 'soc' from a progress bar into a text column for "
    "every later rerun."))
def test_opt_form_leaves_shared_column_config_alone(opt_app):
    import data

    assert data.dash_column_config["soc"]["type_config"]["type"] == "progress"


def _submit(monkeypatch, outputs_dir, time_limit, run_timeout):
    import chargeopt.optimization

    if time_limit is not None:
        monkeypatch.setattr(chargeopt.optimization, "TIME_LIMIT_SECONDS", time_limit)
    monkeypatch.setattr(chargeopt.optimization, "OUTPUTS", str(outputs_dir))

    at = new_app(BOOTABLE_SECRETS)
    at.run()
    assert not at.exception, exception_text(at)

    started = time.perf_counter()
    at.button(key=SUBMIT_KEY).click().run(timeout=run_timeout)
    elapsed = time.perf_counter() - started
    assert not at.exception, exception_text(at)
    statuses = [text for kind, text in _status_texts(at)
                if text.startswith(("Optimal", "Stopped", "No ", "Input problems",
                                    "Every block", "Infeasible"))]
    assert len(statuses) == 1, _status_texts(at)
    return at, statuses[0], elapsed


@pytest.mark.slow
def test_submit_with_a_60s_limit_solves_and_prices(monkeypatch, outputs_dir,
                                                   record_property):
    at, status, elapsed = _submit(monkeypatch, outputs_dir, time_limit=60,
                                  run_timeout=600)
    record_property("submit_seconds", round(elapsed, 1))
    print(f"\nSubmit with TIME_LIMIT_SECONDS=60 took {elapsed:.1f}s: {status}")
    assert is_solved(status), status
    assert _metric(at, "Monthly bill").startswith("$")
    # The run log went to the tmp dir, not into the package.
    assert (outputs_dir / "results.csv").exists()


@pytest.mark.slow
def test_full_submit_solves_to_proven_optimum(monkeypatch, outputs_dir, record_property):
    """Unpatched 300 s limit. At the frozen 10:00 start this fleet cannot cover
    every block (measured: "Optimal solution found - covered 24 of 26
    block-days, no bus for day 0: 6684, 5673"), so the check is that the solve
    finishes proved, not that it covers everything."""
    at, status, elapsed = _submit(monkeypatch, outputs_dir, time_limit=None,
                                  run_timeout=1200)
    record_property("submit_seconds", round(elapsed, 1))
    print(f"\nFull Submit took {elapsed:.1f}s: {status}")
    assert is_solved(status) and status.startswith("Optimal"), status
    assert "block-days" in status
    assert _metric(at, "Monthly bill").startswith("$")
