"""Headless harness for the Streamlit portal (`main.py`) via AppTest.

Everything here imports Streamlit lazily, so the package job (no Streamlit)
can still import this conftest and simply skip the modules beside it.

What the fixtures pin, and why:

* **Threads.** The Energy tab scores ~300 (coach, miles) pairs through the
  MAPIE/HistGradientBoosting model. Under OpenMP's default of one thread per
  core, that predict call took 23.6 s on a busy 12-core box and 0.25 s with one
  thread. `OMP_NUM_THREADS=1` is set before sklearn loads so a cold page render
  costs seconds, not minutes. (`setdefault`: CI may override it.)
* **Clock.** One frozen instant, Wednesday 2026-12-02 10:00 US/Pacific, for the
  whole app: `pd.Timestamp.now/today` and the `datetime`/`date` names each
  portal module imported. Freezing only the mocks is not enough: the dashboard
  and `get_active_blocks` compare mock timestamps with the real clock, so a
  mock frozen days ago would show every bus offline and no active blocks.
* **Randomness.** The mocks seed NumPy from `hash(str)`, which changes with
  `PYTHONHASHSEED` per process. `PYTHONHASHSEED` cannot be changed from inside
  a running interpreter, so `_rng` is swapped for a CRC32-seeded one.
* **Network.** Every TCP connect, every `requests` call and
  `supabase.create_client` raise, so no test can reach a live feed.
* **Caches.** `st.cache_data` and `st.cache_resource` are process-global (they
  also hold `demo_state`'s disclosure flags), so they are cleared before each
  fresh AppTest session.
"""

import datetime as _dt
import os
import socket
import types
import zlib
from pathlib import Path

import pytest

os.environ.setdefault("OMP_NUM_THREADS", "1")

REPO = Path(__file__).resolve().parents[2]
MAIN = str(REPO / "main.py")

# Wednesday, mid-morning service: some buses out, some charging, some idle.
FROZEN_PACIFIC = "2026-12-02 10:00"

# Every key in .streamlit/secrets.toml.example, with nothing real in it.
DUMMY_SECRETS = {
    "SUPABASE_URL": "https://dummy-project.supabase.co",
    "SUPABASE_KEY": "dummy-supabase-key",
    "SWIFTLY_AUTH": "dummy-swiftly-key",
    "CHARGEPOINT_KEY": "dummy-chargepoint-key",
    "CHARGEPOINT_PASSWD": "dummy-chargepoint-password",
    "EMAIL": "nobody@example.com",
    "EMAIL_PASSWD": "dummy-email-password",
    "VISUAL_CROSSING_KEY": "dummy-weather-key",
}

# What the page can boot on today without crashing: every feed configured
# except ChargePoint (whose credentials-present path crashes offline, see
# test_boot.py), so chargers take the documented mock fallback.
BOOTABLE_SECRETS = {k: v for k, v in DUMMY_SECRETS.items()
                    if not k.startswith("CHARGEPOINT")}

SUBMIT_KEY = "FormSubmitter:Optimization Form-Submit"


class NetworkBlocked(OSError):
    pass


def _blocked(*args, **kwargs):
    raise NetworkBlocked("network access is blocked in app tests")


def _frozen_clock(monkeypatch):
    import pandas as pd

    pacific = pd.Timestamp(FROZEN_PACIFIC, tz="US/Pacific")
    naive_local = pacific.tz_localize(None)

    def ts_now(cls, tz=None):
        return pacific.tz_convert(tz) if tz is not None else naive_local

    def ts_today(cls, tz=None):
        return ts_now(cls, tz)

    monkeypatch.setattr(pd.Timestamp, "now", classmethod(ts_now))
    monkeypatch.setattr(pd.Timestamp, "today", classmethod(ts_today))

    local_dt = naive_local.to_pydatetime()

    class FrozenDatetime(_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return local_dt
            return pacific.to_pydatetime().astimezone(tz)

        @classmethod
        def today(cls):
            return local_dt

        @classmethod
        def utcnow(cls):
            return pacific.tz_convert("UTC").tz_localize(None).to_pydatetime()

    class FrozenDate(_dt.date):
        @classmethod
        def today(cls):
            return local_dt.date()

    # `from datetime import datetime/date` bindings in the portal.
    import helper
    import chargeopt.optimization
    import calls.supa_select
    import components.active_blocks
    import components.block_history
    import components.consumption_model
    import page_files.vehicles

    for module in (helper, chargeopt.optimization, calls.supa_select,
                   components.active_blocks, components.block_history,
                   page_files.vehicles):
        monkeypatch.setattr(module, "datetime", FrozenDatetime)
    for module in (helper, components.consumption_model):
        monkeypatch.setattr(module, "date", FrozenDate)

    # `import datetime` then `datetime.date.today()` (weather normals by month).
    import calls.visual_crossing
    frozen_module = types.SimpleNamespace(**{
        name: getattr(_dt, name) for name in dir(_dt) if not name.startswith("__")})
    frozen_module.date = FrozenDate
    frozen_module.datetime = FrozenDatetime
    monkeypatch.setattr(calls.visual_crossing, "datetime", frozen_module)


def _stable_rng(monkeypatch):
    import numpy as np
    import calls.chargepoint_mock
    import calls.supabase_mock

    def rng(seed_source):
        return np.random.default_rng(zlib.crc32(str(seed_source).encode()))

    monkeypatch.setattr(calls.supabase_mock, "_rng", rng)
    monkeypatch.setattr(calls.chargepoint_mock, "_rng", rng)


def _block_network(monkeypatch):
    import requests
    import supabase
    import calls.supa_select

    def guarded_connect(self, address, *args, **kwargs):
        if self.family in (socket.AF_INET, socket.AF_INET6):
            _blocked()
        return _real_connect(self, address, *args, **kwargs)

    _real_connect = socket.socket.connect
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "create_connection", _blocked)

    def requests_blocked(*args, **kwargs):
        raise requests.ConnectionError("network access is blocked in app tests")

    monkeypatch.setattr(requests.Session, "request", requests_blocked)
    for verb in ("get", "post", "put", "patch", "delete", "head", "request"):
        monkeypatch.setattr(requests, verb, requests_blocked)
    monkeypatch.setattr(supabase, "create_client", _blocked)
    monkeypatch.setattr(calls.supa_select, "create_client", _blocked)


def clear_streamlit_caches():
    import streamlit as st

    st.cache_data.clear()
    st.cache_resource.clear()


@pytest.fixture(scope="module", autouse=True)
def pinned_portal(request):
    """Pins clock, randomness and network for a whole app test module.

    Module-scoped so a module can share one warm AppTest session. Skips
    silently for anything outside tests/app (autouse only applies here).
    """
    pytest.importorskip("streamlit")
    with pytest.MonkeyPatch.context() as mp:
        # The portal opens data_files/ and ML_models/ by relative path.
        mp.chdir(REPO)
        _frozen_clock(mp)
        _stable_rng(mp)
        _block_network(mp)
        try:
            from threadpoolctl import threadpool_limits
        except ImportError:  # pragma: no cover - sklearn always brings it
            threadpool_limits = None
        clear_streamlit_caches()
        if threadpool_limits is None:
            yield
        else:
            with threadpool_limits(limits=1):
                yield
        clear_streamlit_caches()


@pytest.fixture(scope="module")
def outputs_dir(tmp_path_factory):
    """Where a live Submit writes its run log, instead of chargeopt/outputs/."""
    return tmp_path_factory.mktemp("chargeopt-outputs")


def new_app(secrets=None, timeout=60):
    """A fresh AppTest on main.py with clean caches. Not yet run."""
    from streamlit.testing.v1 import AppTest

    clear_streamlit_caches()
    at = AppTest.from_file(MAIN, default_timeout=timeout)
    for key, value in (secrets or {}).items():
        at.secrets[key] = value
    return at


@pytest.fixture
def fresh_app():
    """Factory: `fresh_app(secrets)` -> an un-run AppTest with empty caches."""
    return new_app


def exception_text(at):
    """Readable summary of the exceptions an AppTest run rendered."""
    lines = []
    for exc in at.exception:
        trace = [line for line in exc.stack_trace if str(REPO) in line]
        lines.append(f"{exc.message}\n  " + "\n  ".join(trace[-4:]))
    return "\n".join(lines)
