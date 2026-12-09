import streamlit as st
st.set_page_config(page_title="ChargeOpt", page_icon="⚡", layout="wide")
from page_files.dashboard import dashboard
from page_files.history import show_history
from page_files.vehicles import show_vehicles
from components.optimization import opt_form
from page_files.energy_cons import show_energy_cons
from calls import demo_state
from calls.bundled import active_info

PLAN_TAB = "Charging plan"
# VTA's live-operations views. Hidden in a forced demo, where a visiting
# agency should see the planner rather than another fleet's telemetry.
FLEET_TABS = ["Dashboard", "Vehicles", "History", "Energy predictions"]


def main():
    st.title("ChargeOpt")
    st.caption("Charging plans for electric bus depots")

    # Drop last run's failures before touching anything, so a feed that has
    # since recovered stops being reported.
    demo_state.begin_run()

    # Touch the shared feeds first so the disclosure can be rendered above the
    # tabs. These are cached, so the dashboard reuses the same results.
    try:
        active_info()
    except Exception:
        pass
    demo_state.render_banner()
    demo_state.render_issues()

    labels = [PLAN_TAB] if demo_state.forced() else [PLAN_TAB] + FLEET_TABS
    # A key makes the selection survive reruns: without it every button
    # press (a sample depot, Submit) snapped back to the first tab.
    tabs = dict(zip(labels, st.tabs(labels, key="main_tab")))

    with tabs[PLAN_TAB]:
        opt_form()
    if "Dashboard" in tabs:
        with tabs["Dashboard"]:
            dashboard()
        with tabs["Vehicles"]:
            show_vehicles()
        with tabs["History"]:
            show_history()
        with tabs["Energy predictions"]:
            show_energy_cons()


if __name__ == "__main__":
    main()
