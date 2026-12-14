"""Number entities for Vklass. Only the interval of the light refresh (messages, notifications, news)."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.components.number import (
    NumberEntityDescription,
    NumberMode,
    RestoreNumber,
)
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import VklassConfigEntry
from .const import DOMAIN, KEEPALIVE_INTERVAL
from .coordinator import VklassCoordinator

# Setting the value makes no request
PARALLEL_UPDATES = 0

KEEPALIVE_DESCRIPTION = NumberEntityDescription(
    key="keepalive_interval",
    translation_key="keepalive_interval",
    entity_category=EntityCategory.CONFIG,
    # The unique id keeps its old key so existing entities stay. Off unless the user turns it on.
    entity_registry_enabled_default=False,
    native_min_value=15,
    native_max_value=240,
    native_step=1,
    native_unit_of_measurement=UnitOfTime.MINUTES,
    mode=NumberMode.BOX,
)


class VklassKeepaliveNumber(RestoreNumber):
    """Minutes between light refreshes. The value survives restarts."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self, coordinator: VklassCoordinator, entry: VklassConfigEntry
    ) -> None:
        self.entity_description = KEEPALIVE_DESCRIPTION
        self._coordinator = coordinator
        self._attr_unique_id = f"{entry.entry_id}_{KEEPALIVE_DESCRIPTION.key}"
        self._attr_native_value = KEEPALIVE_INTERVAL.total_seconds() / 60
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Vklass",
            manufacturer="Vklass",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            self._apply(last.native_value)

    async def async_will_remove_from_hass(self) -> None:
        # Disabled or removed: go back to the built-in interval
        self._coordinator.async_set_keepalive_interval(KEEPALIVE_INTERVAL)

    async def async_set_native_value(self, value: float) -> None:
        self._apply(value)
        self.async_write_ha_state()

    def _apply(self, value: float) -> None:
        self._attr_native_value = value
        self._coordinator.async_set_keepalive_interval(timedelta(minutes=value))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VklassConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([VklassKeepaliveNumber(entry.runtime_data, entry)])
