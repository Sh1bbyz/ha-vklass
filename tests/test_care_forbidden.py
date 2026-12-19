"""Offline tests: HTTP 403 on the care page means "no care", not a lost session. Invented data only."""

from __future__ import annotations

import importlib
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = "vklass_under_test_care_forbidden"
_pkg = types.ModuleType(PKG)
_pkg.__path__ = [str(ROOT / "custom_components" / "vklass")]
sys.modules[PKG] = _pkg

api = importlib.import_module(f"{PKG}.api")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _fakeaio import FakeResp, FakeSession, run_tests


class StatusSession(FakeSession):
    def __init__(self, status: int):
        super().__init__()
        self.status = status

    def respond(self, method, url, **kw):
        return FakeResp(status=self.status, text="")


async def test_care_403_with_cookie_is_no_care():
    client = api.VklassClient(StatusSession(403), cookie="TEST-COOKIE")
    assert await client.get_care_schedule() == {}


async def test_care_403_with_password_is_no_care_and_no_new_sign_in():
    session = StatusSession(403)
    client = api.VklassClient(session, "user", "pass")
    client._authenticated = True
    assert await client.get_care_schedule() == {}
    assert len(session.calls) == 1


async def test_care_302_with_cookie_is_still_an_expired_session():
    client = api.VklassClient(StatusSession(302), cookie="TEST-COOKIE")
    try:
        await client.get_care_schedule()
    except api.VklassAuthError:
        return
    raise AssertionError("expected VklassAuthError for a redirect to the login page")


async def test_other_pages_still_treat_403_as_expired_cookie():
    client = api.VklassClient(StatusSession(403), cookie="TEST-COOKIE")
    try:
        await client.get_news()
    except api.VklassAuthError:
        return
    raise AssertionError("expected VklassAuthError for 403 outside the care page")


if __name__ == "__main__":
    run_tests(globals())
