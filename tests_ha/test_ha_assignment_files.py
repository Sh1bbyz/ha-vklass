"""Assignment attachments saved in the media folder, with signed links. Invented data only."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.vklass.const import (
    AUTH_PASSWORD,
    CONF_AUTH_METHOD,
    DATA_PASSWORD,
    DATA_USERNAME,
    DOMAIN,
    OPTION_DOWNLOAD_ATTACHMENTS,
)

from .conftest import STUDENT_A, FakeVklassClient

PDF = b"%PDF-1.4\n%%EOF\n"


def _assignment(assignment_id: int) -> dict[str, Any]:
    day = (date.today() + timedelta(days=1)).isoformat()
    return {
        "title": "Prov i Testämne",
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
        "description": "Plugga",
    }


async def _setup(
    hass: HomeAssistant,
    client: FakeVklassClient,
    tmp_path: Path,
    options: dict[str, Any],
) -> MockConfigEntry:
    hass.config.media_dirs = {"local": str(tmp_path)}
    assert await async_setup_component(hass, "media_source", {})
    client.downloads = []  # type: ignore[attr-defined]

    async def download_file(url: str) -> tuple[bytes, str]:
        client.downloads.append(url)  # type: ignore[attr-defined]
        return PDF, "application/pdf"

    client.download_file = download_file  # type: ignore[attr-defined]
    client.events[STUDENT_A] = [_assignment(7)]
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="test-user",
        data={
            CONF_AUTH_METHOD: AUTH_PASSWORD,
            DATA_USERNAME: "test-user",
            DATA_PASSWORD: "test-pass",
        },
        options=options,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


def _item(entry: MockConfigEntry) -> dict[str, Any]:
    child = entry.runtime_data.data.children[str(STUDENT_A)]
    (item,) = child.assignment_items
    return dict(item)


async def test_files_are_saved_and_open_with_the_signed_link(
    hass: HomeAssistant,
    fake_client: FakeVklassClient,
    tmp_path: Path,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    entry = await _setup(
        hass, fake_client, tmp_path, {OPTION_DOWNLOAD_ATTACHMENTS: True}
    )
    item = _item(entry)
    (file,) = item["files"]
    folder = f"{item['start'][:10]}_7"
    saved = tmp_path / "vklass" / "uppgifter" / folder / "Test.pdf"
    assert saved.read_bytes() == PDF
    assert file["media_content_id"] == (
        f"media-source://media_source/local/vklass/uppgifter/{folder}/Test.pdf"
    )
    assert item["attachments"] == [
        {
            "media_content_id": file["media_content_id"],
            "media_content_type": "application/pdf",
        }
    ]
    assert file["local_url"].startswith(f"/api/vklass/uppgifter/{folder}/Test.pdf?")
    assert "authSig=" in file["local_url"]

    client = await hass_client_no_auth()
    signed = await client.get(file["local_url"])
    assert signed.status == 200
    assert await signed.read() == PDF
    assert signed.headers["Content-Type"] == "application/pdf"
    unsigned = await client.get(file["local_url"].split("?")[0])
    assert unsigned.status == 401
    # Only saved assignment files are served, never other paths
    bad = await client.get(file["local_url"].replace("Test.pdf", "..%2Fx.pdf"))
    assert bad.status in (400, 401, 404)

    info = tmp_path / "vklass" / "uppgifter" / folder / "_uppgift.txt"
    text = info.read_text(encoding="utf-8")
    assert (
        "Prov i Testämne" in text
        and "Barn: Test Child A" in text
        and "- Test.pdf" in text
    )
    assert item["info_url"].startswith(f"/api/vklass/uppgifter/{folder}/_uppgift.txt?")
    page = await client.get(item["info_url"])
    assert page.status == 200
    assert page.headers["Content-Type"] == "text/plain; charset=utf-8"
    assert "Prov i Testämne" in await page.text()

    # A later refresh signs again but does not download a file that is already saved
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(fake_client.downloads) == 1  # type: ignore[attr-defined]


async def test_nothing_is_saved_when_downloads_are_off(
    hass: HomeAssistant, fake_client: FakeVklassClient, tmp_path: Path
) -> None:
    entry = await _setup(hass, fake_client, tmp_path, {})
    item = _item(entry)
    assert "attachments" not in item
    assert "info_url" not in item
    assert "local_url" not in item["files"][0]
    assert fake_client.downloads == []  # type: ignore[attr-defined]
    assert not (tmp_path / "vklass" / "uppgifter").exists()
