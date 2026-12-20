"""An account without care gets HTTP 403 on the care schedule. That is not an expired session."""

from __future__ import annotations

import importlib
import pathlib
import sys
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = "vklass_under_test"
if PKG not in sys.modules:
    _pkg = types.ModuleType(PKG)
    _pkg.__path__ = [str(ROOT / "custom_components" / "vklass")]
    sys.modules[PKG] = _pkg
api = importlib.import_module(f"{PKG}.api")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _fakeaio import FakeResp, FakeSession


def _session(status_by_path: dict[str, int]) -> FakeSession:
    def respond(method: str, url: str, **kw: object) -> FakeResp:
        for path, status in status_by_path.items():
            if path in url:
                return FakeResp(status=status, text="")
        return FakeResp(status=200, text="[]")

    return FakeSession(respond)


async def test_cookie_account_without_care_is_not_an_auth_error() -> None:
    session = _session({"/CareSchedule/": 403})
    client = api.VklassClient(session, cookie="test-cookie")  # type: ignore[arg-type]
    with pytest.raises(api.VklassNotAvailableError):
        await client.get_care_schedule()
    with pytest.raises(api.VklassNotAvailableError):
        await client.get_care_days(api.date(2026, 12, 14))


async def test_password_account_without_care_does_not_sign_in_again() -> None:
    session = _session({"/CareSchedule/": 403})
    client = api.VklassClient(session, "test-user", "test-pass")  # type: ignore[arg-type]
    client._authenticated = True
    with pytest.raises(api.VklassNotAvailableError):
        await client.get_care_schedule()
    assert len(session.calls) == 1


async def test_expired_cookie_elsewhere_still_needs_reauth() -> None:
    session = _session({"/Home/Welcome": 403})
    client = api.VklassClient(session, cookie="test-cookie")  # type: ignore[arg-type]
    with pytest.raises(api.VklassAuthError):
        await client._request("GET", api.HOME_URL)


async def test_redirect_on_care_page_is_still_a_session_problem() -> None:
    session = _session({"/CareSchedule/": 302})
    client = api.VklassClient(session, cookie="test-cookie")  # type: ignore[arg-type]
    with pytest.raises(api.VklassAuthError):
        await client.get_care_schedule()
