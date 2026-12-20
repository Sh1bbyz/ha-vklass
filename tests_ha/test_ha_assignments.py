"""Assignments sensor and the new-assignment event in a real Home Assistant. Invented data only."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import date, timedelta
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vklass.const import (
    AUTH_PASSWORD,
    CONF_AUTH_METHOD,
    DATA_PASSWORD,
    DATA_USERNAME,
    DOMAIN,
    EVENT_NEW_ASSIGNMENT,
)

from .conftest import STUDENT_A, FakeVklassClient


def _assignment(assignment_id: int, days_ahead: int) -> dict[str, Any]:
    day = (date.today() + timedelta(days=days_ahead)).isoformat()
    return {
        "title": f"Prov {assignment_id}",
        "code": "",
        "start": f"{day}T08:00:00",
        "end": None,
        "event_type": 2,
        "class_name": "vk-cl-event-assignment",
        "category": "assignment",
        "location": None,
        "cancelled": False,
        "all_day": True,
        "id": assignment_id,
        "url": f"https://custodian.vklass.se/Calendar/Assignment/{assignment_id}",
        "description": "Läs kapitel 3",
    }


@pytest.fixture
async def loaded_entry(
    hass: HomeAssistant, fake_client: FakeVklassClient
) -> AsyncGenerator[MockConfigEntry]:
    fake_client.events[STUDENT_A] = [_assignment(1, 1)]
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Vklass (test)",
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
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def _sensor_id(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    for item in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        if item.unique_id.endswith(f"{STUDENT_A}_assignments"):
            return item.entity_id
    raise AssertionError("no assignments sensor for child A")


async def test_assignments_sensor_lists_details(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    state = hass.states.get(_sensor_id(hass, loaded_entry))
    assert state is not None
    assert state.state == "1"
    (item,) = state.attributes["assignments"]
    assert item["title"] == "Prov 1"
    assert item["description"] == "Läs kapitel 3"
    assert item["assessment"] == "Skriftligt"
    assert item["tags"] == ["Prov", "Testämne"]
    assert item["files"][0]["name"] == "Test.pdf"


async def test_new_assignment_fires_event_once(
    hass: HomeAssistant, fake_client: FakeVklassClient, loaded_entry: MockConfigEntry
) -> None:
    fired: list[Event] = []

    @callback
    def listen(event: Event) -> None:
        fired.append(event)

    hass.bus.async_listen(EVENT_NEW_ASSIGNMENT, listen)

    # The first refresh only recorded assignment 1, so a refresh with nothing new fires nothing
    await loaded_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert fired == []

    fake_client.events[STUDENT_A].append(_assignment(2, 3))
    await loaded_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(fired) == 1
    assert fired[0].data["id"] == 2
    assert fired[0].data["child"] == "Test Child A"
    assert fired[0].data["files"][0]["url"] == "https://files.vklass.se/test.pdf"

    await loaded_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(fired) == 1
