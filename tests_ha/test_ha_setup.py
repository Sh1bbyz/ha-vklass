"""Setup, entities and unload in a real Home Assistant. Invented data only."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vklass.const import (
    AUTH_PASSWORD,
    CONF_AUTH_METHOD,
    DATA_PASSWORD,
    DATA_SCHOOL_IDS,
    DATA_USERNAME,
    DOMAIN,
)
from custom_components.vklass.models import ChildData, VklassData

from .conftest import STUDENT_A, FakeVklassClient, make_child


@pytest.fixture
async def loaded_entry(
    hass: HomeAssistant, fake_client: FakeVklassClient
) -> AsyncGenerator[MockConfigEntry]:
    """A loaded entry. Unloaded afterwards, so no timers are left running."""
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def _entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Vklass (test)",
        unique_id="test-user",
        data={
            CONF_AUTH_METHOD: AUTH_PASSWORD,
            DATA_USERNAME: "test-user",
            DATA_PASSWORD: "test-pass",
        },
    )


async def test_setup_creates_entities_and_unloads(
    hass: HomeAssistant, fake_client: FakeVklassClient, loaded_entry: MockConfigEntry
) -> None:
    entry = loaded_entry

    assert entry.state is ConfigEntryState.LOADED
    data = entry.runtime_data.data
    assert isinstance(data, VklassData)
    assert all(isinstance(c, ChildData) for c in data.children.values())
    assert data.children[str(STUDENT_A)].care_today["state"] == "07:30-16:00"

    registry = er.async_get(hass)
    entities = er.async_entries_for_config_entry(registry, entry.entry_id)
    assert entities
    platforms = {e.domain for e in entities}
    assert {"sensor", "binary_sensor", "calendar", "button", "number"} <= platforms

    # Every entity has a translated name, not a fallback
    for entity in entities:
        assert entity.translation_key or entity.original_name, entity.entity_id

    messages = next(e for e in entities if e.unique_id == f"{entry.entry_id}_messages")
    state = hass.states.get(messages.entity_id)
    assert state is not None
    assert state.state == "2"

    # The hourly light refresh updates the counters without a full refresh
    calls_before = fake_client.calls.count("children")
    await entry.runtime_data.async_keepalive()
    await hass.async_block_till_done()
    assert fake_client.calls.count("children") == calls_before

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_interval_number_is_disabled_by_default(
    hass: HomeAssistant, fake_client: FakeVklassClient, loaded_entry: MockConfigEntry
) -> None:
    entry = loaded_entry

    registry = er.async_get(hass)
    number = registry.async_get_entity_id(
        "number", DOMAIN, f"{entry.entry_id}_keepalive_interval"
    )
    assert number is not None
    assert (
        registry.async_get(number).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    )


async def test_school_ids_are_kept_and_not_looked_up_again(
    hass: HomeAssistant, fake_client: FakeVklassClient, loaded_entry: MockConfigEntry
) -> None:
    entry = loaded_entry
    assert fake_client.calls.count("discover") == 2
    assert entry.data[DATA_SCHOOL_IDS] == {str(STUDENT_A): [9001], "900002": [9001]}
    # Saving the ids must not reload the entry
    assert entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert fake_client.calls.count("discover") == 2


async def test_grades_and_courses_are_not_fetched_again_the_same_week(
    hass: HomeAssistant, fake_client: FakeVklassClient, loaded_entry: MockConfigEntry
) -> None:
    entry = loaded_entry
    assert fake_client.calls.count("grades") == 2

    await entry.runtime_data.async_refresh()
    assert fake_client.calls.count("grades") == 2
    assert fake_client.calls.count("children") == 2


async def test_diagnostics_have_no_personal_data(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    from custom_components.vklass.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    entry = loaded_entry

    text = repr(await async_get_config_entry_diagnostics(hass, entry))
    for secret in ("test-user", "test-pass", "Test Child A", str(STUDENT_A)):
        assert secret not in text, secret


async def test_version_is_logged_at_start(
    hass: HomeAssistant,
    fake_client: FakeVklassClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    manifest = (
        Path(__file__).resolve().parents[1] / "custom_components/vklass/manifest.json"
    )
    version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
    caplog.set_level(logging.DEBUG, logger="custom_components.vklass")
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert f"Vklass {version} starting" in caplog.text
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_new_child_gets_entities_without_reload(
    hass: HomeAssistant, fake_client: FakeVklassClient, loaded_entry: MockConfigEntry
) -> None:
    registry = er.async_get(hass)
    before = len(er.async_entries_for_config_entry(registry, loaded_entry.entry_id))
    fake_client.children["900003"] = make_child(900003, "Test Child C")

    await loaded_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    entities = er.async_entries_for_config_entry(registry, loaded_entry.entry_id)
    assert len(entities) > before
    assert any("_900003_" in (e.unique_id or "") for e in entities)


async def test_child_that_returns_gets_entities_again(
    hass: HomeAssistant, fake_client: FakeVklassClient, loaded_entry: MockConfigEntry
) -> None:
    child = fake_client.children.pop("900002")
    for _ in range(2):
        await loaded_entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
    fake_client.children["900002"] = child
    await loaded_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    entities = er.async_entries_for_config_entry(registry, loaded_entry.entry_id)
    assert any("_900002_" in (e.unique_id or "") for e in entities)


async def test_device_of_a_removed_child_goes_after_two_refreshes(
    hass: HomeAssistant, fake_client: FakeVklassClient, loaded_entry: MockConfigEntry
) -> None:
    devices = dr.async_get(hass)
    ident = (DOMAIN, f"{loaded_entry.entry_id}_900002")
    assert devices.async_get_device(identifiers={ident}) is not None

    entities = er.async_get(hass)
    calendar_id = entities.async_get_entity_id(
        "calendar", DOMAIN, f"{loaded_entry.entry_id}_900002_schedule"
    )

    del fake_client.children["900002"]
    await loaded_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    # One refresh without the child is not enough: its entities are only unavailable
    assert devices.async_get_device(identifiers={ident}) is not None
    assert calendar_id is not None
    state = hass.states.get(calendar_id)
    assert state is not None and state.state == "unavailable"

    await loaded_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert devices.async_get_device(identifiers={ident}) is None
    assert entities.async_get(calendar_id) is None
    # The account device stays
    assert devices.async_get_device(identifiers={(DOMAIN, loaded_entry.entry_id)})
