"""New news articles: download their attachments to the media folder and announce them as an event.

Each new article fires the event `vklass_new_article` once, with the full text and the attachments
as files in the local media folder, so an automation can, for example, have an AI Task summarise a
weekly letter. The attachments are downloaded with the integration's own session: nothing else has
to sign in to Vklass.

The ids of articles already announced are stored, so a restart does not announce them again. The
first time (nothing stored yet) the current articles are only recorded, not announced.
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import pathlib
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .api import VklassClient, VklassConnectionError, is_complete_pdf
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

EVENT_NEW_ARTICLE: Final = "vklass_new_article"
STORE_VERSION: Final = 1
# Announced article ids kept in storage. Far more than NEWS_DAYS of articles.
MAX_SEEN: Final = 500
# Text in the event. Longer bodies are cut; the full text is in article.txt next to the attachments.
MAX_EVENT_TEXT: Final = 8000
MEDIA_SUBDIR: Final = "vklass"

_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_filename(name: str, fallback: str = "bilaga") -> str:
    """A file name that is safe on disk and in a media-source id: ASCII letters, digits, . _ -"""
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    cleaned = _UNSAFE_RE.sub("_", folded).strip("._")
    return cleaned[:120] or fallback


def new_articles(
    news: Iterable[Mapping[str, Any]], seen: set[int]
) -> list[Mapping[str, Any]]:
    """Articles not announced yet, oldest first, so notifications arrive in publishing order."""
    fresh = [a for a in news if isinstance(a.get("id"), int) and a["id"] not in seen]
    return sorted(fresh, key=lambda a: (a.get("publish_date") or "", a["id"]))


class NewsArchive:
    """Announces new articles for one config entry."""

    def __init__(
        self, hass: HomeAssistant, entry_id: str, client: VklassClient
    ) -> None:
        self._hass = hass
        self._entry_id = entry_id
        self._client = client
        self._store: Store[dict[str, Any]] = Store(
            hass, STORE_VERSION, f"{DOMAIN}.news_seen.{entry_id}"
        )
        self._seen: list[int] | None = None
        self._lock = asyncio.Lock()

    def _media_root(self) -> tuple[pathlib.Path, str | None]:
        """The folder to save in, and the media-source key that serves it (None if none does)."""
        dirs = self._hass.config.media_dirs
        key = "local" if "local" in dirs else next(iter(dirs), None)
        root = (
            pathlib.Path(dirs[key])
            if key
            else pathlib.Path(self._hass.config.path("media"))
        )
        return root / MEDIA_SUBDIR, key

    async def async_process(self, news: Sequence[Mapping[str, Any]]) -> None:
        """Announce the articles in `news` that have not been announced before."""
        try:
            async with self._lock:
                if self._seen is None:
                    stored = await self._store.async_load()
                    if stored is None:
                        self._seen = [
                            a["id"] for a in news if isinstance(a.get("id"), int)
                        ]
                        await self._store.async_save({"seen": self._seen})
                        _LOGGER.debug(
                            "News archive: first run, %d current articles recorded, none announced",
                            len(self._seen),
                        )
                        return
                    self._seen = [int(i) for i in stored.get("seen", [])]
                fresh = new_articles(news, set(self._seen))
                if not fresh:
                    return
                for article in fresh:
                    await self.async_publish(article)
                    self._seen.append(article["id"])
                self._seen = self._seen[-MAX_SEEN:]
                await self._store.async_save({"seen": self._seen})
        except Exception:  # A background task: log it instead of failing silently
            _LOGGER.exception("News archive: could not process new articles")

    async def async_publish(self, article: Mapping[str, Any]) -> dict[str, Any]:
        """Download the article's attachments and fire the event. Also used to resend an article."""
        text = article.get("text") or article.get("intro") or ""
        files, failed = await self._async_save_files(article, text)
        data: dict[str, Any] = {
            "entry_id": self._entry_id,
            "id": article.get("id"),
            "title": article.get("title"),
            "url": article.get("url"),
            "publish_date": article.get("publish_date"),
            "author": article.get("author"),
            "children": list(article.get("children") or []),
            "tags": list(article.get("tags") or []),
            "text": text[:MAX_EVENT_TEXT],
            "text_truncated": len(text) > MAX_EVENT_TEXT,
            "files": files,
            "files_failed": failed,
            # Ready for ai_task.generate_data's attachments field
            "attachments": [
                {
                    "media_content_id": f["media_content_id"],
                    "media_content_type": f["content_type"]
                    or "application/octet-stream",
                }
                for f in files
                if f["media_content_id"]
            ],
        }
        self._hass.bus.async_fire(EVENT_NEW_ARTICLE, data)
        _LOGGER.debug(
            "News archive: announced article %s with %d file(s), %d failed",
            data["id"],
            len(files),
            len(failed),
        )
        return data

    async def _async_save_files(
        self, article: Mapping[str, Any], text: str
    ) -> tuple[list[dict[str, Any]], list[str]]:
        root, key = self._media_root()
        folder = root / str(article.get("id"))
        await self._hass.async_add_executor_job(_write_text, folder, text)
        saved: list[dict[str, Any]] = []
        failed: list[str] = []
        used: set[str] = set()
        for index, file in enumerate(article.get("files") or []):
            name = str(file.get("name") or "")
            filename = safe_filename(name, f"bilaga_{index + 1}")
            if filename in used:
                filename = f"{index + 1}_{filename}"
            used.add(filename)
            path = folder / filename
            content_type = mimetypes.guess_type(filename)[0]
            if not await self._hass.async_add_executor_job(_usable_file, path):
                try:
                    content, served_type = await self._client.download_file(file["url"])
                except (VklassConnectionError, KeyError) as err:
                    _LOGGER.warning(
                        "News archive: could not download %s from article %s: %s",
                        name or filename,
                        article.get("id"),
                        err,
                    )
                    failed.append(name or filename)
                    continue
                await self._hass.async_add_executor_job(_write_bytes, path, content)
                if served_type:
                    content_type = served_type.split(";")[0].strip()
            saved.append(
                {
                    "name": name or filename,
                    "url": file.get("url"),
                    "path": str(path),
                    "content_type": content_type,
                    "media_content_id": (
                        f"media-source://media_source/{key}/{MEDIA_SUBDIR}/{article.get('id')}/{filename}"
                        if key
                        else None
                    ),
                }
            )
        return saved, failed


def _usable_file(path: pathlib.Path) -> bool:
    """An earlier download that can be reused: not empty, and a PDF that is complete."""
    if not path.is_file():
        return False
    size = path.stat().st_size
    if size == 0:
        return False
    if path.suffix.lower() != ".pdf":
        return True
    with path.open("rb") as file:
        head = file.read(8)
        file.seek(max(0, size - 2048))
        return is_complete_pdf(head, file.read())


def _write_text(folder: pathlib.Path, text: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "article.txt").write_text(text, encoding="utf-8")


def _write_bytes(path: pathlib.Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(content)
    tmp.replace(path)
