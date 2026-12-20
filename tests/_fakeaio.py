"""Shared offline fakes for the aiohttp-based VklassClient, used by several test files.

Not a test module itself (no test_ functions), so pytest collects nothing extra here.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import MappingProxyType, SimpleNamespace, TracebackType
from typing import Any, Self

import yarl


class _FakeContent:
    """A fake aiohttp StreamReader that hands out the body in small chunks."""

    def __init__(self, body: bytes, chunk_size: int) -> None:
        self._body = body
        self._chunk_size = chunk_size

    async def read(self, n: int = -1) -> bytes:  # like aiohttp: only one chunk per call
        return self._body[: min(self._chunk_size, n if n >= 0 else len(self._body))]

    async def iter_chunked(self, n: int):
        for i in range(0, len(self._body), self._chunk_size):
            yield self._body[i : i + self._chunk_size]


class FakeResp:
    """A fake aiohttp.ClientResponse. Usable as `async with session.request(...) as resp:`."""

    def __init__(
        self,
        status: int = 200,
        text: str = "",
        headers: dict[str, Any] | None = None,
        body: bytes | None = None,
        chunk_size: int = 4,
        url: str = "https://custodian.vklass.se/",
    ) -> None:
        self.status = status
        self.url = yarl.URL(url)
        self._text = text
        self.headers = headers or {}
        self.content = _FakeContent(
            body if body is not None else text.encode(), chunk_size
        )

    async def read(self) -> bytes:
        return self._text.encode()

    async def text(self) -> str:
        return self._text

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        return False


class FakeCookieJar:
    """A fake aiohttp.CookieJar: enough for VklassClient's own use of it."""

    def __init__(self) -> None:
        self.cleared = False
        self._cookies: dict[str, str] = {}

    def clear(self) -> None:
        self.cleared = True
        self._cookies.clear()

    def update_cookies(self, cookies: Any, response_url: Any = None) -> None:
        items = cookies.items() if hasattr(cookies, "items") else cookies
        for name, morsel in items:
            self._cookies[name] = morsel.value if hasattr(morsel, "value") else morsel

    def filter_cookies(self, url: Any = None) -> dict[str, SimpleNamespace]:
        return {
            name: SimpleNamespace(value=value) for name, value in self._cookies.items()
        }


class FakeSession:
    """A fake aiohttp.ClientSession. Subclass and override respond(), or set it directly."""

    def __init__(self, respond: Callable[..., FakeResp] | None = None) -> None:
        # Read-only, like aiohttp's CIMultiDictProxy: code must not mutate it.
        self.headers: MappingProxyType[str, str] = MappingProxyType({})
        self.cookie_jar = FakeCookieJar()
        self.calls: list[dict[str, Any]] = []
        self._respond = respond

    def get(self, url: str, **kw: Any) -> FakeResp:
        return self.request("GET", url, **kw)

    def request(self, method: str, url: str, **kw: Any) -> FakeResp:
        self.calls.append({"method": method, "url": url, **kw})
        return self.respond(method, url, **kw)

    def respond(self, method: str, url: str, **kw: Any) -> FakeResp:
        if self._respond is not None:
            return self._respond(method, url, **kw)
        raise NotImplementedError("override respond() or pass a respond callable")


def run(coro: Any) -> Any:
    """Run a coroutine (or pass through a plain value) for a test body."""
    if asyncio.iscoroutine(coro):
        return asyncio.run(coro)
    return coro


def run_tests(test_globals: dict[str, Any]) -> None:
    """Run every test_* callable in test_globals, awaiting it if it is a coroutine function."""
    tests = [
        value
        for name, value in sorted(test_globals.items())
        if name.startswith("test_")
    ]
    for test in tests:
        run(test())
        print(f"ok  {test.__name__}")
    print(f"{len(tests)} tests passed")
