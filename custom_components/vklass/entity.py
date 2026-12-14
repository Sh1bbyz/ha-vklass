"""Shared base for per-child Vklass entities.

Children are keyed internally by student id. The device and entity names come from the child's name.
"""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import VklassCoordinator
from .models import ChildData
from .summaries import entity_enabled_by_default


class VklassChildEntity(CoordinatorEntity[VklassCoordinator]):
    """An entity belonging to one child's device."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: VklassCoordinator,
        entry: ConfigEntry,
        child_key: str,
        key: str,
    ) -> None:
        super().__init__(coordinator)
        self._child_key = child_key
        child = coordinator.data.children[child_key]
        # Shown while the child is missing from the data, until its device is removed
        self._last_child = child

        self._attr_unique_id = f"{entry.entry_id}_{child_key}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_{child_key}")},
            name=child.name,
            manufacturer="Vklass",
        )
        self._attr_entity_registry_enabled_default = entity_enabled_by_default(
            child, key
        )

    async def async_update(self) -> None:
        """Called by homeassistant.update_entity. Refreshes all Vklass data."""
        await self.coordinator.async_request_refresh()

    @property
    def child(self) -> ChildData:
        return self.coordinator.data.children.get(self._child_key, self._last_child)

    @property
    def available(self) -> bool:
        return super().available and self._child_key in self.coordinator.data.children


@callback
def async_add_child_entities(
    coordinator: VklassCoordinator,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    build: Callable[[str, ChildData], list[VklassChildEntity]],
) -> None:
    """Add per-child entities now and for children that appear later.

    Call once per platform. `build` returns the entities for one child (may be empty).
    A child that goes missing keeps its entities, shown as unavailable. When the coordinator
    removes the child's device, Home Assistant removes the entities, and the child can be added again.
    """
    added: set[str] = set()
    devices = dr.async_get(coordinator.hass)

    @callback
    def _sync() -> None:
        for key in [k for k in added if k not in coordinator.data.children]:
            ident = (DOMAIN, f"{entry.entry_id}_{key}")
            if devices.async_get_device(identifiers={ident}) is None:
                added.discard(key)
        new: list[VklassChildEntity] = []
        for key, child in coordinator.data.children.items():
            if key not in added:
                added.add(key)
                new.extend(build(key, child))
        if new:
            async_add_entities(new)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))
