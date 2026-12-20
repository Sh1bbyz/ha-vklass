"""Offline tests for diagnostics, the set_care_day service and the buttons. Invented data only."""

from __future__ import annotations

import importlib
import logging
import pathlib
import sys
import types
from datetime import timedelta
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _fakeha
from _fakeaio import run_tests

_fakeha.install()

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = "vklass_under_test_platforms"
_pkg = types.ModuleType(PKG)
_pkg.__path__ = [str(ROOT / "custom_components" / "vklass")]
sys.modules[PKG] = _pkg
# diagnostics, services and button do `from . import VklassConfigEntry`; avoid importing the real __init__.
_pkg.VklassConfigEntry = object  # type: ignore[attr-defined]
# entity.py needs Home Assistant base classes the stub does not model; replace it.
sys.modules[f"{PKG}.entity"] = types.SimpleNamespace(  # type: ignore[assignment]
    VklassChildEntity=type("VklassChildEntity", (), {}),
    async_add_child_entities=lambda *a, **k: None,
)

api = importlib.import_module(f"{PKG}.api")
diagnostics = importlib.import_module(f"{PKG}.diagnostics")
services = importlib.import_module(f"{PKG}.services")
models = importlib.import_module(f"{PKG}.models")
button = importlib.import_module(f"{PKG}.button")
coordinator_module = importlib.import_module(f"{PKG}.coordinator")
HomeAssistantError = sys.modules["homeassistant.exceptions"].HomeAssistantError
Unauthorized = sys.modules["homeassistant.exceptions"].Unauthorized


# ── diagnostics ──────────────────────────────────────────────────────────────
async def test_diagnostics_redacts_credentials_and_omits_names_and_ids():
    entry = SimpleNamespace(
        data={
            "username": "test-user",
            "password": "test-pass",
            "cookie": "TEST-COOKIE",
            "auth_method": "password",
            "discovered_school_ids": {"111111": [222222]},
            "known_children": {"111111": "Test Child A"},
        },
        options={"school_ids": {"111111": 222222}},
        runtime_data=SimpleNamespace(
            data=SimpleNamespace(
                children={
                    "111111": models.ChildData(
                        name="Test Child A",
                        id=111111,
                        school_id=222222,
                        calendar_events=[{"title": "x"}],
                    )
                },
                news=[1, 2],
                scoreboard={"b": 1, "a": 2},
            )
        ),
    )
    result = await diagnostics.async_get_config_entry_diagnostics(None, entry)
    text = repr(result)
    for secret in (
        "test-user",
        "test-pass",
        "TEST-COOKIE",
        "Test Child A",
        "111111",
        "222222",
    ):
        assert secret not in text, secret
    assert result["school_ids_configured"] == 1
    assert result["school_ids_discovered"] == 1
    assert result["children_remembered"] == 1
    assert result["children"] == [
        {
            "has_school_id": True,
            "fields_with_data": ["calendar_events", "id", "name", "school_id"],
        }
    ]
    assert result["news_items"] == 2
    assert result["scoreboard_keys"] == ["a", "b"]


# ── services ─────────────────────────────────────────────────────────────────
class _Client:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple] = []
        self.error = error

    async def set_care_day(self, *args):
        self.calls.append(args)
        if self.error:
            raise self.error


def _coordinator(client: _Client):
    """The real coordinator object, built without Home Assistant (no __init__)."""
    coordinator = coordinator_module.VklassCoordinator.__new__(
        coordinator_module.VklassCoordinator
    )
    coordinator.client = client
    coordinator.data = SimpleNamespace(children={"111111": models.ChildData(id=111111)})
    coordinator.refreshed = 0

    async def refresh() -> None:
        coordinator.refreshed += 1

    coordinator.async_request_refresh = refresh
    return coordinator


def _hass(coordinator, *, user=None, loaded=True):
    state = sys.modules["homeassistant.config_entries"].ConfigEntryState
    entry = SimpleNamespace(
        state=state.LOADED if loaded else state.NOT_LOADED, runtime_data=coordinator
    )

    async def get_user(user_id):
        return user

    return SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda domain: [entry]),
        auth=SimpleNamespace(async_get_user=get_user),
    )


def _call(user_id=None, student_id=111111):
    return SimpleNamespace(
        context=SimpleNamespace(user_id=user_id),
        data={
            "student_id": student_id,
            "school_id": 222222,
            "date": "2026-01-05",
            "start": "07:00",
            "end": "16:00",
            "on_leave": False,
            "message": "",
        },
    )


async def test_service_runs_for_a_system_call_and_refreshes():
    coordinator = _coordinator(_Client())
    await services._handle_set_care_day(_hass(coordinator), _call())
    assert len(coordinator.client.calls) == 1
    assert coordinator.refreshed == 1


async def test_service_rejects_a_non_admin_user():
    coordinator = _coordinator(_Client())
    hass = _hass(coordinator, user=SimpleNamespace(is_admin=False))
    try:
        await services._handle_set_care_day(hass, _call(user_id="u1"))
    except Unauthorized:
        pass
    else:
        raise AssertionError("expected Unauthorized")
    assert coordinator.client.calls == []


async def test_service_allows_an_admin_user():
    coordinator = _coordinator(_Client())
    hass = _hass(coordinator, user=SimpleNamespace(is_admin=True))
    await services._handle_set_care_day(hass, _call(user_id="u1"))
    assert len(coordinator.client.calls) == 1


async def test_service_unknown_student_raises_a_translated_error():
    coordinator = _coordinator(_Client())
    try:
        await services._handle_set_care_day(
            _hass(coordinator), _call(student_id=999999)
        )
    except HomeAssistantError as err:
        assert err.translation_key == "student_not_found"
        assert err.translation_domain == "vklass"
    else:
        raise AssertionError("expected HomeAssistantError")


async def test_service_connection_error_is_translated_with_the_reason():
    coordinator = _coordinator(_Client(api.VklassConnectionError("boom")))
    try:
        await services._handle_set_care_day(_hass(coordinator), _call())
    except HomeAssistantError as err:
        assert err.translation_key == "set_care_day_failed"
        assert err.translation_placeholders == {"error": "boom"}
    else:
        raise AssertionError("expected HomeAssistantError")
    assert coordinator.refreshed == 0


# ── buttons ──────────────────────────────────────────────────────────────────
def _absence_button(result=None, error: Exception | None = None):
    class _C:
        refreshed = 0

        async def async_report_absence_today(self, student_id):
            if error:
                raise error
            return result

        async def async_request_refresh(self):
            self.refreshed += 1

    obj = button.VklassReportAbsenceButton.__new__(button.VklassReportAbsenceButton)
    obj.coordinator = _C()
    obj._child_key = "111111"
    obj.child = models.ChildData(id=111111)
    return obj


async def test_absence_button_refreshes_after_success():
    obj = _absence_button(result=models.AbsenceReportResult.REPORTED)
    await obj.async_press()
    assert obj.coordinator.refreshed == 1


async def test_absence_button_maps_errors_to_translated_errors():
    cases = [
        (api.VklassAuthError("x"), "login_rejected"),
        (api.VklassConnectionError("x"), "absence_report_failed"),
    ]
    for error, key in cases:
        try:
            await _absence_button(error=error).async_press()
        except HomeAssistantError as err:
            assert err.translation_key == key, key
        else:
            raise AssertionError(key)
    try:
        await _absence_button(
            result=models.AbsenceReportResult.ALREADY_ABSENT
        ).async_press()
    except HomeAssistantError as err:
        assert err.translation_key == "absence_already_reported"
    else:
        raise AssertionError("already_absent")


async def test_update_button_refreshes():
    class _C:
        refreshed = 0

        async def async_request_refresh(self):
            self.refreshed += 1

    obj = button.VklassUpdateButton.__new__(button.VklassUpdateButton)
    obj.coordinator = _C()
    await obj.async_press()
    assert obj.coordinator.refreshed == 1


# ── coordinator: session expiry, translated errors, thin setup ──────────────
def _bare_coordinator():
    coordinator = coordinator_module.VklassCoordinator.__new__(
        coordinator_module.VklassCoordinator
    )
    coordinator.hass = object()
    coordinator.reauth_started = 0
    coordinator.config_entry = SimpleNamespace(
        async_start_reauth=lambda hass: setattr(
            coordinator, "reauth_started", coordinator.reauth_started + 1
        ),
    )
    coordinator._issue_id = "session_expired_test"
    coordinator._expired_logged = False
    coordinator._keepalive_interval = coordinator_module.KEEPALIVE_INTERVAL
    coordinator._keepalive_unsub = None
    return coordinator


class _LogCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


async def test_session_expired_logs_once_but_keeps_the_repairs_issue_and_reauth():
    coordinator = _bare_coordinator()
    capture = _LogCapture()
    logger = logging.getLogger(coordinator_module.__name__)
    logger.addHandler(capture)
    try:
        for _ in range(3):
            coordinator._session_expired()
    finally:
        logger.removeHandler(capture)
    assert len(capture.messages) == 1
    assert coordinator.reauth_started == 3
    issues = sys.modules["homeassistant.helpers.issue_registry"].recorded
    assert ("create", "session_expired_test") in issues


async def test_a_working_refresh_removes_the_issue_and_allows_a_new_warning():
    coordinator = _bare_coordinator()
    coordinator._session_expired()
    coordinator._session_ok()
    assert coordinator._expired_logged is False
    assert ("delete", "session_expired_test") in sys.modules[
        "homeassistant.helpers.issue_registry"
    ].recorded


async def test_update_errors_are_translated():
    coordinator = _bare_coordinator()
    cases = [
        (api.VklassAuthError("nope"), "login_failed"),
        (api.VklassConnectionError("down"), "update_failed"),
    ]
    for error, key in cases:

        async def fetch(error=error):
            raise error

        coordinator._async_fetch = fetch
        try:
            await coordinator._async_update_data()
        except HomeAssistantError as err:
            assert err.translation_key == key
            assert err.translation_placeholders == {"error": str(error)}
        else:
            raise AssertionError(key)


async def test_options_listener_reloads_only_when_options_changed():
    coordinator = _bare_coordinator()
    coordinator.applied_options = {"a": 1}
    reloaded: list[str] = []

    async def reload(entry_id):
        reloaded.append(entry_id)

    hass = SimpleNamespace(config_entries=SimpleNamespace(async_reload=reload))
    same = SimpleNamespace(options={"a": 1}, entry_id="e1")
    changed = SimpleNamespace(options={"a": 2}, entry_id="e1")
    await coordinator._async_options_updated(hass, same)
    assert reloaded == []
    await coordinator._async_options_updated(hass, changed)
    assert reloaded == ["e1"]


async def test_async_start_registers_timers_and_listener_for_unload():
    coordinator = _bare_coordinator()
    coordinator.cancel_boundary = lambda: None
    unloads: list[object] = []
    entry = SimpleNamespace(
        async_on_unload=unloads.append,
        add_update_listener=lambda listener: lambda: None,
    )
    coordinator.async_start(entry)
    assert len(unloads) == 6


class _LightClient:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    async def get_scoreboard(self) -> dict[str, int]:
        if self.error:
            raise self.error
        return {"messages": 3, "notifications": 1}

    async def get_news(self, days: int = 3) -> list[dict[str, str]]:
        return [{"title": "Test news", "published": "2026-12-04", "intro": "x"}]


def _light_coordinator(error: Exception | None = None, cookie: bool = False):
    coordinator = _bare_coordinator()
    coordinator.client = _LightClient(error)
    coordinator.config_entry.data = {"cookie": "TEST-COOKIE"} if cookie else {}
    coordinator._keepalive_paused = lambda: False
    coordinator._skip_on_weekend = lambda now: False
    coordinator.data = models.VklassData(
        children={},
        news=[],
        news_summary=models.NewsSummary(count=0, articles=[], latest_text=""),
        scoreboard={},
    )
    pushed: list[object] = []
    coordinator.async_update_listeners = lambda: pushed.append(coordinator.data)
    coordinator._session_ok = lambda: None
    coordinator.archived = []
    coordinator._archive_news = coordinator.archived.append
    coordinator.news_archive = SimpleNamespace(
        settings=SimpleNamespace(lookback_days=3)
    )
    return coordinator, pushed


async def test_light_refresh_updates_scoreboard_and_news():
    coordinator, pushed = _light_coordinator()
    await coordinator.async_keepalive()
    assert coordinator.data.scoreboard == {"messages": 3, "notifications": 1}
    assert coordinator.data.news_summary.count == 1
    assert pushed == [coordinator.data]
    assert coordinator.archived == [coordinator.data.news]


async def test_light_refresh_failure_keeps_old_data():
    coordinator, pushed = _light_coordinator(api.VklassConnectionError("down"))
    await coordinator.async_keepalive()
    assert coordinator.data.scoreboard == {}
    assert pushed == []


async def test_light_refresh_with_expired_cookie_starts_reauth():
    coordinator, pushed = _light_coordinator(api.VklassAuthError("gone"), cookie=True)
    await coordinator.async_keepalive()
    assert coordinator.reauth_started == 1
    assert pushed == []


def test_keepalive_interval_change_restarts_the_timer():
    coordinator = _bare_coordinator()
    started: list[int] = []
    coordinator._start_keepalive = lambda: started.append(1)
    coordinator.async_set_keepalive_interval(coordinator_module.KEEPALIVE_INTERVAL)
    assert started == []
    coordinator.async_set_keepalive_interval(timedelta(minutes=30))
    assert started == [1]
    assert coordinator._keepalive_interval == timedelta(minutes=30)


def test_care_issue_appears_after_two_days_and_goes_away():
    from datetime import datetime as dt

    coordinator = _bare_coordinator()
    coordinator._care_issue_id = "care_test"
    coordinator._care_failing_since = None
    saved: list[dict] = []
    coordinator.config_entry.data = {}

    def update_entry(entry, data):
        entry.data = data
        saved.append(data)

    coordinator.hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_update_entry=update_entry)
    )
    issues = sys.modules["homeassistant.helpers.issue_registry"].recorded
    issues.clear()
    start = dt(2026, 12, 1, 7, 0)
    coordinator._care_failed(start)
    coordinator._care_failed(start + timedelta(days=1))
    assert ("create", "care_test") not in issues
    coordinator._care_failed(start + timedelta(days=2))
    assert ("create", "care_test") in issues
    # The start of the failure was saved once, so a restart keeps counting from it
    assert saved[0] == {"care_failing_since": "2026-12-01T07:00:00"}
    coordinator._care_ok()
    assert ("delete", "care_test") in issues
    assert coordinator._care_failing_since is None
    assert saved[-1] == {}
    assert len(saved) == 2


def test_light_refresh_runs_once_a_day_on_weekends():
    from datetime import datetime as dt

    coordinator = _bare_coordinator()
    coordinator._weekend_refresh_day = None
    friday = dt(2026, 12, 11, 8, 0)
    saturday_morning = dt(2026, 12, 12, 11, 0)
    saturday_noon = dt(2026, 12, 12, 12, 0)
    saturday_later = dt(2026, 12, 12, 13, 0)
    sunday_noon = dt(2026, 12, 13, 12, 0)
    assert coordinator._skip_on_weekend(friday) is False
    assert coordinator._skip_on_weekend(saturday_morning) is True
    assert coordinator._skip_on_weekend(saturday_noon) is False
    assert coordinator._skip_on_weekend(saturday_later) is True
    assert coordinator._skip_on_weekend(sunday_noon) is False


if __name__ == "__main__":
    run_tests(globals())
