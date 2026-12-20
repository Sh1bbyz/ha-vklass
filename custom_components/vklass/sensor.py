"""Sensor platform for Vklass."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import VklassConfigEntry
from .const import DOMAIN
from .coordinator import VklassCoordinator
from .entity import VklassChildEntity, async_add_child_entities
from .models import ChildData, VklassData

# Entities only read coordinator data
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class VklassChildSensorDescription(SensorEntityDescription):
    value_fn: Callable[[ChildData], StateType]
    attrs_fn: Callable[[ChildData], dict[str, Any]] | None = None


CHILD_SENSORS: tuple[VklassChildSensorDescription, ...] = (
    VklassChildSensorDescription(
        key="care_time",
        translation_key="care_time",
        value_fn=lambda c: c.caretime,
        attrs_fn=lambda c: {"week": c.care_week or []},
    ),
    VklassChildSensorDescription(
        key="attendance",
        translation_key="attendance",
        value_fn=lambda c: c.check,
    ),
    VklassChildSensorDescription(
        key="next_lesson",
        translation_key="next_lesson",
        value_fn=lambda c: (c.next_event or {}).get("title"),
        attrs_fn=lambda c: dict(c.next_event or {}),
    ),
    VklassChildSensorDescription(
        key="care_tomorrow",
        translation_key="care_tomorrow",
        value_fn=lambda c: (c.care_tomorrow or {}).get("state"),
        attrs_fn=lambda c: {
            k: v for k, v in (c.care_tomorrow or {}).items() if k != "state"
        },
    ),
    VklassChildSensorDescription(
        key="assignments",
        translation_key="assignments",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda c: len(c.assignments),
        attrs_fn=lambda c: {"assignments": list(c.assignments)},
    ),
    VklassChildSensorDescription(
        key="absences_upcoming",
        translation_key="absences_upcoming",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda c: c.absences_upcoming,
        attrs_fn=lambda c: {"absences": c.absences or []},
    ),
    VklassChildSensorDescription(
        key="menu",
        translation_key="menu",
        value_fn=lambda c: c.menu_state,
        attrs_fn=lambda c: {
            "date": c.menu_date,
            "days": c.menu_days or [],
        },
    ),
)


GRADE_SENSORS: tuple[VklassChildSensorDescription, ...] = (
    VklassChildSensorDescription(
        key="merit_value",
        translation_key="merit_value",
        value_fn=lambda c: c.merit_value,
        attrs_fn=lambda c: {
            "term": c.merit_term,
            "history": c.merit_history or {},
        },
    ),
    VklassChildSensorDescription(
        key="current_grades",
        translation_key="current_grades",
        value_fn=lambda c: (
            None if c.grade_term is None else len(c.grades_current or {})
        ),
        attrs_fn=lambda c: {
            "term": c.grade_term,
            "grades": c.grades_current or {},
            "history": c.grades_history or {},
        },
    ),
)


COURSE_SENSORS: tuple[VklassChildSensorDescription, ...] = (
    VklassChildSensorDescription(
        key="courses_active",
        translation_key="courses_active",
        value_fn=lambda c: c.courses_active,
        attrs_fn=lambda c: {"courses": c.courses or []},
    ),
    VklassChildSensorDescription(
        key="course_attendance",
        translation_key="course_attendance",
        native_unit_of_measurement="%",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda c: c.courses_attendance,
    ),
)


class VklassChildSensor(VklassChildEntity, SensorEntity):
    entity_description: VklassChildSensorDescription

    def __init__(
        self,
        coordinator: VklassCoordinator,
        entry: ConfigEntry,
        child_name: str,
        description: VklassChildSensorDescription,
    ) -> None:
        super().__init__(coordinator, entry, child_name, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType:
        return self.entity_description.value_fn(self.child)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        fn = self.entity_description.attrs_fn
        return fn(self.child) if fn else None


@dataclass(frozen=True, kw_only=True)
class VklassServiceSensorDescription(SensorEntityDescription):
    value_fn: Callable[[VklassData], StateType]
    attrs_fn: Callable[[VklassData], dict[str, Any]] | None = None


SERVICE_SENSORS: tuple[VklassServiceSensorDescription, ...] = (
    VklassServiceSensorDescription(
        key="news",
        translation_key="news",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.news_summary.count,
        attrs_fn=lambda d: d.news_summary.as_attributes(),
    ),
    VklassServiceSensorDescription(
        key="messages",
        translation_key="messages",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.scoreboard.get("messages"),
    ),
    VklassServiceSensorDescription(
        key="notifications",
        translation_key="notifications",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.scoreboard.get("notifications"),
    ),
)


class VklassServiceSensor(CoordinatorEntity[VklassCoordinator], SensorEntity):
    """Account-level counter, attached to the Vklass service device."""

    _attr_has_entity_name = True
    entity_description: VklassServiceSensorDescription

    def __init__(
        self,
        coordinator: VklassCoordinator,
        entry: VklassConfigEntry,
        description: VklassServiceSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Vklass",
            manufacturer="Vklass",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_update(self) -> None:
        """Called by homeassistant.update_entity. Refreshes all Vklass data."""
        await self.coordinator.async_request_refresh()

    @property
    def native_value(self) -> StateType:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        fn = self.entity_description.attrs_fn
        return fn(self.coordinator.data) if fn else None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VklassConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        VklassServiceSensor(coordinator, entry, d) for d in SERVICE_SENSORS
    )
    # Grades and course judgements are always created. Their values stay unknown until a school id is known.
    descriptions = (*CHILD_SENSORS, *GRADE_SENSORS, *COURSE_SENSORS)
    async_add_child_entities(
        coordinator,
        entry,
        async_add_entities,
        lambda key, child: [
            VklassChildSensor(coordinator, entry, key, description)
            for description in descriptions
        ],
    )
