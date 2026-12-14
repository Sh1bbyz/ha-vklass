"""Config flow in a real Home Assistant. Vklass is never called. Invented data only."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vklass.api import (
    VklassAuthError,
    VklassConnectionError,
    VklassNoChildrenError,
)
from custom_components.vklass.const import (
    AUTH_COOKIE,
    AUTH_PASSWORD,
    CONF_AUTH_METHOD,
    DATA_COOKIE,
    DATA_PASSWORD,
    DATA_USERNAME,
    DOMAIN,
    OPTION_HIDE_MULTIDAY_ALLDAY,
)

from .conftest import SCHOOL, STUDENT_A

CHILDREN: dict[str, dict[str, Any]] = {
    str(STUDENT_A): {
        "name": "Test Child A",
        "id": STUDENT_A,
        "school_id": SCHOOL,
        "school_candidates": [SCHOOL],
        "caretime": None,
        "check": None,
        "food": {},
    }
}
CHILDREN_FOR_PASSWORD = "custom_components.vklass.config_flow._children_for_password"


async def _start_password_flow(hass: HomeAssistant) -> dict[str, Any]:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_AUTH_METHOD: AUTH_PASSWORD}
    )
    assert result["step_id"] == "password"
    return result


async def test_password_flow_creates_an_entry(
    hass: HomeAssistant, fake_client: Any
) -> None:
    result = await _start_password_flow(hass)
    with patch(CHILDREN_FOR_PASSWORD, return_value=CHILDREN):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {DATA_USERNAME: " Test-User ", DATA_PASSWORD: "test-pass"},
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "settings"

    defaults = result["data_schema"]({})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], defaults)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][DATA_USERNAME] == "Test-User"
    entry = result["result"]
    assert entry.unique_id == "test-user"
    # The new entry is set up with the fake client. Unload it so no timers are left running.
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_wrong_password_shows_an_error(hass: HomeAssistant) -> None:
    result = await _start_password_flow(hass)
    with patch(CHILDREN_FOR_PASSWORD, side_effect=VklassAuthError("no")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {DATA_USERNAME: "test-user", DATA_PASSWORD: "wrong"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_connection_error_shows_an_error(hass: HomeAssistant) -> None:
    result = await _start_password_flow(hass)
    with patch(CHILDREN_FOR_PASSWORD, side_effect=VklassConnectionError("down")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {DATA_USERNAME: "test-user", DATA_PASSWORD: "x"}
        )
    assert result["errors"] == {"base": "cannot_connect"}


CHILDREN_FOR_COOKIE = "custom_components.vklass.config_flow._children_for_cookie"
VALIDATE_PASSWORD = "custom_components.vklass.config_flow._validate_password"


async def _start_cookie_flow(hass: HomeAssistant) -> dict[str, Any]:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_AUTH_METHOD: AUTH_COOKIE}
    )
    assert result["step_id"] == "cookie"
    return result


async def _unload_all(hass: HomeAssistant) -> None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_cookie_flow_creates_an_entry(
    hass: HomeAssistant, fake_client: Any
) -> None:
    result = await _start_cookie_flow(hass)
    with patch(CHILDREN_FOR_COOKIE, return_value=CHILDREN):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {DATA_COOKIE: "  TEST-COOKIE  "}
        )
    assert result["step_id"] == "settings"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], result["data_schema"]({})
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_AUTH_METHOD: AUTH_COOKIE, DATA_COOKIE: "TEST-COOKIE"}
    assert result["result"].unique_id == f"cookie-{STUDENT_A}"
    await _unload_all(hass)


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (VklassAuthError("no"), "invalid_cookie"),
        (VklassNoChildrenError("none"), "no_children"),
        (VklassConnectionError("down"), "cannot_connect"),
    ],
)
async def test_cookie_errors(hass: HomeAssistant, error: Exception, key: str) -> None:
    result = await _start_cookie_flow(hass)
    with patch(CHILDREN_FOR_COOKIE, side_effect=error):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {DATA_COOKIE: "TEST-COOKIE"}
        )
    assert result["errors"] == {"base": key}


async def test_same_account_cannot_be_added_twice(hass: HomeAssistant) -> None:
    MockConfigEntry(domain=DOMAIN, unique_id="test-user").add_to_hass(hass)
    result = await _start_password_flow(hass)
    with patch(CHILDREN_FOR_PASSWORD, return_value=CHILDREN):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {DATA_USERNAME: "TEST-USER", DATA_PASSWORD: "x"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


def _password_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="test-user",
        data={
            CONF_AUTH_METHOD: AUTH_PASSWORD,
            DATA_USERNAME: "test-user",
            DATA_PASSWORD: "old-pass",
        },
    )


async def test_reauth_updates_the_password(
    hass: HomeAssistant, fake_client: Any
) -> None:
    entry = _password_entry()
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    with patch(VALIDATE_PASSWORD, return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {DATA_PASSWORD: " new-pass "}
        )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[DATA_PASSWORD] == "new-pass"
    await _unload_all(hass)


async def test_reauth_with_a_wrong_password_shows_an_error(hass: HomeAssistant) -> None:
    entry = _password_entry()
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    with patch(VALIDATE_PASSWORD, side_effect=VklassAuthError("no")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {DATA_PASSWORD: "wrong"}
        )
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data[DATA_PASSWORD] == "old-pass"


async def test_reauth_with_an_expired_cookie_shows_an_error(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"cookie-{STUDENT_A}",
        data={CONF_AUTH_METHOD: AUTH_COOKIE, DATA_COOKIE: "OLD-COOKIE"},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    with patch(CHILDREN_FOR_COOKIE, side_effect=VklassAuthError("expired")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {DATA_COOKIE: "STILL-OLD"}
        )
    assert result["errors"] == {"base": "invalid_cookie"}


async def test_options_flow_saves_settings(
    hass: HomeAssistant, fake_client: Any
) -> None:
    entry = _password_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    user_input = result["data_schema"]({})
    user_input[OPTION_HIDE_MULTIDAY_ALLDAY] = True
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[OPTION_HIDE_MULTIDAY_ALLDAY] is True
    await _unload_all(hass)
