"""Config flow and options flow for Vklass.

Two ways to log in: username and password, or the Vklass session cookie. The cookie
works with BankID and other login methods, because the user logs in in a browser.

The same settings form is shown during setup and under Configure: school ids (found
automatically, choose when several are found), calendar categories and hiding
multi-day all-day events.
"""

from __future__ import annotations

from typing import Any

import aiohttp
import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    VklassAuthError,
    VklassClient,
    VklassConnectionError,
    VklassNoChildrenError,
)
from .const import (
    AUTH_COOKIE,
    AUTH_PASSWORD,
    CALENDAR_CATEGORIES,
    CONF_AUTH_METHOD,
    DATA_COOKIE,
    DATA_PASSWORD,
    DATA_USERNAME,
    DEFAULT_ATTACHMENT_RETENTION_DAYS,
    DEFAULT_NEWS_EVENT_TEXT_LENGTH,
    DEFAULT_NEWS_LOOKBACK_DAYS,
    DOMAIN,
    MAX_ATTACHMENT_RETENTION_DAYS,
    MAX_NEWS_EVENT_TEXT_LENGTH,
    NEWS_DAYS,
    NEWS_LOOKBACK_DAYS,
    OPTION_ATTACHMENT_RETENTION_DAYS,
    OPTION_CALENDAR_CATEGORIES,
    OPTION_DOWNLOAD_ATTACHMENTS,
    OPTION_HIDE_MULTIDAY_ALLDAY,
    OPTION_NEWS_EVENT_TEXT_LENGTH,
    OPTION_NEWS_LOOKBACK_DAYS,
    OPTION_SCHOOL_IDS,
)
from .models import RawChild

PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

METHOD_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_AUTH_METHOD, default=AUTH_PASSWORD): SelectSelector(
            SelectSelectorConfig(
                options=[AUTH_PASSWORD, AUTH_COOKIE],
                mode=SelectSelectorMode.LIST,
                translation_key="auth_method",
            )
        ),
    }
)
PASSWORD_SCHEMA = vol.Schema(
    {
        vol.Required(DATA_USERNAME): str,
        vol.Required(DATA_PASSWORD): PASSWORD_SELECTOR,
    }
)
COOKIE_SCHEMA = vol.Schema(
    {
        vol.Required(DATA_COOKIE): PASSWORD_SELECTOR,
    }
)
REAUTH_PASSWORD_SCHEMA = vol.Schema(
    {
        vol.Required(DATA_PASSWORD): PASSWORD_SELECTOR,
    }
)


async def _prepare_children(client: VklassClient) -> dict[str, RawChild]:
    """Children on the account, with school ids found, as the settings form needs them."""
    children = await client.get_children()
    for child in children.values():
        if child["id"] is None:
            child["school_candidates"] = []
            continue
        found = set(await client.discover_school_ids(child["id"]))
        if child["school_id"] is not None:
            found.add(child["school_id"])
        child["school_candidates"] = sorted(found)
        if child["school_id"] is None and found:
            child["school_id"] = min(found)
    return children


async def _children_for_password(username: str, password: str) -> dict[str, RawChild]:
    # A short-lived session, just for this one validation call.
    async with aiohttp.ClientSession() as session:
        client = VklassClient(session, username, password, paced=False)
        await client.login()
        return await _prepare_children(client)


async def _children_for_cookie(cookie: str) -> dict[str, RawChild]:
    """Raises if the cookie is not valid."""
    async with aiohttp.ClientSession() as session:
        return await _prepare_children(VklassClient(session, cookie=cookie))


async def _validate_password(username: str, password: str) -> None:
    async with aiohttp.ClientSession() as session:
        await VklassClient(session, username, password, paced=False).login()


def child_fields(
    children: dict[str, RawChild],
) -> list[tuple[str, RawChild]]:
    """One form field per child, labelled with the child's name. Duplicate names get a number."""
    counts: dict[str, int] = {}
    fields: list[tuple[str, RawChild]] = []
    for child in children.values():
        if child["id"] is None:
            continue
        name = child["name"]
        counts[name] = counts.get(name, 0) + 1
        field = name if counts[name] == 1 else f"{name} ({counts[name]})"
        fields.append((field, child))
    return fields


def _entry_title(data: dict[str, Any]) -> str:
    """Config entry title: "Vklass <username>". A cookie login has no username, so it is just "Vklass"."""
    username = data.get(DATA_USERNAME)
    return f"Vklass {username}" if username else "Vklass"


def settings_schema(
    children: dict[str, RawChild], current: dict[str, Any]
) -> vol.Schema:
    """The settings form, used during setup and under Configure."""
    current_ids: dict[str, int] = current.get(OPTION_SCHOOL_IDS, {})
    current_categories = current.get(
        OPTION_CALENDAR_CATEGORIES, list(CALENDAR_CATEGORIES)
    )
    current_hide = current.get(OPTION_HIDE_MULTIDAY_ALLDAY, False)

    schema: dict[vol.Marker, object] = {}
    for field, child in child_fields(children):
        candidates = [str(c) for c in child.get("school_candidates") or []]
        chosen = current_ids.get(str(child["id"])) or child.get("school_id")
        suggested = str(chosen) if len(candidates) > 1 and chosen else chosen
        if len(candidates) > 1:
            selector: object = SelectSelector(
                SelectSelectorConfig(
                    options=candidates, mode=SelectSelectorMode.DROPDOWN
                )
            )
        else:
            selector = cv.positive_int
        schema[vol.Optional(field, description={"suggested_value": suggested})] = (
            selector
        )

    schema[vol.Optional(OPTION_CALENDAR_CATEGORIES, default=current_categories)] = (
        SelectSelector(
            SelectSelectorConfig(
                options=list(CALENDAR_CATEGORIES),
                multiple=True,
                mode=SelectSelectorMode.DROPDOWN,
                translation_key=OPTION_CALENDAR_CATEGORIES,
            )
        )
    )
    schema[vol.Optional(OPTION_HIDE_MULTIDAY_ALLDAY, default=current_hide)] = (
        BooleanSelector()
    )
    # News articles: event vklass_new_article and attachment downloads
    schema[
        vol.Optional(
            OPTION_NEWS_LOOKBACK_DAYS,
            default=current.get(OPTION_NEWS_LOOKBACK_DAYS, DEFAULT_NEWS_LOOKBACK_DAYS),
        )
    ] = _number(NEWS_DAYS, NEWS_LOOKBACK_DAYS, "d")
    schema[
        vol.Optional(
            OPTION_NEWS_EVENT_TEXT_LENGTH,
            default=current.get(
                OPTION_NEWS_EVENT_TEXT_LENGTH, DEFAULT_NEWS_EVENT_TEXT_LENGTH
            ),
        )
    ] = _number(0, MAX_NEWS_EVENT_TEXT_LENGTH, None, step=100)
    schema[
        vol.Optional(
            OPTION_DOWNLOAD_ATTACHMENTS,
            default=current.get(OPTION_DOWNLOAD_ATTACHMENTS, False),
        )
    ] = BooleanSelector()
    schema[
        vol.Optional(
            OPTION_ATTACHMENT_RETENTION_DAYS,
            default=current.get(
                OPTION_ATTACHMENT_RETENTION_DAYS, DEFAULT_ATTACHMENT_RETENTION_DAYS
            ),
        )
    ] = _number(0, MAX_ATTACHMENT_RETENTION_DAYS, "d")
    return vol.Schema(schema)


def _number(
    minimum: int, maximum: int, unit: str | None, step: int = 1
) -> NumberSelector:
    config = NumberSelectorConfig(
        min=minimum, max=maximum, step=step, mode=NumberSelectorMode.BOX
    )
    if unit is not None:
        config["unit_of_measurement"] = unit
    return NumberSelector(config)


def settings_from_input(
    children: dict[str, RawChild], user_input: dict[str, Any]
) -> dict[str, Any]:
    """Turn submitted settings into config entry options."""
    school_ids: dict[str, int] = {}
    for field, child in child_fields(children):
        value = user_input.get(field)
        if value not in (None, "", 0):
            school_ids[str(child["id"])] = int(value)
    return {
        OPTION_SCHOOL_IDS: school_ids,
        OPTION_CALENDAR_CATEGORIES: user_input.get(
            OPTION_CALENDAR_CATEGORIES, list(CALENDAR_CATEGORIES)
        ),
        OPTION_HIDE_MULTIDAY_ALLDAY: bool(
            user_input.get(OPTION_HIDE_MULTIDAY_ALLDAY, False)
        ),
        OPTION_NEWS_LOOKBACK_DAYS: int(
            user_input.get(OPTION_NEWS_LOOKBACK_DAYS, DEFAULT_NEWS_LOOKBACK_DAYS)
        ),
        OPTION_NEWS_EVENT_TEXT_LENGTH: int(
            user_input.get(
                OPTION_NEWS_EVENT_TEXT_LENGTH, DEFAULT_NEWS_EVENT_TEXT_LENGTH
            )
        ),
        OPTION_DOWNLOAD_ATTACHMENTS: bool(
            user_input.get(OPTION_DOWNLOAD_ATTACHMENTS, False)
        ),
        OPTION_ATTACHMENT_RETENTION_DAYS: int(
            user_input.get(
                OPTION_ATTACHMENT_RETENTION_DAYS, DEFAULT_ATTACHMENT_RETENTION_DAYS
            )
        ),
    }


class VklassConfigFlow(ConfigFlow, domain=DOMAIN):  # type: ignore[call-arg, unused-ignore]
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._children: dict[str, RawChild] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            if user_input[CONF_AUTH_METHOD] == AUTH_COOKIE:
                return await self.async_step_cookie()
            return await self.async_step_password()
        return self.async_show_form(step_id="user", data_schema=METHOD_SCHEMA)

    async def async_step_password(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            username = user_input[DATA_USERNAME].strip()
            password = user_input[DATA_PASSWORD].strip()

            await self.async_set_unique_id(username.lower())
            self._abort_if_unique_id_configured()

            try:
                children = await _children_for_password(username, password)
            except VklassAuthError:
                errors["base"] = "invalid_auth"
            except VklassNoChildrenError:
                errors["base"] = "no_children"
            except VklassConnectionError:
                errors["base"] = "cannot_connect"
            else:
                self._data = {
                    CONF_AUTH_METHOD: AUTH_PASSWORD,
                    DATA_USERNAME: username,
                    DATA_PASSWORD: password,
                }
                self._children = children
                return await self.async_step_settings()

        return self.async_show_form(
            step_id="password", data_schema=PASSWORD_SCHEMA, errors=errors
        )

    async def async_step_cookie(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            cookie = user_input[DATA_COOKIE].strip()
            try:
                children = await _children_for_cookie(cookie)
            except VklassAuthError:
                errors["base"] = "invalid_cookie"
            except VklassNoChildrenError:
                errors["base"] = "no_children"
            except VklassConnectionError:
                errors["base"] = "cannot_connect"
            else:
                # The student ids identify the account, so the same account cannot be added twice.
                ids = sorted(
                    str(c["id"]) for c in children.values() if c["id"] is not None
                )
                if not ids:
                    errors["base"] = "no_children"
                else:
                    await self.async_set_unique_id("cookie-" + "-".join(ids))
                    self._abort_if_unique_id_configured()
                    self._data = {CONF_AUTH_METHOD: AUTH_COOKIE, DATA_COOKIE: cookie}
                    self._children = children
                    return await self.async_step_settings()

        return self.async_show_form(
            step_id="cookie", data_schema=COOKIE_SCHEMA, errors=errors
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                title=_entry_title(self._data),
                data=self._data,
                options=settings_from_input(self._children, user_input),
            )
        return self.async_show_form(
            step_id="settings",
            data_schema=settings_schema(self._children, {}),
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        is_cookie = entry.data.get(CONF_AUTH_METHOD) == AUTH_COOKIE

        if user_input is not None:
            try:
                if is_cookie:
                    cookie = user_input[DATA_COOKIE].strip()
                    await _children_for_cookie(cookie)
                    updates: dict[str, Any] = {DATA_COOKIE: cookie}
                else:
                    password = user_input[DATA_PASSWORD].strip()
                    await _validate_password(entry.data[DATA_USERNAME], password)
                    updates = {DATA_PASSWORD: password}
            except VklassAuthError:
                errors["base"] = "invalid_cookie" if is_cookie else "invalid_auth"
            except VklassConnectionError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(entry, data_updates=updates)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=COOKIE_SCHEMA if is_cookie else REAUTH_PASSWORD_SCHEMA,
            errors=errors,
            description_placeholders={"username": entry.data.get(DATA_USERNAME, "")},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return VklassOptionsFlow()


class VklassOptionsFlow(OptionsFlow):
    """The same settings as during setup, changed later under Configure."""

    def _children(self) -> dict[str, RawChild]:
        """Children of the loaded integration. Empty if setup failed, so the flow still opens."""
        runtime = getattr(self.config_entry, "runtime_data", None)
        if runtime is None or not runtime.data:
            return {}
        # The flow works on the same plain dicts as during setup
        return {
            key: {
                "id": child.id,
                "name": child.name,
                "school_id": child.school_id,
                "caretime": child.caretime,
                "check": child.check,
                "food": child.food,
                "school_candidates": list(child.school_candidates),
            }
            for key, child in runtime.data.children.items()
            # Children always have an id here. The check keeps the type exact.
            if child.id is not None
        }

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        children = self._children()
        if user_input is not None:
            options = settings_from_input(children, user_input)
            if not children:
                # No school fields were shown, so keep the school ids that are already stored.
                options[OPTION_SCHOOL_IDS] = dict(
                    self.config_entry.options.get(OPTION_SCHOOL_IDS, {})
                )
            return self.async_create_entry(title="", data=options)
        return self.async_show_form(
            step_id="init",
            data_schema=settings_schema(children, dict(self.config_entry.options)),
        )
