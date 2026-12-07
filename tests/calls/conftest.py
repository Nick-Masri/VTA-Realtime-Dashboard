"""Fixtures shared by the unit tests for calls/, mocks and page helpers.

Every test here gets empty secrets, empty Streamlit caches and a fresh
demo_state store, so nothing leaks between tests or reaches the network.
"""
import importlib.util

import pandas as pd
import pytest

# Without Streamlit (the package job) the modules here would skip anyway, but
# a conftest cannot importorskip, so collection is skipped for the directory.
if importlib.util.find_spec("streamlit") is None:
    collect_ignore_glob = ["test_*.py"]
    st = None
else:
    import streamlit as st

FROZEN = pd.Timestamp("2026-12-02 10:00", tz="US/Pacific")  # a Wednesday


def _clear_caches():
    st.cache_data.clear()
    st.cache_resource.clear()


@pytest.fixture(autouse=True)
def clean_streamlit(monkeypatch):
    """No secrets, no cached values, fresh demo_state flags and issues."""
    _clear_caches()
    monkeypatch.setattr(st, "secrets", {})
    yield
    _clear_caches()


@pytest.fixture
def set_secrets(monkeypatch):
    def _set(**values):
        monkeypatch.setattr(st, "secrets", dict(values))
    return _set


@pytest.fixture
def issues():
    from calls import demo_state
    return demo_state._store()["issues"]


@pytest.fixture
def frozen_clock(monkeypatch):
    """Pin the simulated fleet's clock to a fixed weekday 10:00 Pacific."""
    from calls import supabase_mock

    monkeypatch.setattr(supabase_mock, "_now_pacific", lambda: FROZEN)
    monkeypatch.setattr(pd.Timestamp, "now",
                        classmethod(lambda cls, tz=None: FROZEN if tz is None
                                    else FROZEN.tz_convert(tz)))
    return FROZEN
