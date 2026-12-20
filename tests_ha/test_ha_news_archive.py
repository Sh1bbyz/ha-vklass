"""The news archive and resend_news_article in a real Home Assistant. Invented data only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vklass.const import (
    AUTH_PASSWORD,
    CONF_AUTH_METHOD,
    DATA_PASSWORD,
    DATA_USERNAME,
    DOMAIN,
)

from .conftest import FakeVklassClient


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
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_first_refresh_records_and_later_articles_are_announced(
    hass: HomeAssistant, fake_client: FakeVklassClient, tmp_path: Path
) -> None:
    news = [_article(1)]
    events: list[Event] = []
    hass.bus.async_listen("vklass_new_article", events.append)
    entry = await _setup(hass, fake_client, tmp_path, news)
    assert events == []  # the first run only records what is already there

    files = [{"name": "Veckobrev v3.pdf", "url": "https://files.vklass.se/x.pdf"}]
    news.append(_article(2, files))
    await entry.runtime_data.news_archive.async_process(news)
    await hass.async_block_till_done()

    [event] = events
    assert event.data["id"] == 2
    assert event.data["text"] == "Utflykt på torsdag, ta med matsäck."
    [file] = event.data["files"]
    assert file["media_content_id"] == (
        "media-source://media_source/local/vklass/2/Veckobrev_v3.pdf"
    )
    assert (tmp_path / "vklass" / "2" / "Veckobrev_v3.pdf").exists()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_resend_service_fires_the_newest_article(
    hass: HomeAssistant, fake_client: FakeVklassClient, tmp_path: Path
) -> None:
    events: list[Event] = []
    hass.bus.async_listen("vklass_new_article", events.append)
    entry = await _setup(hass, fake_client, tmp_path, [_article(10), _article(11)])

    await hass.services.async_call(DOMAIN, "resend_news_article", {}, blocking=True)
    await hass.async_block_till_done()
    assert [e.data["id"] for e in events] == [11]

    await hass.services.async_call(
        DOMAIN, "resend_news_article", {"article_id": 10}, blocking=True
    )
    await hass.async_block_till_done()
    assert [e.data["id"] for e in events] == [11, 10]

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, "resend_news_article", {"article_id": 999}, blocking=True
        )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_resend_finds_an_older_article(
    hass: HomeAssistant, fake_client: FakeVklassClient, tmp_path: Path
) -> None:
    events: list[Event] = []
    hass.bus.async_listen("vklass_new_article", events.append)
    old = _article(
        5, [{"name": "Veckobrev v50.pdf", "url": "https://files.vklass.se/v50.pdf"}]
    )
    old["publish_date"] = "2026-12-11"
    entry = await _setup(hass, fake_client, tmp_path, [_article(10)], older=[old])

    await hass.services.async_call(
        DOMAIN, "resend_news_article", {"article_id": 5}, blocking=True
    )
    await hass.async_block_till_done()
    assert [e.data["id"] for e in events] == [5]
    assert events[0].data["files"][0]["name"] == "Veckobrev v50.pdf"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_list_news_returns_older_articles_newest_first(
    hass: HomeAssistant, fake_client: FakeVklassClient, tmp_path: Path
) -> None:
    events: list[Event] = []
    hass.bus.async_listen("vklass_new_article", events.append)
    old = _article(
        5, [{"name": "Veckobrev v50.pdf", "url": "https://files.vklass.se/v50.pdf"}]
    )
    old["publish_date"] = "2026-12-11"
    entry = await _setup(hass, fake_client, tmp_path, [_article(10)], older=[old])

    response = await hass.services.async_call(
        DOMAIN, "list_news", {"days": 30}, blocking=True, return_response=True
    )
    assert [a["id"] for a in response["articles"]] == [10, 5]
    assert response["articles"][1]["files"] == ["Veckobrev v50.pdf"]
    assert events == []  # listing announces nothing

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
