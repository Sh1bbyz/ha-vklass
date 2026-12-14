"""Binary sensor platform for Vklass."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import VklassConfigEntry
from .coordinator import VklassCoordinator
from .entity import VklassChildEntity, async_add_child_entities
from .models import ChildData

# Entities only read coordinator data
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class VklassChildBinarySensorDescription(BinarySensorEntityDescription):
    value_fn: Callable[[ChildData], bool | None]
    attrs_fn: Callable[[ChildData], dict[str, Any]] | None = None


CHILD_BINARY_SENSORS: tuple[VklassChildBinarySensorDescription, ...] = (
    VklassChildBinarySensorDescription(
        key="idrott_today",
        translation_key="idrott_today",
        value_fn=lambda c: bool(c.idrott_today),
    ),
    VklassChildBinarySensorDescription(
        key="idrott_tomorrow",
        translation_key="idrott_tomorrow",
        value_fn=lambda c: bool(c.idrott_tomorrow),
    ),
    VklassChildBinarySensorDescription(
        key="holiday_confirmation",
        translation_key="holiday_confirmation",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=lambda c: bool(c.pending_holidays),
        attrs_fn=lambda c: {"holidays": c.pending_holidays or []},
    ),
    VklassChildBinarySensorDescription(
        key="absent_now",
        translation_key="absent_now",
        device_class=BinarySensorDeviceClass.PRESENCE,
        value_fn=lambda c: c.absent_now,
    ),
)


class VklassChildBinarySensor(VklassChildEntity, BinarySensorEntity):
    entity_description: VklassChildBinarySensorDescription

    def __init__(
        self,
        coordinator: VklassCoordinator,
        entry: VklassConfigEntry,
        child_name: str,
        description: VklassChildBinarySensorDescription,
    ) -> None:
        super().__init__(coordinator, entry, child_name, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value_fn(self.child)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        fn = self.entity_description.attrs_fn
        return fn(self.child) if fn else None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VklassConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_child_entities(
        coordinator,
        entry,
        async_add_entities,
        lambda key, child: [
            VklassChildBinarySensor(coordinator, entry, key, d)
            for d in CHILD_BINARY_SENSORS
        ],
    )
