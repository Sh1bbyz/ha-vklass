"""Authorization of the set_care_day service in a real Home Assistant (CWE-862). Invented data only."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from homeassistant.auth.models import User
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import Unauthorized
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vklass.const import (
    AUTH_PASSWORD,
    CONF_AUTH_METHOD,
    DATA_PASSWORD,
    DATA_USERNAME,
    DOMAIN,
)

from .conftest import SCHOOL, STUDENT_A, FakeVklassClient

SERVICE_DATA: dict[str, Any] = {
    "student_id": STUDENT_A,
    "school_id": SCHOOL,
    "date": date.today().isoformat(),
    "start": "08:00",
    "end": "15:00",
}


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="test-user",
        data={
            CONF_AUTH_METHOD: AUTH_PASSWORD,
            DATA_USERNAME: "test-user",
            DATA_PASSWORD: "test-pass",
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_read_only_user_cannot_change_care(
    hass: HomeAssistant, fake_client: FakeVklassClient, hass_read_only_user: User
) -> None:
    entry = await _setup(hass)
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "set_care_day",
            SERVICE_DATA,
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    assert "set_care_day" not in fake_client.calls
    await _unload(hass, entry)


async def test_admin_can_change_care(
    hass: HomeAssistant, fake_client: FakeVklassClient, hass_admin_user: User
) -> None:
    entry = await _setup(hass)
    await hass.services.async_call(
        DOMAIN,
        "set_care_day",
        SERVICE_DATA,
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )
    assert fake_client.calls.count("set_care_day") == 1
    await _unload(hass, entry)


async def test_automation_without_user_can_change_care(
    hass: HomeAssistant, fake_client: FakeVklassClient
) -> None:
    entry = await _setup(hass)
    await hass.services.async_call(DOMAIN, "set_care_day", SERVICE_DATA, blocking=True)
    assert fake_client.calls.count("set_care_day") == 1
    await _unload(hass, entry)
