"""Tracks which parts of the portal are running on simulated data.

The flags live in a cache_resource store rather than in module globals.
Every mark() below is called from inside an @st.cache_data function body,
which Streamlit skips entirely on a cache hit, so the flags have to share
the data cache's lifetime. Module globals do not: Streamlit drops a changed
source file from sys.modules and re-imports it while cached values keyed on
unchanged function source survive, which reset the flags underneath the
cached simulated data. The portal then served mock telemetry with the
disclosure switched off, captioned "Last accessed Proterra and Swiftly
data" - the opposite of what it was showing. A push that changes any file
is enough to trigger it; the file need not be this one.
"""

import streamlit as st

_LABELS = {
    'fleet': 'vehicle telemetry',
    'chargers': 'charger sessions',
    'weather': 'weather',
}


@st.cache_resource(show_spinner=False)
def _store():
    return {'state': {key: False for key in _LABELS}, 'issues': []}


def mark(source):
    _store()['state'][source] = True


# Integration failures worth showing the operator. Collected rather than
# printed at the call site: those sit inside cached functions, so Streamlit
# replays them once per call site per rerun, which is how the same "Supabase
# unavailable" line ended up on the page twice.
def note_issue(message):
    message = str(message)
    issues = _store()['issues']
    if message not in issues:
        issues.append(message)


def begin_run():
    """Clear last run's failures.

    An integration that has recovered should stop being reported. These are
    re-noted by whatever fails during this run, unlike the simulated-source
    flags above, which stay set deliberately so the disclosure cannot
    disappear while synthetic data is still on screen.
    """
    _store()['issues'].clear()


def forced():
    """DEMO_MODE set on in secrets: a sample depot shown on purpose.

    Then the feeds failing is expected, not news, and the VTA-specific tabs
    are hidden so a visiting agency sees only the charging plan.
    """
    try:
        setting = str(st.secrets.get("DEMO_MODE", "auto")).strip().lower()
    except Exception:
        return False
    return setting in ('on', 'true', '1', 'yes')


def render_issues():
    if forced():
        return
    for message in _store()['issues']:
        st.warning(message)


def simulated_sources():
    return [key for key, on in _store()['state'].items() if on]


def any_simulated():
    return any(_store()['state'].values())


def render_banner():
    """One deliberate notice, rather than a caption per failed integration.

    Deliberately does not enumerate which sources fell back. Doing so meant
    waiting for every tab body to report before the wording was final, which
    put the disclosure at the very bottom of the script - the one element that
    must not be the last thing to appear.
    """
    if not any_simulated():
        return

    st.info(
        "**Demonstration mode** — the fleet and charger data here are "
        "simulated, so the plans below are for a sample depot. With your "
        "fleet's data connected, the same planner runs on your buses.",
        icon=":material/science:",
    )
