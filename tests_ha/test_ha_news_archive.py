"""The news archive and resend_news_article in a real Home Assistant. Invented data only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from homeassistant.auth.models import User
from homeassistant.core import Context, Event, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vklass.const import (
    AUTH_PASSWORD,
    CONF_AUTH_METHOD,
    DATA_PASSWORD,
    DATA_USERNAME,
    DOMAIN,
    OPTION_ATTACHMENT_RETENTION_DAYS,
    OPTION_DOWNLOAD_ATTACHMENTS,
    OPTION_NEWS_EVENT_TEXT_LENGTH,
    OPTION_NEWS_LOOKBACK_DAYS,
)

from .conftest import FakeVklassClient


def _listen(hass: HomeAssistant, events: list[Event]) -> None:
    """Collect vklass_new_article events in order (a plain function would run in a thread)."""

    @callback
    def _append(event: Event) -> None:
        events.append(event)

    hass.bus.async_listen("vklass_new_article", _append)


def _article(
    article_id: int, files: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    return {
        "id": article_id,
        "url": f"https://custodian.vklass.se/Home/News/{article_id}",
        "title": f"Veckobrev {article_id}",
        "publish_date": "2027-01-15",
        "author": "Lärare Testsson",
        "intro": "Intro",
        "text": "Utflykt på torsdag, ta med matsäck.",
        "tags": ["6A26"],
        "files": files or [],
        "children": ["Barn A"],
    }


async def _setup(
    hass: HomeAssistant,
    client: FakeVklassClient,
    tmp_path: Path,
    news: list[dict[str, Any]],
    older: list[dict[str, Any]] | None = None,
    options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    hass.config.media_dirs = {"local": str(tmp_path)}
    downloads: list[str] = []

    async def get_news(days: int = 3) -> list[dict[str, Any]]:
        return list(news) + (list(older or []) if days > 3 else [])

    async def download_file(url: str) -> tuple[bytes, str]:
        downloads.append(url)
        return b"%PDF-1.4\n%%EOF\n", "application/pdf"

    client.get_news = get_news  # type: ignore[method-assign]
    client.download_file = download_file  # type: ignore[attr-defined]
    client.downloads = downloads  # type: ignore[attr-defined]
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="test-user",
        data={
            CONF_AUTH_METHOD: AUTH_PASSWORD,
            DATA_USERNAME: "test-user",
            DATA_PASSWORD: "test-pass",
        },
        options=options or {},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    # The news archive runs as a background task: wait for its first-run events too
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def test_first_refresh_announces_backfill_and_downloads_nothing_by_default(
    hass: HomeAssistant, fake_client: FakeVklassClient, tmp_path: Path
) -> None:
    events: list[Event] = []
    _listen(hass, events)
    files = [{"name": "Veckobrev v3.pdf", "url": "https://files.vklass.se/x.pdf"}]
    entry = await _setup(hass, fake_client, tmp_path, [_article(1, files)])

    [event] = events
    assert event.data["id"] == 1 and event.data["backfill"] is True
    assert event.data["files"][0]["path"] is None
    assert event.data["attachments"] == []
    assert fake_client.downloads == []  # type: ignore[attr-defined]
    assert not (tmp_path / "vklass").exists()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_later_article_with_downloads_on_is_saved_and_not_backfill(
    hass: HomeAssistant, fake_client: FakeVklassClient, tmp_path: Path
) -> None:
    news = [_article(1)]
    events: list[Event] = []
    _listen(hass, events)
    entry = await _setup(
        hass, fake_client, tmp_path, news, options={OPTION_DOWNLOAD_ATTACHMENTS: True}
    )
    events.clear()

    files = [{"name": "Veckobrev v3.pdf", "url": "https://files.vklass.se/x.pdf"}]
    news.append(_article(2, files))
    await entry.runtime_data.news_archive.async_process(news)
    await hass.async_block_till_done()

    [event] = events
    assert event.data["id"] == 2 and event.data["backfill"] is False
    assert event.data["text"] == "Intro\n\nUtflykt på torsdag, ta med matsäck."
    [file] = event.data["files"]
    assert file["media_content_id"] == (
        "media-source://media_source/local/vklass/2027-01-15_2/Veckobrev_v3.pdf"
    )
    assert (tmp_path / "vklass" / "2027-01-15_2" / "Veckobrev_v3.pdf").exists()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_resend_service_fires_newest_older_or_refuses(
    hass: HomeAssistant, fake_client: FakeVklassClient, tmp_path: Path
) -> None:
    old = _article(
        5, [{"name": "Veckobrev v50.pdf", "url": "https://files.vklass.se/v50.pdf"}]
    )
    old["publish_date"] = "2026-12-11"
    entry = await _setup(
        hass, fake_client, tmp_path, [_article(10), _article(11)], older=[old]
    )
    events: list[Event] = []
    _listen(hass, events)

    await hass.services.async_call(DOMAIN, "resend_news_article", {}, blocking=True)
    await hass.services.async_call(
        DOMAIN, "resend_news_article", {"article_id": 5}, blocking=True
    )
    await hass.async_block_till_done()
    assert [e.data["id"] for e in events] == [11, 5]
    assert events[1].data["files"][0]["name"] == "Veckobrev v50.pdf"

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, "resend_news_article", {"article_id": 999}, blocking=True
        )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_resend_is_refused_for_non_admins(
    hass: HomeAssistant,
    fake_client: FakeVklassClient,
    tmp_path: Path,
    hass_read_only_user: User,
    hass_admin_user: User,
) -> None:
    entry = await _setup(hass, fake_client, tmp_path, [_article(10)])
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "resend_news_article",
            {},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    await hass.services.async_call(
        DOMAIN,
        "resend_news_article",
        {},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_list_news_returns_older_articles_newest_first(
    hass: HomeAssistant, fake_client: FakeVklassClient, tmp_path: Path
) -> None:
    old = _article(
        5, [{"name": "Veckobrev v50.pdf", "url": "https://files.vklass.se/v50.pdf"}]
    )
    old["publish_date"] = "2026-12-11"
    entry = await _setup(hass, fake_client, tmp_path, [_article(10)], older=[old])
    events: list[Event] = []
    _listen(hass, events)

    response = await hass.services.async_call(
        DOMAIN, "list_news", {"days": 30}, blocking=True, return_response=True
    )
    assert response is not None
    articles = response["articles"]
    assert isinstance(articles, list)
    assert [a["id"] for a in articles] == [10, 5]
    assert articles[1]["files"] == ["Veckobrev v50.pdf"]
    assert events == []  # listing announces nothing

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_options_flow_has_news_settings_with_defaults(
    hass: HomeAssistant, fake_client: FakeVklassClient, tmp_path: Path
) -> None:
    entry = await _setup(hass, fake_client, tmp_path, [])
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    defaults = result["data_schema"]({})
    assert defaults[OPTION_DOWNLOAD_ATTACHMENTS] is False
    assert defaults[OPTION_ATTACHMENT_RETENTION_DAYS] == 30
    assert defaults[OPTION_NEWS_EVENT_TEXT_LENGTH] == 2000
    assert defaults[OPTION_NEWS_LOOKBACK_DAYS] == 3

    user_input = dict(defaults)
    user_input[OPTION_DOWNLOAD_ATTACHMENTS] = True
    user_input[OPTION_ATTACHMENT_RETENTION_DAYS] = 0
    user_input[OPTION_NEWS_LOOKBACK_DAYS] = 14
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[OPTION_DOWNLOAD_ATTACHMENTS] is True
    assert entry.options[OPTION_ATTACHMENT_RETENTION_DAYS] == 0
    # The reload after the change builds the archive with the new settings
    settings = hass.config_entries.async_get_entry(
        entry.entry_id
    ).runtime_data.news_archive.settings
    assert (settings.download, settings.retention_days, settings.lookback_days) == (
        True,
        0,
        14,
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
