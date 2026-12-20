"""Calendar platform: one schedule calendar per child."""

from __future__ import annotations

from datetime import datetime, time, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import VklassConfigEntry
from .const import (
    CALENDAR_CATEGORIES,
    OPTION_CALENDAR_CATEGORIES,
    OPTION_HIDE_MULTIDAY_ALLDAY,
)
from .coordinator import VklassCoordinator
from .entity import VklassChildEntity, async_add_child_entities
from .models import CalendarItem, ChildData
from .summaries import is_multiday_all_day

# Entities only read coordinator data
PARALLEL_UPDATES = 0


def _to_calendar_event(event: CalendarItem) -> CalendarEvent:
    start = datetime.fromisoformat(event["start"])
    raw_end = event.get("end")
    end = datetime.fromisoformat(raw_end) if raw_end else start + timedelta(hours=1)

    if event.get("all_day"):
        # Home Assistant expects an exclusive end date for all-day events
        start_value = start.date()
        end_value = (
            end.date() if end.time() == time(0) else end.date() + timedelta(days=1)
        )
        if end_value <= start_value:
            end_value = start_value + timedelta(days=1)
    else:
        start_value = start.astimezone()
        end_value = end.astimezone()

    return CalendarEvent(
        summary=event.get("title") or event.get("code") or "",
        start=start_value,
        end=end_value,
        location=event.get("location"),
        # The assignment's or event's own text where there is one, else its category
        description=event.get("description") or event.get("category"),
    )


class VklassChildCalendar(VklassChildEntity, CalendarEntity):
    _attr_translation_key = "schedule"

    def __init__(
        self, coordinator: VklassCoordinator, entry: VklassConfigEntry, child_key: str
    ) -> None:
        super().__init__(coordinator, entry, child_key, "schedule")
        self._entry = entry

    def _allowed(self) -> set[str]:
        return set(
            self._entry.options.get(OPTION_CALENDAR_CATEGORIES, CALENDAR_CATEGORIES)
        )

    def _hidden(self, event: CalendarItem) -> bool:
        return bool(
            self._entry.options.get(OPTION_HIDE_MULTIDAY_ALLDAY, False)
        ) and is_multiday_all_day(event)

    @property
    def event(self) -> CalendarEvent | None:
        """The next event that has not ended yet, computed by the coordinator."""
        raw = self.child.next_calendar_event
        return _to_calendar_event(raw) if raw else None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Events for the range Home Assistant asks for, fetched from Vklass."""
        student_id = self.child.id
        if student_id is None:
            return []
        allowed = self._allowed()
        raw_events = await self.coordinator.async_get_calendar_events(
            student_id,
            dt_util.as_local(start_date),
            dt_util.as_local(end_date),
        )
        return [
            _to_calendar_event(e)
            for e in raw_events
            if e["category"] in allowed and not e["cancelled"] and not self._hidden(e)
        ]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VklassConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data

    def build(key: str, child: ChildData) -> list[VklassChildEntity]:
        if child.id is None:
            return []
        return [VklassChildCalendar(coordinator, entry, key)]

    async_add_child_entities(coordinator, entry, async_add_entities, build)
