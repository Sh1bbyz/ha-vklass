"""The Vklass integration."""

from __future__ import annotations

import logging
from typing import Final

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .assignment_files import AssignmentFileView
from .const import DOMAIN
from .coordinator import VklassConfigEntry, VklassCoordinator
from .services import async_register_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.CALENDAR,
    Platform.BUTTON,
    Platform.NUMBER,
]

CONFIG_VERSION: Final = 1

# Set up from the UI only
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


__all__ = ["VklassConfigEntry"]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the services and the assignment file view once, so they exist even before an entry is loaded."""
    async_register_services(hass)
    hass.http.register_view(AssignmentFileView())
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: VklassConfigEntry) -> bool:
    """Migrate old config entries. Only version 1 exists so far, so nothing needs converting."""
    _LOGGER.debug("Vklass config entry is at version %s", entry.version)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: VklassConfigEntry) -> bool:
    integration = await async_get_integration(hass, DOMAIN)
    _LOGGER.debug("Vklass %s starting", integration.version)
    coordinator = VklassCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    coordinator.async_start(entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: VklassConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: VklassConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow deleting a child's device in the UI once the child is no longer on the account."""
    return not entry.runtime_data.is_current_device(device.identifiers)
