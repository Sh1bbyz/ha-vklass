"""Client for the (unofficial) Vklass web endpoints."""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from http.cookies import SimpleCookie
from typing import Any, Final
from urllib.parse import urljoin

import aiohttp
import yarl

from .const import (
    ABSENCE_URL,
    ACCOUNT_SETTINGS_URL,
    AUTH_COOKIE,
    BASE_URL,
    CALENDAR_DAYS,
    CALENDAR_URL,
    CARE_URL,
    CATEGORY_BY_CLASS,
    CATEGORY_BY_EVENT_TYPE,
    CONF_AUTH_METHOD,
    COOKIE_DOMAIN,
    COOKIE_NAME,
    DATA_COOKIE,
    DATA_PASSWORD,
    DATA_USERNAME,
    HOME_URL,
    LOGIN_BACKOFF_MAX,
    LOGIN_BACKOFF_START,
    LOGIN_BLOCK_WINDOW,
    LOGIN_MIN_GAP,
    LOGIN_PAGE,
    LOGIN_SIGNIN,
    MAX_DOWNLOAD_BYTES,
    NEWS_DAYS,
    NEWS_URL,
    REQUEST_TIMEOUT,
    SCOREBOARD_URL,
    USER_AGENT,
)
from .models import AbsenceReportResult

_LOGGER = logging.getLogger(__name__)

TOKEN_RE = re.compile(
    r'<input name="__RequestVerificationToken" type="hidden" value="([^"]*)" />'
)
CHILD_CARD_RE = re.compile(
    r'<div class="vk-student-card">([\s\S.]*?)'
    r"(?:</div>\r\n\t\t\t\t\t\r\n\r\n|</div>\r\n\t\t\t</vkau-swipe>)"
)
NAME_RE: Final = re.compile(r"<h2.*>(.*?)</h2>")
CARETIME_RE = re.compile(
    r'<a class="vk-link" href="#/CareSchedule/Overview">.*?<span class="vk-link__text">(.*?)</span>'
)
CHECK_RE = re.compile(
    r'<div class="vk-flex vk-flex--v-align-center">.*<span class="text-bold">(.*?)</span>.*</div>'
)
ID_RE = re.compile(
    r'<a class="vk-link" href="#/Calendar/Schedule\?date=.*&amp;studentIds=(.*?)">'
)
FOOD_RE = re.compile(
    r'<div class="vk-student-card__day" (?:[^>]*)><h3>([^>]*)</h3>.*?(?=<ul)(.*?(?=</div>))'
)
LI_RE = re.compile(r"<li>(.*?)</li>")
TAG_RE = re.compile(r"<[^>]+>")
NEWS_RE = re.compile(r"news-feed-model', '(\{.*?\})', '")


class VklassAuthError(Exception):
    """Wrong username or password."""


class VklassConnectionError(Exception):
    """Vklass could not be reached or returned unexpected data."""


# One child in the account settings: the hidden StudentId field, then the name in the heading
ACCOUNT_CHILD_RE: Final = re.compile(
    r'name="Children\[\d+\]\.StudentId" value="(\d+)"'
    r'[\s\S]*?<span class="text-hard">([^<]+)</span>'
)


def _ids_by_name(known: Mapping[int, str]) -> dict[str, int]:
    """Look-up from name to student id: full names, and first names when they are unique.

    The welcome page cards show only the first name, the account settings the full name.
    """
    by_name: dict[str, int] = {}
    first_names: dict[str, list[int]] = {}
    for sid, name in known.items():
        clean = name.strip().casefold()
        if not clean:
            continue
        by_name[clean] = sid
        first_names.setdefault(clean.split()[0], []).append(sid)
    for first, sids in first_names.items():
        if len(set(sids)) == 1:
            by_name.setdefault(first, sids[0])
    return by_name


def _id_by_name_prefix(known: Mapping[int, str], name: str) -> int | None:
    """The one known child whose full name starts with the card's name ("Alex" -> "Alex Testsson")."""
    prefix = f"{name.strip().casefold()} "
    hits = {sid for sid, full in known.items() if full.casefold().startswith(prefix)}
    return hits.pop() if len(hits) == 1 else None


def _cards_without_ids(page: str, children: Mapping[str, Any]) -> bool:
    """True if the page has more child cards than children were found."""
    return len(CHILD_CARD_RE.findall(page)) > len(children)


# Monotonic time of the last successful sign-in per username, kept for the whole Home Assistant run,
# so a coordinator created again after a failed setup still knows the password worked
_LAST_GOOD_LOGIN: dict[str, float] = {}


@dataclass(slots=True)
class _LoginPacing:
    """When the next background sign-in may be tried, and how many refusals came in a row."""

    next_allowed: float = 0.0
    refusals: int = 0


# Per username, for the whole Home Assistant run, so a reloaded entry keeps the pacing
_LOGIN_PACING: dict[str, _LoginPacing] = {}


class VklassSessionExpiredError(VklassConnectionError):
    """The session was refused and no new sign-in was attempted."""


class VklassNoChildrenError(VklassConnectionError):
    """The welcome page was read, but no children were found on it. The page may have changed."""


def _parse_food(block: str) -> dict[str, list[str]]:
    """Return {day header: [menu items]} for one child card."""
    menu: dict[str, list[str]] = {}
    for day, body in FOOD_RE.findall(block):
        items = [
            html.unescape(TAG_RE.sub("", li)).strip() for li in LI_RE.findall(body)
        ]
        menu[html.unescape(day).strip()] = [item for item in items if item]
    return menu


class _Response:
    """A requests.Response-like read-only view over an already-read aiohttp body.

    The body is read once, in full, while the real connection is still open (see
    VklassClient._fetch_raw). Everything else in this module can then treat it as
    plain, already-available text and keep using .text and .json() the same way it
    did when the transport was requests.
    """

    __slots__ = ("headers", "status_code", "text")

    def __init__(self, status_code: int, text: str, headers: Mapping[str, str]) -> None:
        self.status_code = status_code
        self.text = text
        self.headers = headers

    def json(self) -> Any:
        return json.loads(self.text)


def _looks_like_pdf_url(url: str, content_type: str | None) -> bool:
    """True when the URL or the served type says the file is a PDF."""
    if content_type and content_type.split(";")[0].strip().lower() == "application/pdf":
        return True
    return yarl.URL(url).path.lower().endswith(".pdf")


class VklassClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str | None = None,
        password: str | None = None,
        cookie: str | None = None,
        on_cookie_update: Callable[[str], None] | None = None,
        *,
        paced: bool = True,
    ) -> None:
        """Use username and password, or a Vklass session cookie. Never both.

        session is an aiohttp session owned by this client alone (never shared between
        accounts), so that each account's cookies stay isolated.
        on_cookie_update is called with the new value when Vklass rotates the cookie.
        paced=False is for the setup and reauth forms: the user starts those sign-ins, so they are
        not held back by the pacing of background sign-ins.
        """
        self._paced = paced
        self._username = username
        self._password = password
        self._cookie = cookie
        self._on_cookie_update = on_cookie_update
        self._session = session
        self._timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
        self._lock = asyncio.Lock()
        self._authenticated = False
        self._last_login = 0.0
        # Sign-in redirect not followed yet. Followed only if the next request is refused.
        self._pending_redirect: str | None = None
        if cookie is not None:
            morsel: SimpleCookie = SimpleCookie()
            morsel[COOKIE_NAME] = cookie
            morsel[COOKIE_NAME]["domain"] = COOKIE_DOMAIN
            morsel[COOKIE_NAME]["path"] = "/"
            self._session.cookie_jar.update_cookies(morsel)
            self._authenticated = True

    async def login(self) -> None:
        async with self._lock:
            await self._login()

    async def ensure_login(self) -> None:
        """Log in only if no session is known to be active. Expired sessions are renewed on demand."""
        async with self._lock:
            if not self._authenticated:
                await self._login()
            else:
                _LOGGER.debug("Login: session already active, no sign-in needed")

    async def _fetch_raw(self, method: str, url: str, **kwargs: Any) -> _Response:
        """One HTTP round trip. Reads the whole body while the connection is open, then releases it."""
        headers = {"User-Agent": USER_AGENT, **(kwargs.pop("headers", None) or {})}
        async with self._session.request(
            method, url, timeout=self._timeout, headers=headers, **kwargs
        ) as resp:
            return _Response(resp.status, await resp.text(), dict(resp.headers))

    async def _login(self) -> None:
        if self._cookie is not None:
            # Cookie sessions cannot be renewed here. An expired cookie is reported as an auth error.
            _LOGGER.debug("Login: using the session cookie, no sign-in request needed")
            self._authenticated = True
            return
        user_key = (self._username or "").casefold()
        pacing = _LOGIN_PACING.setdefault(user_key, _LoginPacing())
        now = time.monotonic()
        if self._paced and now < pacing.next_allowed:
            _LOGGER.debug(
                "Login: waiting %d s before the next sign-in attempt",
                pacing.next_allowed - now,
            )
            raise VklassConnectionError("Waiting before signing in to Vklass again")
        pacing.next_allowed = now + LOGIN_MIN_GAP.total_seconds()
        _LOGGER.debug("Login: starting sign-in with username and password")
        self._session.cookie_jar.clear()
        self._pending_redirect = None
        try:
            page = await self._fetch_raw("GET", LOGIN_PAGE)
        except aiohttp.ClientError as err:
            _LOGGER.debug(
                "Login failed: could not reach the login page (%s)", type(err).__name__
            )
            raise VklassConnectionError(str(err)) from err
        if page.status_code != 200:
            _LOGGER.debug("Login failed: login page returned HTTP %s", page.status_code)
            raise VklassConnectionError(f"Login page returned HTTP {page.status_code}")
        _LOGGER.debug("Login: login page read (HTTP %s)", page.status_code)

        token = TOKEN_RE.search(page.text)
        if token is None:
            _LOGGER.debug("Login failed: no verification token on the login page")
            raise VklassConnectionError("Verification token not found on login page")

        try:
            response = await self._fetch_raw(
                "POST",
                LOGIN_SIGNIN,
                data={
                    "__RequestVerificationToken": token.group(1),
                    "Username": self._username,
                    "Password": self._password,
                    "RememberMe": "false",
                },
                allow_redirects=False,
            )
        except aiohttp.ClientError as err:
            _LOGGER.debug(
                "Login failed: the sign-in request could not be sent (%s)",
                type(err).__name__,
            )
            raise VklassConnectionError(str(err)) from err

        if response.status_code == 302:
            _LOGGER.debug("Login succeeded with username and password (HTTP 302)")
            location = response.headers.get("Location", "")
            # The browser follows this redirect. It may not be needed (it ends in HTTP 403),
            # so it is only followed if the next request is refused. Saves a request per sign-in.
            self._pending_redirect = (
                urljoin(LOGIN_SIGNIN, location) if location else None
            )
            self._authenticated = True
            self._last_login = time.monotonic()
            _LAST_GOOD_LOGIN[user_key] = self._last_login
            pacing.refusals = 0
            return
        if response.status_code == 200:
            # Back off: 15 min, 30 min, 1 h, then 2 h between attempts while refused
            backoff = min(
                LOGIN_BACKOFF_START.total_seconds() * 2**pacing.refusals,
                LOGIN_BACKOFF_MAX.total_seconds(),
            )
            pacing.refusals += 1
            pacing.next_allowed = time.monotonic() + backoff
            good = _LAST_GOOD_LOGIN.get((self._username or "").casefold())
            if (
                good is not None
                and time.monotonic() - good < LOGIN_BLOCK_WINDOW.total_seconds()
            ):
                # The same credentials worked minutes ago, so this is a block, not a wrong password
                _LOGGER.debug(
                    "Login rejected with HTTP 200 shortly after a successful sign-in: "
                    "treated as a temporary block"
                )
                raise VklassConnectionError("Vklass temporarily refused the sign-in")
            # 200 is also what a blocked request can look like, so the log says both possibilities
            _LOGGER.debug(
                "Login rejected: sign-in returned HTTP 200. Either the credentials are wrong, "
                "or the request was blocked before it reached the login check"
            )
            raise VklassAuthError("Wrong username or password")
        _LOGGER.debug("Login failed: sign-in returned HTTP %s", response.status_code)
        raise VklassConnectionError(f"Login returned HTTP {response.status_code}")

    async def _request(
        self,
        method: str,
        url: str,
        *,
        retry: bool = True,
        forbidden_ok: bool = False,
        **kwargs: Any,
    ) -> _Response:
        """forbidden_ok=True returns an HTTP 403 to the caller instead of treating it as a lost session.

        For pages that answer 403 when the account has no access to them (the care schedule on an
        account without care), while the session itself is fine.
        """
        async with self._lock:
            return await self._request_unlocked(
                method, url, retry=retry, forbidden_ok=forbidden_ok, **kwargs
            )

    async def _follow_pending_redirect(self) -> None:
        target = self._pending_redirect
        self._pending_redirect = None
        if target is None:
            return
        try:
            followed = await self._fetch_raw("GET", target, allow_redirects=True)
        except aiohttp.ClientError as err:
            raise VklassConnectionError(str(err)) from err
        _LOGGER.debug(
            "Login: the sign-in redirect to %s was needed (HTTP %s)",
            _path(target),
            followed.status_code,
        )

    async def _request_unlocked(
        self,
        method: str,
        url: str,
        *,
        retry: bool = True,
        forbidden_ok: bool = False,
        **kwargs: Any,
    ) -> _Response:
        try:
            response = await self._fetch_raw(
                method, url, allow_redirects=False, **kwargs
            )
        except aiohttp.ClientError as err:
            raise VklassConnectionError(str(err)) from err

        if forbidden_ok and response.status_code == 403 and not self._pending_redirect:
            _LOGGER.debug("%s %s returned HTTP 403 (no access)", method, _path(url))
            return response

        if response.status_code in (302, 401, 403) and self._pending_redirect:
            # Refused right after a sign-in without the redirect: follow it and try once more
            await self._follow_pending_redirect()
            return await self._request_unlocked(
                method, url, retry=retry, forbidden_ok=forbidden_ok, **kwargs
            )
        if response.status_code == 200 and self._pending_redirect:
            _LOGGER.debug("Login: the sign-in redirect was not needed")
            self._pending_redirect = None

        if response.status_code != 200:
            # Session most likely expired (redirect to login). Log in once and retry.
            if retry and response.status_code in (302, 401, 403):
                if self._cookie is None and time.monotonic() - self._last_login < 30:
                    _LOGGER.debug(
                        "Session check: HTTP %s on %s right after a sign-in. Not signing in again",
                        response.status_code,
                        _path(url),
                    )
                    raise VklassConnectionError(
                        "The session did not hold after sign-in. See the debug log for details"
                    )
                _LOGGER.debug(
                    "Session check: %s on %s returned HTTP %s, logging in again",
                    method,
                    _path(url),
                    response.status_code,
                )
                await self._login()
                return await self._request_unlocked(
                    method, url, retry=False, forbidden_ok=forbidden_ok, **kwargs
                )
            if response.status_code in (302, 401, 403) and self._cookie is not None:
                _LOGGER.debug(
                    "Session check failed: the cookie was refused on %s (HTTP %s), re-authentication is needed",
                    _path(url),
                    response.status_code,
                )
                raise VklassAuthError("The Vklass session cookie has expired")
            if response.status_code in (302, 401, 403):
                raise VklassSessionExpiredError(
                    f"{_path(url)} returned HTTP {response.status_code}"
                )
            raise VklassConnectionError(
                f"{_path(url)} returned HTTP {response.status_code}"
            )
        _LOGGER.debug(
            "%s %s (HTTP %s, %d characters)",
            method,
            _path(url),
            response.status_code,
            len(response.text),
        )
        self._sync_cookie()
        return response

    async def get_children(
        self, known: Mapping[int, str] | None = None
    ) -> dict[str, dict[str, Any]]:
        """Return children from the welcome page, keyed by student id as a string.

        Every student id referenced on the page belongs to the account. Ids without
        a readable card get a placeholder name, so they still get their data.
        `known` maps student ids to names seen before. A card with a name but no id
        (the id link is missing on holidays) is matched to a known child by name.
        """
        page = (await self._request("GET", HOME_URL)).text
        known = dict(known or {})
        try:
            children = self._parse_children(page, known)
            if _cards_without_ids(page, children):
                # A card had no id and no known name: the account settings list every child
                account = await self.get_account_children()
                if any(sid not in known for sid in account):
                    known.update(account)
                    children = self._parse_children(page, known)
        except (ValueError, IndexError, AttributeError) as err:
            raise VklassConnectionError(
                "Could not parse the Vklass welcome page"
            ) from err
        if not children:
            raise VklassNoChildrenError(
                "No children found on the Vklass welcome page. The page may have changed."
            )
        return children

    async def get_account_children(self) -> dict[int, str]:
        """Student id and full name of every child, from the account settings page.

        The page also holds phone numbers and e-mail addresses. Only ids and names are read,
        and the page is never logged.
        """
        page = (await self._request("GET", ACCOUNT_SETTINGS_URL)).text
        children: dict[int, str] = {}
        for match in ACCOUNT_CHILD_RE.finditer(page):
            children[int(match.group(1))] = html.unescape(match.group(2)).strip()
        _LOGGER.debug("Account settings: %d children", len(children))
        return children

    def _parse_children(
        self, page: str, known: Mapping[int, str]
    ) -> dict[str, dict[str, Any]]:
        children: dict[str, dict[str, Any]] = {}
        id_by_name = _ids_by_name(known)

        for block in CHILD_CARD_RE.findall(page):
            block = block.replace("\r\n", "").replace("\t", "")
            names = NAME_RE.findall(block)
            ids = ID_RE.findall(block) or DATA_STUDENT_RE.findall(block)
            student_id = int(ids[0]) if ids and ids[0].isdigit() else None
            name = html.unescape(names[0]).strip() if names else ""
            if student_id is None and name:
                student_id = id_by_name.get(name.casefold()) or _id_by_name_prefix(
                    known, name
                )
                if student_id is not None:
                    _LOGGER.debug("A welcome card had no student id: matched by name")
            if not name or student_id is None:
                _LOGGER.debug(
                    "Skipping a welcome card (name found: %s, student id found: %s)",
                    bool(name),
                    student_id is not None,
                )
                continue
            caretime = CARETIME_RE.findall(block)
            check = CHECK_RE.findall(block)
            children[str(student_id)] = {
                "name": name,
                "id": student_id,
                "school_id": None,
                "caretime": caretime[0].replace("&#x2013;", "-").replace(" ", "")
                if caretime
                else None,
                "check": html.unescape(check[0]) if check else None,
                "food": _parse_food(block),
            }

        for student_id in sorted({int(s) for s in STUDENT_IDS_RE.findall(page)}):
            key = str(student_id)
            if key in children:
                continue
            _LOGGER.debug("A child was referenced on the welcome page without a card")
            children[key] = {
                "name": f"Student {student_id}",
                "id": student_id,
                "school_id": None,
                "caretime": None,
                "check": None,
                "food": {},
            }

        _LOGGER.debug("Found %d children on the welcome page", len(children))
        return children

    # end of _parse_children - the VklassConnectionError catch is in get_children

    async def get_news(self) -> list[dict[str, Any]]:
        """Return news articles published within the last NEWS_DAYS days.

        The news page carries the articles as data. If that data is missing, the welcome page carries
        the same articles, one per block, and they are used instead.
        """
        page = (await self._request("GET", NEWS_URL)).text
        articles = _articles_from_news_page(page)
        if articles is None:
            articles = _articles_from_welcome(
                (await self._request("GET", HOME_URL)).text
            )
            if articles is None:
                _LOGGER.warning(
                    "Could not find news data on the Vklass news page or the welcome page"
                )
                return []

        cutoff = (datetime.now() - timedelta(days=NEWS_DAYS)).date()
        news: list[dict[str, Any]] = []
        for article in articles:
            try:
                published = datetime.strptime(article["publishDate"], "%Y-%m-%d").date()
            except (KeyError, TypeError, ValueError):
                continue
            if published <= cutoff:
                continue
            news.append(_news_entry(article))
        _LOGGER.debug("News: %d articles in the last %d days", len(news), NEWS_DAYS)
        return news

    async def download_file(self, url: str) -> tuple[bytes, str | None]:
        """Download a news attachment with the signed-in session. Returns (content, content type).

        Only https URLs on vklass.se hosts are fetched, so the session cookie is never sent elsewhere.
        A page instead of a file (a sign-in page after a lost session) is refused rather than saved.
        """
        parsed = yarl.URL(url)
        host = (parsed.host or "").lower()
        if parsed.scheme != "https" or not (
            host == "vklass.se" or host.endswith(".vklass.se")
        ):
            raise VklassConnectionError(f"Not a Vklass file URL: {host or url}")
        headers = {"User-Agent": USER_AGENT}
        async with self._lock:
            try:
                async with self._session.get(
                    url, timeout=self._timeout, headers=headers, allow_redirects=True
                ) as resp:
                    if resp.status != 200:
                        raise VklassConnectionError(
                            f"{_path(url)} returned HTTP {resp.status}"
                        )
                    content_type = resp.headers.get("Content-Type")
                    if (
                        content_type
                        and content_type.split(";")[0].strip() == "text/html"
                    ):
                        raise VklassConnectionError(
                            f"{_path(url)} returned a web page, not a file"
                        )
                    # content.read(n) returns only what is buffered, so read to the end in chunks
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in resp.content.iter_chunked(65536):
                        size += len(chunk)
                        if size > MAX_DOWNLOAD_BYTES:
                            raise VklassConnectionError(
                                f"{_path(url)} is larger than "
                                f"{MAX_DOWNLOAD_BYTES // 1_000_000} MB"
                            )
                        chunks.append(chunk)
            except aiohttp.ClientError as err:
                raise VklassConnectionError(str(err)) from err
        data = b"".join(chunks)
        if _looks_like_pdf_url(url, content_type) and not data.startswith(b"%PDF"):
            raise VklassConnectionError(f"{_path(url)} is not a valid PDF")
        _LOGGER.debug("Downloaded %s (%d bytes)", _path(url), len(data))
        return data, content_type

    async def get_calendar(
        self,
        student_id: int,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Return events for one student in a time window.

        Defaults to midnight today plus CALENDAR_DAYS. Times are sent with the local UTC offset.
        """
        if start is None:
            start = (
                datetime.now()
                .astimezone()
                .replace(hour=0, minute=0, second=0, microsecond=0)
            )
        if end is None:
            end = start + timedelta(days=CALENDAR_DAYS)

        response = await self._request(
            "POST",
            CALENDAR_URL,
            data={
                "students": student_id,
                "start": start.isoformat(),
                "end": end.isoformat(),
            },
            headers={"Accept": "text/html"},
        )
        try:
            payload = response.json()
        except ValueError as err:
            raise VklassConnectionError("Calendar response was not JSON") from err

        def to_iso(value: Any) -> str | None:
            # Vklass sends "YYYY-MM-DD HH:MM", or null for open-ended items
            if not value:
                return None
            try:
                return datetime.strptime(value, "%Y-%m-%d %H:%M").isoformat()
            except (TypeError, ValueError):
                return None

        events: list[dict[str, Any]] = []
        for raw in payload:
            start_iso = to_iso(raw.get("start"))
            if start_iso is None:
                continue
            class_name = raw.get("className") or ""
            events.append(
                {
                    "title": raw.get("title"),
                    "code": html.unescape(
                        TAG_RE.sub("", raw.get("text") or "")
                    ).strip(),
                    "start": start_iso,
                    "end": to_iso(raw.get("end")),
                    "event_type": raw.get("eventType"),
                    "class_name": class_name,
                    "category": CATEGORY_BY_CLASS.get(class_name)
                    or CATEGORY_BY_EVENT_TYPE.get(raw.get("eventType"), "other"),
                    "location": raw.get("location") or None,
                    "cancelled": bool(raw.get("cancelled")),
                    "all_day": bool(raw.get("allDay")),
                }
            )
        _LOGGER.debug("Calendar: %d events in the requested window", len(events))
        return events

    async def get_care_schedule(self) -> dict[int, dict[str, Any]]:
        """Return care schedule and holidays per student id.

        An account without care gets HTTP 403 on the care page. That is not a lost session,
        so it is returned as no care data instead of an authentication error.
        """
        response = await self._request("GET", CARE_URL, forbidden_ok=True)
        if response.status_code == 403:
            _LOGGER.debug("Care schedule: HTTP 403, the account has no care")
            return {}
        page = response.text
        children = parse_care_schedule(page)
        _LOGGER.debug("Care schedule: %d children with schedule data", len(children))
        return children

    async def set_care_day(
        self,
        student_id: int,
        school_id: int,
        day: date,
        start: str,
        end: str,
        on_leave: bool,
        message: str,
    ) -> None:
        """Save one day on the care schedule, the same way the care schedule page does. Raises on failure."""
        await self.ensure_login()
        page = (await self._request("GET", f"{BASE_URL}/CareSchedule/Overview/")).text
        token = TOKEN_RE.search(page)
        if token is None:
            raise VklassConnectionError("Care schedule form token not found")
        response = await self._request(
            "POST",
            f"{BASE_URL}/CareSchedule/SaveChanges",
            data={
                "Changes[0].DeviationScheduleDayId": "",
                "Changes[0].Date": day.isoformat(),
                "Changes[0].StudentId": str(student_id),
                "Changes[0].SchoolId": str(school_id),
                "Changes[0].IsOnLeave": "true" if on_leave else "false",
                "Changes[0].StartTime": start,
                "Changes[0].EndTime": end,
                "Changes[0].Message": message,
                "__RequestVerificationToken": token.group(1),
            },
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        try:
            alert = response.json().get("alert", {})
        except (ValueError, AttributeError) as err:
            raise VklassConnectionError("Vklass did not confirm the change") from err
        if alert.get("contextCssClass") != "success":
            raise VklassConnectionError(
                alert.get("message") or "Vklass did not save the change"
            )
        _LOGGER.debug("Care day saved for one child")

    async def get_care_days(
        self, from_date: date
    ) -> dict[int, dict[str, dict[str, Any]]]:
        """Care schedule for the weeks from a Monday, as the overview page loads them when you ask for more weeks."""
        response = await self._request(
            "GET",
            CARE_LOAD_URL,
            params={"fromDate": from_date.isoformat()},
            headers={"Accept": "application/json"},
        )
        try:
            model = response.json()
        except ValueError as err:
            raise VklassConnectionError("Care days response was not JSON") from err
        if not isinstance(model, dict):
            raise VklassConnectionError("Unexpected care days format")
        return parse_care_days(model)

    async def get_grades(self, student_id: int, school_id: int) -> dict[str, Any]:
        """Return grades per subject and term, plus merit values, for one student."""
        page = (
            await self._request(
                "GET",
                f"{BASE_URL}/StudyOverview/Grades/{student_id}",
                params={"school": str(school_id), "X-Requested-With": "XMLHttpRequest"},
            )
        ).text
        parsed = parse_grades(page)
        _LOGGER.debug(
            "Grades: %d subjects, %d merit values",
            len(parsed["subjects"]),
            len(parsed["merit"]),
        )
        return parsed

    async def get_courses(
        self, student_id: int, school_id: int | None = None
    ) -> dict[str, Any]:
        """Return subjects with judgements, attendance and criteria for one student.

        Without school_id the server picks the student's school, which is how school ids are discovered.
        """
        params: dict[str, Any] = {"X-Requested-With": "XMLHttpRequest"}
        if school_id is not None:
            params["school"] = str(school_id)
        page = (
            await self._request(
                "GET", f"{BASE_URL}/StudyOverview/Courses/{student_id}", params=params
            )
        ).text
        parsed = parse_courses(page)
        _LOGGER.debug("Courses: %d subjects", len(parsed["courses"]))
        return parsed

    async def discover_school_ids(self, student_id: int) -> list[int]:
        """Return the school ids of the student, the selected school first. Empty if none can be read.

        The study overview page for the student has a school selector whose option values are the school ids.
        This is a best-effort lookup. It never signs in again.
        """
        try:
            page = (
                await self._request(
                    "GET", f"{BASE_URL}/StudyOverview/Student/{student_id}", retry=False
                )
            ).text
        except (VklassConnectionError, VklassAuthError) as err:
            _LOGGER.debug(
                "School id discovery found nothing (%s), no sign-in is repeated",
                type(err).__name__,
            )
            return []
        ids = parse_school_ids(page)
        _LOGGER.debug("School id discovery: %d school(s) found", len(ids))
        return ids

    def _sync_cookie(self) -> None:
        """Pick up a rotated session cookie from the response and tell the owner about it."""
        if self._cookie is None:
            return
        jar_cookies = self._session.cookie_jar.filter_cookies(yarl.URL(BASE_URL))
        morsel = jar_cookies.get(COOKIE_NAME)
        if morsel is not None and morsel.value != self._cookie:
            self._cookie = morsel.value
            if self._on_cookie_update is not None:
                self._on_cookie_update(self._cookie)

    async def ping(self) -> None:
        """Keep the session alive. Uses the scoreboard, which the Vklass start page polls too."""
        await self.get_scoreboard()

    async def report_absence_today(
        self, student_id: int, now: datetime
    ) -> AbsenceReportResult:
        """Report an absence for one child from now until the end of the day.

        Returns an AbsenceReportResult. Raises VklassConnectionError when the form
        cannot be used or when Vklass does not show the new report afterwards, so the caller
        never assumes success.
        """
        page = (await self._request("GET", ABSENCE_URL)).text
        if _covers(parse_absences(page), student_id, now):
            return AbsenceReportResult.ALREADY_ABSENT

        token = TOKEN_RE.search(page)
        if token is None:
            raise VklassConnectionError("Absence form token not found")
        minimum = _hidden_value(page, "Notify_MinimumStartDateTime")
        maximum = _hidden_value(page, "Notify_MaximumEndDateTime")

        window_min = datetime.strptime(minimum, "%Y-%m-%d %H:%M:%S") if minimum else now
        window_max = (
            datetime.strptime(maximum, "%Y-%m-%d %H:%M:%S") if maximum else None
        )
        start = max(now.replace(second=0, microsecond=0), window_min)
        end = now.replace(hour=23, minute=59, second=0, microsecond=0)
        if start.date() != now.date() or (window_max is not None and end > window_max):
            raise VklassConnectionError("The absence window for today is closed")

        await self._request(
            "POST",
            f"{BASE_URL}/Absence/Notify",
            data={
                "__RequestVerificationToken": token.group(1),
                "Notify.FormOnly": "False",
                "Notify.MinimumStartDateTime": minimum or "",
                "Notify.MaximumEndDateTime": maximum or "",
                "Notify.QuickOptionDate": "",
                "Notify.QuickOptionDateIsNull": "True",
                "Notify.StartDate": start.strftime("%Y-%m-%d"),
                "Notify.StartTime": start.strftime("%H:%M"),
                "Notify.EndDate": end.strftime("%Y-%m-%d"),
                "Notify.EndTime": end.strftime("%H:%M"),
                "Notify.SelectedStudentIds": str(student_id),
            },
        )

        confirmed = parse_absences((await self._request("GET", ABSENCE_URL)).text)
        if not _covers(confirmed, student_id, now):
            raise VklassConnectionError("Vklass did not confirm the absence report")
        return AbsenceReportResult.REPORTED

    async def get_absences(self) -> dict[int, list[dict[str, Any]]]:
        """Return current and upcoming absence reports per student id (read-only)."""
        page = (await self._request("GET", ABSENCE_URL)).text
        parsed = parse_absences(page)
        _LOGGER.debug("Absences: %d students with reports", len(parsed))
        return parsed

    async def get_scoreboard(self, *, retry: bool = True) -> dict[str, Any]:
        """Return unread counters, e.g. {"notifications": 0, "messages": 0}."""
        response = await self._request(
            "GET",
            SCOREBOARD_URL,
            retry=retry,
            params={
                "X-Requested-With": "XMLHttpRequest",
                "_": str(int(datetime.now().timestamp() * 1000)),
            },
        )
        try:
            data = response.json()
        except ValueError as err:
            # A login page instead of JSON means the session has expired
            raise VklassAuthError(
                "Scoreboard did not return JSON; the session has probably expired"
            ) from err
        if not isinstance(data, dict):
            raise VklassConnectionError("Unexpected scoreboard format")
        _LOGGER.debug("Scoreboard: keys %s", sorted(data))
        return data


# The care schedule overview page has no JSON endpoint we use, but it embeds
# its full view model as a JSON string passed to enhanceServerHtml().
CARE_JSON_RE = re.compile(
    r"enhanceServerHtml\('careschedule-overview',.*?,\s*'(\{.*\})',\s*'careScheduleOverviewClientModel'",
    re.DOTALL,
)


_JS_ESCAPE_RE = re.compile(r"\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)", re.DOTALL)
_JS_SIMPLE_ESCAPES: Final = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "b": "\b",
    "f": "\f",
    "v": "\v",
    "0": "\0",
}


def _fix_invalid_json_escapes(raw: str) -> str:
    """Keep escapes JSON allows. Turn \\xHH into \\u00HH and drop the backslash from others (\\', \\&)."""

    def repl(match: re.Match[str]) -> str:
        seq = match.group(1)
        if seq[0] == "x" and len(seq) > 1:
            return f"\\u00{seq[1:]}"
        if seq[0] in '"\\/bfnrt' or (seq[0] == "u" and len(seq) > 1):
            return match.group(0)
        if seq in "\r\n":
            return ""  # line continuation
        return seq

    return _JS_ESCAPE_RE.sub(repl, raw)


def _unescape_js_string(raw: str) -> str:
    """Decode a JavaScript single-quoted string literal's escapes."""

    def repl(match: re.Match[str]) -> str:
        seq = match.group(1)
        if seq[0] in "ux" and len(seq) > 1:
            return chr(int(seq[1:], 16))
        return _JS_SIMPLE_ESCAPES.get(seq, seq)

    return _JS_ESCAPE_RE.sub(repl, raw)


def _decode_embedded_json(raw: str) -> Any:
    """JSON embedded in a JavaScript string. Tries increasingly forgiving decodings.

    Raises ValueError from the last attempt if none works.
    """
    last_err: ValueError | None = None
    for candidate in (
        raw,
        raw.replace("\\'", "'"),
        _fix_invalid_json_escapes(raw),
        _unescape_js_string(raw),
    ):
        try:
            return json.loads(candidate)
        except ValueError as err:
            last_err = err
    assert last_err is not None
    raise last_err


def parse_care_schedule(page: str) -> dict[int, dict[str, Any]]:
    """Parse the embedded view model of the care schedule overview page."""
    match = CARE_JSON_RE.search(page)
    if match is None:
        raise VklassConnectionError("Care schedule data not found on overview page")
    raw = match.group(1)
    try:
        model = _decode_embedded_json(raw)
    except ValueError as err:
        # Log only the length, the error and the escape at fault, never the content (CWE-532).
        pos = getattr(err, "pos", None)
        near = (
            raw[pos : pos + 2]
            if isinstance(pos, int) and raw[pos : pos + 1] == "\\"
            else ""
        )
        _LOGGER.debug(
            "Care schedule JSON decode failed (%d bytes): %s %s",
            len(raw),
            err,
            f"(escape {near!r})" if near else "",
        )
        raise VklassConnectionError("Could not decode care schedule data") from err
    _LOGGER.debug(
        "Care schedule model keys: %s",
        sorted(k for k in model if not isinstance(model[k], (list, dict)) or model[k]),
    )

    try:
        closed_by_school = {
            int(k): set(v) for k, v in (model.get("schoolClosedData") or {}).items()
        }
        holidays_by_school = {
            int(k): v for k, v in (model.get("schoolHolidayData") or {}).items()
        }

        children: dict[int, dict[str, Any]] = {}
        for item in model.get("childInSchoolItems") or []:
            student_id = item["student"]["id"]
            school_id = item["schoolId"]
            holiday_state = item.get("holidayData") or {}

            holidays = []
            for holiday in holidays_by_school.get(school_id, []):
                key = str(holiday.get("holidayId"))
                if key in holiday_state:
                    holidays.append(
                        {
                            "name": holiday.get("name"),
                            "start": holiday.get("startDate"),
                            "end": holiday.get("endDate"),
                            "confirm_by": holiday.get("confirmationDeadlineDate"),
                            "confirmed": bool(holiday_state[key].get("isConfirmed")),
                        }
                    )
            children[student_id] = {"holidays": holidays, "schedule": {}}

        for day in model.get("scheduleData") or []:
            student_id = day.get("studentId")
            if student_id not in children:
                continue
            date_str = day["date"]
            children[student_id]["schedule"][date_str] = {
                "start": day.get("startTime"),
                "end": day.get("endTime"),
                "on_leave": bool(day.get("isOnLeave")),
                "closed": date_str in closed_by_school.get(day.get("schoolId"), set()),
                "message": (day.get("message") or "").strip() or None,
            }
        return children
    except (ValueError, IndexError, AttributeError, KeyError) as err:
        raise VklassConnectionError("Could not parse care schedule data") from err


GRADES_JSON_RE = re.compile(
    r"enhanceServerHtml\('results-gradeselementaryschool',.*?'(\{.*?\})',\s*'",
    re.DOTALL,
)
TERM_HEADER_RE = re.compile(r'order-by-property="gradeOrderTerm(\d)" text="([^"]*)"')
MERIT_ROW_RE = re.compile(r"Meritvärde</div>(.*?)meritRowDetail", re.DOTALL)
MERIT_CELL_RE = re.compile(r'vk-flex__item--narrow[^"]*">([^<]*)</div>')


def parse_grades(page: str) -> dict[str, Any]:
    """Parse grades and merit values from the elementary school grades view model."""
    match = GRADES_JSON_RE.search(page)
    if match is None:
        raise VklassConnectionError("Grades data not found")
    try:
        model = _decode_embedded_json(match.group(1))
    except ValueError as err:
        raise VklassConnectionError("Could not decode grades data") from err

    try:
        # Term labels come from the column headers, gradeTerm1..5 in chronological order
        header_labels = {
            int(n): html.unescape(text) for n, text in TERM_HEADER_RE.findall(page)
        }
        labels = [header_labels.get(i, f"Term {i}") for i in range(1, 6)]

        subjects: dict[str, dict[str, str]] = {}
        for item in model.get("items") or []:
            grades = {}
            for i, label in enumerate(labels, start=1):
                value = (item.get(f"gradeTerm{i}") or "").strip()
                if value:
                    grades[label] = value
            subjects[item["subjectName"]] = grades

        merit: dict[str, float] = {}
        row = MERIT_ROW_RE.search(page)
        if row:
            for label, value in zip(labels, MERIT_CELL_RE.findall(row.group(1))):
                value = value.strip()
                if value and value != "-":
                    try:
                        merit[label] = float(value.replace(",", "."))
                    except ValueError:
                        pass

        return {"terms": labels, "subjects": subjects, "merit": merit}
    except (ValueError, IndexError, AttributeError, KeyError) as err:
        raise VklassConnectionError("Could not parse grades data") from err


COURSES_JSON_RE = re.compile(
    r"enhanceServerHtml\('studyoverview-courses',.*?'(\{.*?\})',\s*'", re.DOTALL
)


def _percent(value: object) -> float | None:
    """Turn "100 %" into 100.0."""
    if not value:
        return None
    digits = re.sub(r"[^\d,.]", "", str(value)).replace(",", ".")
    try:
        return float(digits)
    except ValueError:
        return None


def parse_courses(page: str) -> dict[str, Any]:
    """Parse the study overview courses view model (judgements, attendance, criteria)."""
    match = COURSES_JSON_RE.search(page)
    if match is None:
        raise VklassConnectionError("Courses data not found")
    try:
        model = json.loads(match.group(1).replace("\\'", "'"))
    except ValueError as err:
        raise VklassConnectionError("Could not decode courses data") from err

    try:
        courses: list[dict[str, Any]] = []
        for item in (model.get("items") or []) + (model.get("inactiveItems") or []):
            criterias = item.get("criterias") or {}
            judgement = item.get("judgement") or None
            date_str = item.get("date")
            courses.append(
                {
                    "subject": item.get("subjectName"),
                    "active": bool(item.get("courseActive")),
                    "judgement": judgement,
                    # Vklass uses 0001-01-01 as "no date"
                    "judgement_date": date_str
                    if judgement and date_str and not date_str.startswith("0001")
                    else None,
                    "judgement_author": item.get("judgementAuthorFullName"),
                    "published": bool(item.get("isPublished")),
                    "attendance_percent": _percent(
                        item.get("attendancePresentTimePercent")
                    ),
                    "criteria_achieved": criterias.get("achievedCriteriasCount"),
                    "criteria_total": criterias.get("totalCriteriasCount"),
                }
            )
        return {"courses": courses, "school_id": model.get("schoolId")}
    except (ValueError, IndexError, AttributeError, KeyError) as err:
        raise VklassConnectionError("Could not parse courses data") from err


# The absence page embeds its list as an HTML-escaped JSON object in a template attribute.
ABSENCE_JSON_RE = re.compile(r'with\.bind="(\{&quot;absences&quot;.*?\})">')


def parse_absences(page: str) -> dict[int, list[dict[str, Any]]]:
    """Parse absence reports from the absence notify page, grouped by student id."""
    match = ABSENCE_JSON_RE.search(page)
    if match is None:
        raise VklassConnectionError("Absence data not found")
    try:
        model = json.loads(html.unescape(match.group(1)))
    except ValueError as err:
        raise VklassConnectionError("Could not decode absence data") from err

    try:
        result: dict[int, list[dict[str, Any]]] = {}
        for raw in model.get("absences") or []:
            try:
                start = datetime.strptime(
                    raw["startDateTime"], "%Y-%m-%d %H:%M"
                ).isoformat()
                end = datetime.strptime(
                    raw["endDateTime"], "%Y-%m-%d %H:%M"
                ).isoformat()
            except (KeyError, TypeError, ValueError):
                continue
            result.setdefault(raw.get("studentId"), []).append(
                {
                    "id": raw.get("id"),
                    "start": start,
                    "end": end,
                    "type": raw.get("absenceType"),
                    "created": raw.get("created"),
                    "created_by": raw.get("createdBy"),
                }
            )
        return result
    except (ValueError, IndexError, AttributeError, KeyError) as err:
        raise VklassConnectionError("Could not parse absence data") from err


STUDENT_IDS_RE = re.compile(r"studentIds=(\d+)")


def _path(url: str) -> str:
    """The path of a URL, for log messages. Query strings and long numbers (ids) are left out."""
    path = url.split("?")[0].replace(BASE_URL, "")
    return re.sub(r"\d{4,}", "<id>", path)


def _hidden_value(page: str, element_id: str) -> str | None:
    """Value of a hidden form input, found by its id."""
    match = re.search(
        rf'id="{re.escape(element_id)}" name="[^"]*" value="([^"]*)"', page
    )
    return match.group(1) if match else None


def _covers(
    absences: dict[int, list[dict[str, Any]]], student_id: int, now: datetime
) -> bool:
    """True if an absence report for the student is active at this moment."""
    return any(
        datetime.fromisoformat(a["start"]) <= now <= datetime.fromisoformat(a["end"])
        for a in absences.get(student_id, [])
    )


def client_for_data(
    session: aiohttp.ClientSession,
    data: Mapping[str, Any],
    on_cookie_update: Callable[[str], None] | None = None,
) -> VklassClient:
    """Build a client from config entry data, using either a cookie or username and password."""
    if data.get(CONF_AUTH_METHOD) == AUTH_COOKIE:
        return VklassClient(
            session, cookie=data[DATA_COOKIE], on_cookie_update=on_cookie_update
        )
    return VklassClient(session, data[DATA_USERNAME], data[DATA_PASSWORD])


DATA_STUDENT_RE = re.compile(r'[\w-]*student[\w-]*="(\d+)"', re.IGNORECASE)
NEWS_WELCOME_RE = re.compile(r'article\.bind="(\{&quot;id&quot;.*?\})"')


def _articles_from_news_page(page: str) -> list[dict[str, Any]] | None:
    """The articles in the news page's data, or None if the data is missing."""
    match = NEWS_RE.search(page)
    if match is None:
        return None
    try:
        data = json.loads(match.group(1).replace("\\'", "'"))
    except ValueError:
        return None
    articles = data.get("newsArticles")
    return articles if isinstance(articles, list) else None


def _articles_from_welcome(page: str) -> list[dict[str, Any]] | None:
    """The same articles, as the welcome page carries them (one escaped JSON block each)."""
    found: list[dict[str, Any]] = []
    for raw in NEWS_WELCOME_RE.findall(page):
        try:
            found.append(json.loads(html.unescape(raw)))
        except ValueError:
            continue
    return found or None


def _news_entry(article: dict[str, Any]) -> dict[str, Any]:
    files = []
    for f in article.get("files") or []:
        url = f.get("url")
        if url:
            files.append(
                {
                    "name": f.get("nameWithExtension") or f.get("name") or "Attachment",
                    "url": urljoin(BASE_URL + "/", url),
                }
            )
    return {
        "id": article.get("id"),
        "url": f"{BASE_URL}/Home/News/{article['id']}" if article.get("id") else None,
        "title": article.get("title"),
        "publish_date": article.get("publishDate"),
        "author": article.get("authorName"),
        "intro": article.get("introText"),
        "text": html.unescape(TAG_RE.sub("", article.get("text") or ""))
        .replace("\r\n", "\n")
        .strip(),
        "tags": article.get("tags"),
        "files": files[:5],
        "children": [c.get("name") for c in article.get("children") or []],
    }


STUDY_SCHOOL_SELECT_RE = re.compile(r'<select id="SchoolId".*?</select>', re.DOTALL)
STUDY_OPTION_RE = re.compile(r"<option([^>]*)>")


def parse_school_ids(page: str) -> list[int]:
    """School ids from the school selector on the study overview page, the selected school first."""
    select = STUDY_SCHOOL_SELECT_RE.search(page)
    if select is None:
        return []
    selected: list[int] = []
    others: list[int] = []
    for attrs in STUDY_OPTION_RE.findall(select.group(0)):
        value = re.search(r'value="(\d+)"', attrs)
        if value is None:
            continue
        school_id = int(value.group(1))
        target = selected if re.search(r"\bselected\b", attrs) else others
        if school_id not in selected and school_id not in others:
            target.append(school_id)
    return selected + [i for i in others if i not in selected]


CARE_LOAD_URL = f"{BASE_URL}/CareSchedule/LoadDays"


def parse_care_days(model: dict[str, Any]) -> dict[int, dict[str, dict[str, Any]]]:
    """Schedule days per student id. Only the fields the integration uses are kept."""
    closed_by_school = {
        int(k): set(v) for k, v in (model.get("schoolClosedData") or {}).items()
    }
    result: dict[int, dict[str, dict[str, Any]]] = {}
    for day in model.get("scheduleData") or []:
        student_id = day.get("studentId")
        date_str = day.get("date")
        if student_id is None or not date_str:
            continue
        result.setdefault(student_id, {})[date_str] = {
            "start": day.get("startTime"),
            "end": day.get("endTime"),
            "on_leave": bool(day.get("isOnLeave")),
            "closed": date_str in closed_by_school.get(day.get("schoolId"), set()),
            "message": (day.get("message") or "").strip() or None,
        }
    return result
