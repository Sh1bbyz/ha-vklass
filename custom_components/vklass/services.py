"""Service registration for the Vklass integration.

Kept out of __init__.py so async_setup_entry stays thin.
"""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

SERVICE_SET_CARE_DAY = "set_care_day"
SET_CARE_DAY_SCHEMA = vol.Schema(
    {
        vol.Required("student_id"): cv.positive_int,
        vol.Required("school_id"): cv.positive_int,
        vol.Required("date"): cv.date,
        vol.Required("start"): cv.string,
        vol.Required("end"): cv.string,
        vol.Optional("on_leave", default=False): cv.boolean,
        vol.Optional("message", default=""): cv.string,
    }
)


SERVICE_RESEND_NEWS_ARTICLE = "resend_news_article"
RESEND_NEWS_ARTICLE_SCHEMA = vol.Schema({vol.Optional("article_id"): cv.positive_int})


async def _handle_resend_news_article(hass: HomeAssistant, call: ServiceCall) -> None:
    """Fire vklass_new_article again for one current article (the newest if no id is given).

    For testing an automation without waiting for the school to publish something.
    """
    article_id = call.data.get("article_id")
    for loaded in hass.config_entries.async_entries(DOMAIN):
        if loaded.state is not ConfigEntryState.LOADED:
            continue
        coordinator = loaded.runtime_data
        news = list(coordinator.data.news or [])
        if article_id is None:
            news.sort(key=lambda a: (a.get("publish_date") or "", a.get("id") or 0))
            match = news[-1] if news else None
        else:
            match = next((a for a in news if a.get("id") == article_id), None)
        if match is not None:
            await coordinator.news_archive.async_publish(match)
            return
    raise HomeAssistantError(
        translation_domain=DOMAIN, translation_key="news_article_not_found"
    )


async def _handle_set_care_day(hass: HomeAssistant, call: ServiceCall) -> None:
    # Only administrators may change school data. Calls without a user (automations, scripts)
    # are system calls and are allowed.
    if call.context.user_id is not None:
        user = await hass.auth.async_get_user(call.context.user_id)
        if user is None or not user.is_admin:
            raise Unauthorized(context=call.context)

    student_id = call.data["student_id"]
    for loaded in hass.config_entries.async_entries(DOMAIN):
        if loaded.state is not ConfigEntryState.LOADED:
            continue
        coordinator = loaded.runtime_data
        children = coordinator.data.children
        if any(child.id == student_id for child in children.values()):
            break
    else:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="student_not_found"
        )

    await coordinator.async_set_care_day(
        student_id,
        call.data["school_id"],
        call.data["date"],
        call.data["start"],
        call.data["end"],
        call.data["on_leave"],
        call.data["message"],
    )


def async_register_services(hass: HomeAssistant) -> None:
    """Register the integration's services, once per Home Assistant instance."""
    if hass.services.has_service(DOMAIN, SERVICE_SET_CARE_DAY):
        return

    async def _service_handler(call: ServiceCall) -> None:
        await _handle_set_care_day(hass, call)

    hass.services.async_register(
        DOMAIN, SERVICE_SET_CARE_DAY, _service_handler, schema=SET_CARE_DAY_SCHEMA
    )

    async def _resend_handler(call: ServiceCall) -> None:
        await _handle_resend_news_article(hass, call)

    hass.services.async_register(
        DOMAIN,
        SERVICE_RESEND_NEWS_ARTICLE,
        _resend_handler,
        schema=RESEND_NEWS_ARTICLE_SCHEMA,
    )
