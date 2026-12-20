"""Data coordinator for Vklass.

Three kinds of work:
- a full refresh at FULL_REFRESH_HOURS and at start-up (network),
- a presence refresh every PRESENCE_INTERVAL during school start (welcome page and care schedule only),
- a recompute every RECOMPUTE_INTERVAL (no network), so values that depend on the clock (today, the lunch
  switch at 15:00, the week shown on Saturdays, the next lesson) stay right between refreshes.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.event import (
    async_call_later,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    VklassAuthError,
    VklassConnectionError,
    VklassNotAvailableError,
    client_for_data,
)
from .assignment_files import AssignmentFiles
from .const import (
    ASSIGNMENT_DAYS,
    ASSIGNMENT_DETAILS_MAX,
    CALENDAR_CATEGORIES,
    CALENDAR_DAYS,
    CARE_ISSUE_AFTER,
    DATA_CARE_FAILING_SINCE,
    DATA_COOKIE,
    DATA_KNOWN_CHILDREN,
    DATA_SCHOOL_IDS,
    DOMAIN,
    EVENT_NEW_ASSIGNMENT,
    FULL_REFRESH_HOURS,
    KEEPALIVE_INTERVAL,
    KEEPALIVE_QUIET_END_HOUR,
    KEEPALIVE_QUIET_START_HOUR,
    NEWS_DAYS,
    OPTION_CALENDAR_CATEGORIES,
    OPTION_HIDE_MULTIDAY_ALLDAY,
    OPTION_SCHOOL_IDS,
    PRESENCE_INTERVAL,
    RECOMPUTE_INTERVAL,
    SCHOOL_DATA_WEEKDAY,
    STALE_DEVICE_REFRESHES,
    WEEKEND_LIGHT_REFRESH_HOUR,
)
from .models import (
    AbsenceReport,
    AbsenceReportResult,
    Assignment,
    CalendarItem,
    CareChild,
    ChildData,
    EventDetails,
    NewsItem,
    VklassData,
)
from .news_archive import NewsArchive, NewsArchiveSettings, published_within
from .summaries import (
    build_assignments,
    care_today,
    is_presence_window,
    next_calendar_event,
    next_lesson_boundary,
    shown_week_monday,
    summarize_absences,
    summarize_assignments,
    summarize_calendar,
    summarize_care,
    summarize_courses,
    summarize_grades,
    summarize_menu,
    summarize_news,
)

_LOGGER = logging.getLogger(__name__)


def _recompute(
    children: dict[str, ChildData], now: datetime, options: Mapping[str, Any]
) -> None:
    """Derive time-dependent values from stored raw data. Makes no network calls."""
    allowed = set(options.get(OPTION_CALENDAR_CATEGORIES, CALENDAR_CATEGORIES))
    hide_multiday = bool(options.get(OPTION_HIDE_MULTIDAY_ALLDAY, False))
    for child in children.values():
        child.next_calendar_event = next_calendar_event(
            child.calendar_events or [], now, allowed, hide_multiday
        )
        child.apply(summarize_calendar(child.calendar_events or [], now))
        child.apply(summarize_assignments(child.assignment_items or [], now))
        child.apply(summarize_care(child.care_raw, now.date()))
        child.apply(summarize_menu(child.food or {}, now))
        reports = child.absence_reports
        if reports is None:
            child.apply(summarize_absences(None, child.id, now))
        else:
            by_id = {child.id: reports} if child.id is not None else {}
            child.apply(summarize_absences(by_id, child.id, now))


type VklassConfigEntry = ConfigEntry[VklassCoordinator]


class VklassCoordinator(DataUpdateCoordinator[VklassData]):
    """Polls Vklass for all children, news, scoreboard and school data."""

    # Always set: the coordinator is created for one entry
    config_entry: VklassConfigEntry

    def __init__(self, hass: HomeAssistant, entry: VklassConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            # No interval polling. Full refreshes run at fixed times, see async_start.
            update_interval=None,
        )
        # A private session per config entry, so each account's cookies stay isolated from
        # one another and from any other integration using the shared HA session.
        session = async_create_clientsession(hass)
        self.client = client_for_data(
            session,
            entry.data,
            on_cookie_update=self._on_cookie_update,
            executor=hass.async_add_executor_job,
        )
        # Announces new news articles (event vklass_new_article) and saves their attachments
        self.news_archive = NewsArchive(
            hass,
            entry.entry_id,
            self.client,
            NewsArchiveSettings.from_options(entry.options),
        )
        # Options as they were when this coordinator was built. Used to tell option changes from data changes.
        self.applied_options = dict(entry.options)
        self._discovered: dict[int, list[int]] = {
            int(k): list(v) for k, v in entry.data.get(DATA_SCHOOL_IDS, {}).items()
        }
        # Grades and courses change rarely: fetched once a week (from Friday), reused by later refreshes
        # Child key -> (school id, grades and courses)
        self._school_cache: dict[str, tuple[int, dict[str, Any]]] = {}
        self._school_cache_since: date | None = None
        self._boundary_unsub: CALLBACK_TYPE | None = None
        self._issue_id = f"session_expired_{entry.entry_id}"
        self._expired_logged = False
        self._failing_sources: set[str] = set()
        # False when the care schedule is closed to this account (no child has care).
        # Checked again at each full refresh.
        self._care_available: bool | None = None
        # Full refreshes in a row that a child has been missing, by device identifier
        self._missing_refreshes: dict[str, int] = {}
        self._care_issue_id = f"care_schedule_unreadable_{entry.entry_id}"
        failing_since = entry.data.get(DATA_CARE_FAILING_SINCE)
        self._care_failing_since: datetime | None = (
            datetime.fromisoformat(failing_since) if failing_since else None
        )
        self._keepalive_interval = KEEPALIVE_INTERVAL
        self._keepalive_unsub: CALLBACK_TYPE | None = None
        # The day of the last weekend light refresh (it runs once a day on weekends)
        self._weekend_refresh_day: date | None = None
        # Saves assignment attachments when attachment downloads are on
        self._assignment_files = AssignmentFiles(hass, self.client)
        # Details from assignment pages by assignment id. Kept when a later fetch fails.
        self._assignment_details: dict[int, EventDetails] = {}
        # Assignment ids seen so far. None until the first full refresh, which only records them.
        self._seen_assignments: set[int] | None = None

    @callback
    def async_start(self, entry: ConfigEntry) -> None:
        """Start the timers and the options listener. Everything is stopped when the entry unloads."""
        # Full refresh at fixed local times
        entry.async_on_unload(
            async_track_time_change(
                self.hass,
                self._async_scheduled_refresh,
                hour=list(FULL_REFRESH_HOURS),
                minute=0,
                second=0,
            )
        )
        # Keepalive keeps the session (and a rotated cookie) alive between data updates
        self._start_keepalive()
        entry.async_on_unload(self._cancel_keepalive)
        # Attendance and care times during school start
        entry.async_on_unload(
            async_track_time_interval(
                self.hass, self.async_presence_refresh, PRESENCE_INTERVAL
            )
        )
        # Clock-dependent values, without network calls
        entry.async_on_unload(
            async_track_time_interval(
                self.hass, self.async_recompute, RECOMPUTE_INTERVAL
            )
        )
        entry.async_on_unload(self.cancel_boundary)
        entry.async_on_unload(entry.add_update_listener(self._async_options_updated))

    async def _async_options_updated(
        self, hass: HomeAssistant, entry: ConfigEntry
    ) -> None:
        # Saving a rotated cookie also updates the entry. Only option changes should reload it.
        if dict(entry.options) == self.applied_options:
            return
        await hass.config_entries.async_reload(entry.entry_id)

    async def async_set_care_day(
        self,
        student_id: int,
        school_id: int,
        day: date,
        start: str,
        end: str,
        on_leave: bool,
        message: str,
    ) -> None:
        """Save care times for one child and one day, then refresh. Errors become HomeAssistantError."""
        try:
            await self.client.set_care_day(
                student_id, school_id, day, start, end, on_leave, message
            )
        except VklassConnectionError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_care_day_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        await self.async_request_refresh()

    def _on_cookie_update(self, cookie: str) -> None:
        """Called directly from the event loop when Vklass rotates the session cookie."""
        self._save_cookie(cookie)

    @callback
    def _save_cookie(self, cookie: str) -> None:
        if self.config_entry.data.get(DATA_COOKIE) == cookie:
            return
        self.hass.config_entries.async_update_entry(
            self.config_entry, data={**self.config_entry.data, DATA_COOKIE: cookie}
        )

    def _log_source_failure(
        self, source: str, label: str, err: VklassConnectionError
    ) -> None:
        """Warn when a source starts failing. Repeats while it keeps failing go to debug."""
        level = logging.DEBUG if source in self._failing_sources else logging.WARNING
        self._failing_sources.add(source)
        _LOGGER.log(level, "Could not fetch %s: %s", label, err)

    @callback
    def _create_session_issue(self) -> None:
        """Show the Repairs issue. Creating it again just updates it."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="session_expired",
        )

    def is_current_device(self, identifiers: set[tuple[str, str]]) -> bool:
        """True for the account device and for devices of children still on the account."""
        entry_id = self.config_entry.entry_id
        current = {entry_id} | {f"{entry_id}_{key}" for key in self.data.children}
        return any(
            domain == DOMAIN and ident in current for domain, ident in identifiers
        )

    @callback
    def _remove_stale_devices(self, children: Mapping[str, ChildData]) -> None:
        """Remove the device of a child that has been missing for STALE_DEVICE_REFRESHES full refreshes.

        Waiting more than one refresh keeps a page that briefly lacks a child from deleting its entities.
        """
        entry_id = self.config_entry.entry_id
        wanted = {f"{entry_id}_{key}" for key in children}
        registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(registry, entry_id):
            ids = {ident for domain, ident in device.identifiers if domain == DOMAIN}
            if not ids or ids & wanted or entry_id in ids:
                # The account device (identifier = entry id) is never removed
                self._missing_refreshes.pop(next(iter(ids), ""), None)
                continue
            ident = next(iter(ids))
            missed = self._missing_refreshes.get(ident, 0) + 1
            self._missing_refreshes[ident] = missed
            if missed >= STALE_DEVICE_REFRESHES:
                _LOGGER.debug(
                    "Removing the device of a child that is no longer on the account"
                )
                registry.async_update_device(device.id, remove_config_entry_id=entry_id)
                self._missing_refreshes.pop(ident, None)

    @callback
    def _care_failed(self, now: datetime) -> None:
        """Show a Repairs issue once the care schedule has been unreadable for CARE_ISSUE_AFTER."""
        if self._care_failing_since is None:
            self._care_failing_since = now
            self._save_care_failing_since()
        if now - self._care_failing_since < CARE_ISSUE_AFTER:
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._care_issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="care_schedule_unreadable",
            translation_placeholders={
                "days": str(CARE_ISSUE_AFTER.days),
            },
        )

    @callback
    def _save_care_failing_since(self) -> None:
        """Keep the start of a care schedule failure in the entry data. Data changes do not reload."""
        data = dict(self.config_entry.data)
        if self._care_failing_since is None:
            data.pop(DATA_CARE_FAILING_SINCE, None)
        else:
            data[DATA_CARE_FAILING_SINCE] = self._care_failing_since.isoformat()
        if data != self.config_entry.data:
            self.hass.config_entries.async_update_entry(self.config_entry, data=data)

    @callback
    def _care_ok(self) -> None:
        if self._care_failing_since is None:
            return
        self._care_failing_since = None
        self._save_care_failing_since()
        ir.async_delete_issue(self.hass, DOMAIN, self._care_issue_id)

    @callback
    def _session_expired(self) -> None:
        """Show a Repairs issue and start re-authentication. Safe to call more than once."""
        if not self._expired_logged:
            # Keepalive keeps failing every 10 minutes until the user logs in again. Log it once.
            _LOGGER.warning(
                "The Vklass session has expired, re-authentication is needed"
            )
            self._expired_logged = True
        self._create_session_issue()
        self.config_entry.async_start_reauth(self.hass)

    @callback
    def _session_ok(self) -> None:
        """Remove the Repairs issue once a refresh has worked again."""
        self._expired_logged = False
        ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)

    def _keepalive_paused(self) -> bool:
        """Password logins sign in again on demand, so the light refresh rests at night. Cookie logins never pause."""
        if DATA_COOKIE in self.config_entry.data:
            return False
        hour = datetime.now().hour
        if KEEPALIVE_QUIET_START_HOUR > KEEPALIVE_QUIET_END_HOUR:
            return hour >= KEEPALIVE_QUIET_START_HOUR or hour < KEEPALIVE_QUIET_END_HOUR
        return KEEPALIVE_QUIET_START_HOUR <= hour < KEEPALIVE_QUIET_END_HOUR

    def _skip_on_weekend(self, now: datetime) -> bool:
        """On Saturdays and Sundays, run once a day from WEEKEND_LIGHT_REFRESH_HOUR. Weekdays never skip."""
        if now.weekday() < 5:
            return False
        if (
            now.hour < WEEKEND_LIGHT_REFRESH_HOUR
            or self._weekend_refresh_day == now.date()
        ):
            return True
        self._weekend_refresh_day = now.date()
        return False

    @callback
    def async_set_keepalive_interval(self, interval: timedelta) -> None:
        """Use another light refresh interval from now on. Used by the number entity."""
        if interval == self._keepalive_interval:
            return
        self._keepalive_interval = interval
        _LOGGER.debug(
            "Light refresh interval set to %d min", interval.total_seconds() // 60
        )
        self._start_keepalive()

    @callback
    def _start_keepalive(self) -> None:
        self._cancel_keepalive()
        self._keepalive_unsub = async_track_time_interval(
            self.hass, self.async_keepalive, self._keepalive_interval
        )

    @callback
    def _cancel_keepalive(self) -> None:
        if self._keepalive_unsub is not None:
            self._keepalive_unsub()
            self._keepalive_unsub = None

    @staticmethod
    def _recent_news(news: list[NewsItem]) -> list[NewsItem]:
        """The articles of the last NEWS_DAYS days, shown by the news sensor."""
        recent = {id(a) for a in published_within(news, NEWS_DAYS)}
        return [a for a in news if id(a) in recent]

    @callback
    def _archive_news(self, news: Sequence[Mapping[str, Any]]) -> None:
        """Announce new articles in the background, so downloads never hold up a refresh."""
        self.config_entry.async_create_background_task(
            self.hass, self.news_archive.async_process(news), "vklass news archive"
        )

    async def _async_scheduled_refresh(self, _now: datetime) -> None:
        await self.async_refresh()

    async def async_keepalive(self, _now: datetime | None = None) -> None:
        """Light refresh: unread counters and news. Also keeps the session alive."""
        if self._keepalive_paused() or self.data is None:
            return
        if self._skip_on_weekend(datetime.now()):
            return
        try:
            scoreboard = await self.client.get_scoreboard()
            all_news = await self.client.get_news(
                days=self.news_archive.settings.lookback_days
            )
        except VklassAuthError:
            self._session_expired()
            return
        except VklassConnectionError as err:
            _LOGGER.debug("Vklass light refresh failed: %s", err)
            return
        self._session_ok()
        self.data.scoreboard = scoreboard
        news = self._recent_news(all_news)
        self.data.news = news
        self.data.news_summary = summarize_news(news)
        self._archive_news(all_news)
        _LOGGER.debug(
            "Hourly check done: unread messages, notifications and %d news articles updated",
            len(news),
        )
        # Not async_set_updated_data: it logs "Manually updated vklass data", which reads as if
        # someone pressed something. The data object is updated in place, so only notify the entities.
        self.async_update_listeners()

    async def async_report_absence_today(self, student_id: int) -> AbsenceReportResult:
        """Report an absence for today for one child."""
        return await self.client.report_absence_today(student_id, datetime.now())

    async def async_get_calendar_events(
        self, student_id: int, start: datetime, end: datetime
    ) -> list[CalendarItem]:
        """Fetch calendar events for one child in a date range."""
        return await self.client.get_calendar(student_id, start, end)

    async def async_presence_refresh(self, _now: datetime | None = None) -> None:
        """During school start, refresh attendance and care times, and nothing else."""
        now = datetime.now()
        if not is_presence_window(now) or self.data is None:
            return
        if care_today(self.data.children, now.date()) is False:
            _LOGGER.debug("Presence refresh skipped: no child has care today")
            return
        try:
            await self._async_fetch_presence()
        except VklassAuthError:
            self._session_expired()
            return
        except VklassConnectionError as err:
            _LOGGER.debug("Presence refresh failed: %s", err)
            return
        _LOGGER.debug("Presence refresh completed")
        self.async_update_listeners()
        self._schedule_next_boundary(self.data.children)

    async def async_recompute(self, _now: datetime | None = None) -> None:
        """Recompute clock-dependent values from stored data. No network calls."""
        if self.data is None:
            return
        _recompute(self.data.children, datetime.now(), self.config_entry.options)
        self.async_update_listeners()
        self._schedule_next_boundary(self.data.children)

    def cancel_boundary(self) -> None:
        """Stop the wake-up for the next lesson boundary."""
        if self._boundary_unsub is not None:
            self._boundary_unsub()
            self._boundary_unsub = None

    def _schedule_next_boundary(self, children: dict[str, ChildData]) -> None:
        """Wake up right after the next lesson starts or ends, so the next lesson sensor changes on time."""
        self.cancel_boundary()
        now = datetime.now()
        when = next_lesson_boundary(children, now)
        if when is None:
            return
        delay = (when - now).total_seconds() + 1
        self._boundary_unsub = async_call_later(self.hass, delay, self._on_boundary)

    @callback
    def _on_boundary(self, _now: datetime) -> None:
        self._boundary_unsub = None
        if self.data is None:
            return
        _recompute(self.data.children, datetime.now(), self.config_entry.options)
        self.async_update_listeners()
        self._schedule_next_boundary(self.data.children)

    async def _async_update_data(self) -> VklassData:
        try:
            data = await self._async_fetch()
            self._schedule_next_boundary(data.children)
            self._remove_stale_devices(data.children)
            self._session_ok()
            return data
        except VklassAuthError as err:
            self._create_session_issue()
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="login_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        except VklassConnectionError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    async def _async_fetch(self) -> VklassData:
        """Full refresh."""
        _t0 = time.monotonic()
        await self.client.ensure_login()
        raw_children = await self.client.get_children(self._known_children())
        self._remember_children(raw_children)
        children = {key: ChildData.from_api(raw) for key, raw in raw_children.items()}
        overrides: dict[str, int] = self.config_entry.options.get(OPTION_SCHOOL_IDS, {})

        # School ids: discovered automatically, kept if found, and overridable in the options flow.
        for child in children.values():
            if child.id is None:
                child.school_candidates = []
                continue
            if child.id not in self._discovered:
                found = await self.client.discover_school_ids(child.id)
                if found:
                    self._discovered[child.id] = found
                    self._save_discovered()
            candidates = set(self._discovered.get(child.id, []))
            if child.school_id is not None:
                candidates.add(child.school_id)
            child.school_candidates = sorted(candidates)

            key = str(child.id)
            if key in overrides:
                child.school_id = int(overrides[key])
            elif child.school_id is None and candidates:
                preferred = self._discovered.get(child.id) or []
                child.school_id = preferred[0] if preferred else min(candidates)

        # A broken care page should not take calendar and news down with it.
        care_error: str | None = None
        care: dict[int, CareChild]
        try:
            care = await self.client.get_care_schedule()
            self._care_available = True
            self._failing_sources.discard("care")
            self._care_ok()
        except VklassNotAvailableError:
            if self._care_available is not False:
                _LOGGER.debug(
                    "No care schedule for this account: care entities stay empty"
                )
            self._care_available = False
            self._failing_sources.discard("care")
            self._care_ok()
            care = {}
        except VklassConnectionError as err:
            self._log_source_failure("care", "care schedule", err)
            self._care_failed(datetime.now())
            care = {}
            care_error = str(err)
        if self._care_available:
            await self._async_ensure_shown_week(care)

        try:
            absences: (
                dict[int, list[AbsenceReport]] | None
            ) = await self.client.get_absences()
            self._failing_sources.discard("absences")
        except VklassConnectionError as err:
            self._log_source_failure("absences", "absences", err)
            absences = None

        now = datetime.now()
        for key, child in children.items():
            events: list[CalendarItem] = []
            if child.id is not None:
                events = await self.client.get_calendar(child.id)
            child.calendar_events = events
            if child.id is not None:
                child.assignment_items = await self._async_assignments(
                    child.id, events, child.name
                )
            child.care_raw = care.get(child.id) if child.id is not None else None
            if absences is None:
                child.absence_reports = None
            else:
                child.absence_reports = (
                    absences.get(child.id, []) if child.id is not None else []
                )

            if care_error is None and child.id not in care:
                _LOGGER.debug("Care status: a child has no care schedule")

            if child.id is not None and child.school_id is not None:
                child.apply(
                    await self._async_school_data(
                        key, child.id, child.school_id, now.date()
                    )
                )

        _recompute(children, now, self.config_entry.options)
        self._announce_new_assignments(children)

        try:
            scoreboard = await self.client.get_scoreboard()
            self._failing_sources.discard("scoreboard")
        except VklassConnectionError as err:
            self._log_source_failure("scoreboard", "scoreboard", err)
            scoreboard = {}

        _elapsed = time.monotonic() - _t0
        _LOGGER.debug(
            "Vklass refresh completed in %.1f s (%d children)", _elapsed, len(children)
        )
        if _elapsed > 60:
            _LOGGER.warning(
                "Vklass refresh took %.0f s. Enable debug logging to see per-step timing.",
                _elapsed,
            )
        all_news = await self.client.get_news(
            days=self.news_archive.settings.lookback_days
        )
        self._archive_news(all_news)
        news = self._recent_news(all_news)
        return VklassData(
            children=children,
            news=news,
            # Built once per refresh, so the news sensor's properties only return data
            news_summary=summarize_news(news),
            scoreboard=scoreboard,
        )

    async def _async_assignments(
        self, student_id: int, events: list[CalendarItem], child_name: str = ""
    ) -> list[Assignment]:
        """Assignments in the next ASSIGNMENT_DAYS days, with files and assessment type.

        `events` is the first CALENDAR_DAYS of the window, already fetched for the calendar.
        A failure here never fails the refresh: assignments then come without details.
        """
        found = list(events)
        start = (
            datetime.now()
            .astimezone()
            .replace(hour=0, minute=0, second=0, microsecond=0)
        )
        try:
            for offset in range(CALENDAR_DAYS, ASSIGNMENT_DAYS, CALENDAR_DAYS):
                chunk_start = start + timedelta(days=offset)
                chunk_end = start + timedelta(
                    days=min(offset + CALENDAR_DAYS, ASSIGNMENT_DAYS)
                )
                found += await self.client.get_calendar(
                    student_id, chunk_start, chunk_end
                )
            self._failing_sources.discard("assignments")
        except VklassConnectionError as err:
            self._log_source_failure("assignments", "assignments", err)

        fetched = 0
        for event in found:
            event_id, url = event.get("id"), event.get("url")
            if (
                event.get("category") != "assignment"
                or event.get("cancelled")
                or event_id is None
                or not url
            ):
                continue
            if fetched >= ASSIGNMENT_DETAILS_MAX:
                break
            fetched += 1
            try:
                self._assignment_details[
                    event_id
                ] = await self.client.get_event_details(url)
                self._failing_sources.discard("assignment_details")
            except VklassConnectionError as err:
                self._log_source_failure("assignment_details", "assignment page", err)
        items = build_assignments(found, self._assignment_details)
        settings = self.news_archive.settings
        if not settings.download:
            return items
        try:
            return await self._assignment_files.async_attach(
                items, settings.retention_days, child_name or None
            )
        except Exception:  # Saving files must never fail the refresh
            _LOGGER.exception("Could not save assignment attachments")
            return items

    @callback
    def _announce_new_assignments(self, children: Mapping[str, ChildData]) -> None:
        """Fire EVENT_NEW_ASSIGNMENT for each assignment not seen before. The first refresh only records."""
        current: dict[int, tuple[ChildData, Assignment]] = {
            a["id"]: (child, a)
            for child in children.values()
            for a in child.assignment_items
            if a["id"] is not None
        }
        # Details of assignments no longer listed are not needed again
        for stale in set(self._assignment_details) - set(current):
            del self._assignment_details[stale]
        if self._seen_assignments is not None:
            for assignment_id in current.keys() - self._seen_assignments:
                child, assignment = current[assignment_id]
                self.hass.bus.async_fire(
                    EVENT_NEW_ASSIGNMENT,
                    {"child": child.name, "student_id": child.id, **assignment},
                )
            self._seen_assignments |= current.keys()
        else:
            self._seen_assignments = set(current)

    async def _async_fetch_presence(self) -> None:
        """Attendance (welcome page) and care times (care schedule)."""
        await self.client.ensure_login()
        fresh = await self.client.get_children(self._known_children())
        care: dict[int, CareChild] | None = None
        if self._care_available is not False:
            try:
                care = await self.client.get_care_schedule()
            except VklassNotAvailableError:
                self._care_available = False
            else:
                self._care_available = True
                self._care_ok()
                await self._async_ensure_shown_week(care)
        now = datetime.now()
        for key, child in self.data.children.items():
            new = fresh.get(key)
            if new is not None:
                child.caretime = new["caretime"]
                child.check = new["check"]
                child.food = new["food"]
            if care is not None:
                child.care_raw = care.get(child.id) if child.id is not None else None
        _recompute(self.data.children, now, self.config_entry.options)

    async def _async_ensure_shown_week(self, care: dict[int, CareChild]) -> None:
        """The overview page covers about four weeks. If the week shown is not in it, load that week too."""
        monday = shown_week_monday(datetime.now().date())
        if any(monday.isoformat() in entry["schedule"] for entry in care.values()):
            return
        try:
            days = await self.client.get_care_days(monday)
        except VklassConnectionError as err:
            _LOGGER.debug(
                "Could not load the care schedule for the shown week: %s", err
            )
            return
        for student_id, schedule in days.items():
            care.setdefault(student_id, {"holidays": [], "schedule": {}})[
                "schedule"
            ].update(schedule)
        _LOGGER.debug("Care schedule for the shown week loaded from the week view")

    async def _async_school_data(
        self, key: str, student_id: int, school_id: int, today: date
    ) -> dict[str, Any]:
        """Grades and courses, fetched at the first refresh on a Friday and reused until the next Friday.

        Also fetched after a restart of Home Assistant, since the cache is kept in memory.
        """
        # The most recent SCHOOL_DATA_WEEKDAY, today included
        since = today - timedelta(days=(today.weekday() - SCHOOL_DATA_WEEKDAY) % 7)
        if self._school_cache_since != since:
            self._school_cache = {}
            self._school_cache_since = since
        cached = self._school_cache.get(key)
        if cached is not None and cached[0] == school_id:
            return cached[1]
        data = await self._async_fetch_school_data(student_id, school_id)
        self._school_cache[key] = (school_id, data)
        return data

    def _known_children(self) -> dict[int, str]:
        """Names of children seen before: the children's devices, then the saved list (which wins)."""
        entry_id = self.config_entry.entry_id
        known: dict[int, str] = {}
        registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(registry, entry_id):
            for domain, ident in device.identifiers:
                key = ident.removeprefix(f"{entry_id}_")
                if domain == DOMAIN and key != ident and key.isdigit() and device.name:
                    known[int(key)] = device.name
        stored: dict[str, str] = self.config_entry.data.get(DATA_KNOWN_CHILDREN, {})
        known.update({int(sid): name for sid, name in stored.items()})
        return known

    @callback
    def _remember_children(self, children: Mapping[str, Mapping[str, Any]]) -> None:
        """Keep each child's name and id in the entry data. Placeholder names are not kept."""
        stored: dict[str, str] = dict(
            self.config_entry.data.get(DATA_KNOWN_CHILDREN, {})
        )
        for key, child in children.items():
            name = child["name"]
            if name and not name.startswith("Student "):
                stored[key] = name
        if stored != self.config_entry.data.get(DATA_KNOWN_CHILDREN, {}):
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data={**self.config_entry.data, DATA_KNOWN_CHILDREN: stored},
            )

    @callback
    def _save_discovered(self) -> None:
        """Keep discovered school ids in the entry data. Data changes do not reload the entry."""
        stored = {str(k): v for k, v in self._discovered.items()}
        if self.config_entry.data.get(DATA_SCHOOL_IDS) == stored:
            return
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            data={**self.config_entry.data, DATA_SCHOOL_IDS: stored},
        )

    async def _async_fetch_school_data(
        self, student_id: int, school_id: int
    ) -> dict[str, Any]:
        """Grades (grades 7-9 style) and courses (judgements). Either may be missing for a school."""
        data: dict[str, Any] = {}
        try:
            data.update(
                summarize_grades(await self.client.get_grades(student_id, school_id))
            )
        except VklassConnectionError as err:
            _LOGGER.debug("No grades for a child: %s", err)
            data.update(summarize_grades(None))
        try:
            data.update(
                summarize_courses(await self.client.get_courses(student_id, school_id))
            )
        except VklassConnectionError as err:
            _LOGGER.debug("No courses for a child: %s", err)
            data.update(summarize_courses(None))
        return data
