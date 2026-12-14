"""The sign-in redirect is followed only when needed, and no second sign-in right after success."""

from __future__ import annotations

import importlib
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = "vklass_under_test_redirect"
_pkg = types.ModuleType(PKG)
_pkg.__path__ = [str(ROOT / "custom_components" / "vklass")]
sys.modules[PKG] = _pkg

api = importlib.import_module(f"{PKG}.api")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _fakeaio import FakeResp, FakeSession, run_tests


class SignInSession(FakeSession):
    def __init__(self):
        super().__init__()
        self.gets: list[str] = []

    def respond(self, method, url, **kw):
        if method == "GET":
            self.gets.append(url)
            if "signin" in url or url == api.LOGIN_PAGE:
                return FakeResp(
                    status=200,
                    text='<input name="__RequestVerificationToken" type="hidden" value="T" />',
                )
            return FakeResp(status=200, text="")
        return FakeResp(status=302, text="", headers={"Location": "/Home/Welcome"})


class Redirecting(FakeSession):
    def respond(self, method, url, **kw):
        return FakeResp(status=302, text="", headers={})


class RefusedOnce(FakeSession):
    """Refuses the first page request, as if the sign-in redirect were needed."""

    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []
        self.refused = False

    def respond(self, method, url, **kw):
        self.urls.append(url)
        if url.endswith("/Account/Scoreboard") and not self.refused:
            self.refused = True
            return FakeResp(status=302, text="", headers={"Location": "/login"})
        if url.endswith("/Account/Scoreboard"):
            return FakeResp(status=200, text='{"messages": 0, "notifications": 0}')
        return FakeResp(status=200, text="")


async def test_sign_in_redirect_is_not_followed_when_not_needed():
    session = SignInSession()
    client = api.VklassClient(session, "test-user", "test-pass")
    await client.login()
    assert not any(u.endswith("/Home/Welcome") for u in session.gets)
    assert client._pending_redirect is not None


async def test_sign_in_redirect_is_followed_when_the_next_request_is_refused():
    client = api.VklassClient(SignInSession(), "test-user", "test-pass")
    await client.login()
    session = RefusedOnce()
    client._session = session
    assert await client.get_scoreboard() == {"messages": 0, "notifications": 0}
    assert [u.rsplit("/", 2)[-2:] for u in session.urls] == [
        ["Account", "Scoreboard"],
        ["Home", "Welcome"],
        ["Account", "Scoreboard"],
    ]
    assert client._pending_redirect is None


async def test_no_second_sign_in_right_after_success():
    client = api.VklassClient(SignInSession(), "test-user", "test-pass")
    await client.login()

    client._session = Redirecting()
    try:
        await client.get_children()
    except api.VklassConnectionError:
        return
    raise AssertionError("expected VklassConnectionError, not a second sign-in")


if __name__ == "__main__":
    run_tests(globals())
