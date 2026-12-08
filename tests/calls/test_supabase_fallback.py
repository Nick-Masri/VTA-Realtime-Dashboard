import pytest

st = pytest.importorskip("streamlit")
import pandas as pd  # noqa: E402

from calls import supa_select  # noqa: E402


def _row(hours_ago):
    ts = pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=hours_ago)
    return [{"created_at": ts.isoformat()}]


# ---------------------------------------------------------------- _use_demo
@pytest.mark.parametrize("setting", ["on", "true", "1", "yes", "ON", " On "])
def test_demo_mode_on_always_simulates(set_secrets, setting):
    set_secrets(DEMO_MODE=setting)
    assert supa_select._use_demo(_row(0)) is True


@pytest.mark.parametrize("setting", ["off", "false", "0", "no", "OFF"])
def test_demo_mode_off_never_simulates(set_secrets, setting):
    set_secrets(DEMO_MODE=setting)
    assert supa_select._use_demo(_row(1000)) is False
    assert supa_select._use_demo(None) is False
    assert supa_select._use_demo([]) is False


def test_auto_fresh_data_is_live(set_secrets):
    set_secrets(DEMO_MODE="auto")
    assert supa_select._use_demo(_row(1)) is False


def test_auto_stale_data_is_simulated(set_secrets):
    set_secrets(DEMO_MODE="auto")
    assert supa_select._use_demo(_row(25)) is True


def test_auto_just_inside_the_window_is_live(set_secrets):
    set_secrets(DEMO_MODE="auto")
    assert supa_select._use_demo(_row(23)) is False


@pytest.mark.parametrize("data", [None, [], [{"no_created_at": 1}]])
def test_auto_empty_or_unreadable_data_is_simulated(set_secrets, data):
    set_secrets(DEMO_MODE="auto")
    assert supa_select._use_demo(data) is True


def test_missing_setting_means_auto():
    # conftest installs empty secrets
    assert supa_select._use_demo(_row(1)) is False
    assert supa_select._use_demo(_row(48)) is True


# ---------------------------------------------------------------- _describe
def test_describe_timeout():
    out = supa_select._describe(Exception("The read operation timed out"))
    assert "longer than 30s" in out and "index" in out


def test_describe_timeout_keyword():
    assert "longer than" in supa_select._describe(Exception("ReadTimeout: slow"))


@pytest.mark.parametrize("msg", [
    "[Errno -2] Name or service not known",
    "nodename nor servname provided, or not known",
    "Temporary failure in name resolution",
])
def test_describe_dns(msg):
    assert "hostname does not resolve" in supa_select._describe(Exception(msg))


def test_describe_cloudflare_521():
    out = supa_select._describe(Exception("{'code': 521, 'message': 'Web server is down'}"))
    assert "HTTP 521" in out


def test_describe_5xx_code_is_preserved():
    assert "HTTP 502" in supa_select._describe(Exception("{'code': 502}"))


def test_describe_web_server_down_without_code_defaults_to_521():
    assert "HTTP 521" in supa_select._describe(Exception("Web server is down"))


def test_describe_html_page_is_not_echoed():
    page = "<html><head><title>x</title></head><body>" + "boom " * 100 + "</body></html>"
    out = supa_select._describe(Exception(page))
    assert out == "the host returned an error page instead of data"
    assert "<" not in out


def test_describe_truncates_long_text():
    out = supa_select._describe(Exception("x" * 400))
    assert out == "x" * 160 + "..."


def test_describe_short_text_passes_through_with_whitespace_collapsed():
    assert supa_select._describe(Exception("bad\n  thing")) == "bad thing"


def test_describe_exactly_160_is_not_truncated():
    assert supa_select._describe(Exception("y" * 160)) == "y" * 160


# ------------------------------------------------------------------- _fetch
def test_fetch_returns_none_and_notes_one_deduplicated_issue(monkeypatch, issues):
    def boom():
        raise RuntimeError("The read operation timed out")

    monkeypatch.setattr(supa_select, "setup_client", boom)
    assert supa_select._fetch(lambda sb: sb) is None
    assert supa_select._fetch(lambda sb: sb) is None
    assert len(issues) == 1
    assert issues[0].startswith("Supabase unavailable: ")
    assert "longer than" in issues[0]


def test_fetch_with_missing_secrets_degrades_not_raises(issues):
    # real setup_client against empty secrets -> KeyError inside _fetch's try
    assert supa_select._fetch(lambda sb: sb) is None
    assert len(issues) == 1


def test_fetch_returns_query_data(monkeypatch, issues):
    class Q:
        data = [{"a": 1}]

        def execute(self):
            return self

    monkeypatch.setattr(supa_select, "setup_client", lambda: object())
    assert supa_select._fetch(lambda sb: Q()) == [{"a": 1}]
    assert issues == []


def test_public_query_falls_back_to_mock_when_unreachable(monkeypatch):
    from calls import demo_state

    monkeypatch.setattr(supa_select, "setup_client",
                        lambda: (_ for _ in ()).throw(RuntimeError("down")))
    df = supa_select.supabase_soc()
    assert df is not None and len(df) > 0
    assert "fleet" in demo_state.simulated_sources()
