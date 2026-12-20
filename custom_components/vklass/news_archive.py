"""New news articles: announce them as an event, and optionally save their attachments.

Each new article fires the event `vklass_new_article` once, with its text (cut to a set length) and
its attachments, so an automation can, for example, have an AI Task summarise a weekly letter. When
attachment downloads are turned on (off by default), the attachments are saved in the local media
folder with the integration's own session, so nothing else has to sign in to Vklass, and folders
older than the retention period are removed again.

The ids of articles already announced are stored, so a restart does not announce them again.
Articles seen on the first run, and articles older than NEWS_DAYS when first seen (after the
look-back is raised), are announced with `backfill: true`, so automations can skip them.
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import pathlib
import re
import shutil
import time
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Final

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .api import VklassClient, VklassConnectionError, is_complete_pdf
from .const import (
    DEFAULT_ATTACHMENT_RETENTION_DAYS,
    DEFAULT_NEWS_EVENT_TEXT_LENGTH,
    DEFAULT_NEWS_LOOKBACK_DAYS,
    DOMAIN,
    NEWS_DAYS,
    OPTION_ATTACHMENT_RETENTION_DAYS,
    OPTION_DOWNLOAD_ATTACHMENTS,
    OPTION_NEWS_EVENT_TEXT_LENGTH,
    OPTION_NEWS_LOOKBACK_DAYS,
)
from .models import NewsArticleEvent, NewsEventFile

_LOGGER = logging.getLogger(__name__)

EVENT_NEW_ARTICLE: Final = "vklass_new_article"
STORE_VERSION: Final = 1
# Announced article ids kept in storage. Far more than the longest look-back of articles.
MAX_SEEN: Final = 1000
MEDIA_SUBDIR: Final = "vklass"
# Old attachment folders are looked for at most this often
CLEANUP_INTERVAL: Final = 6 * 3600

_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
# Article folders: "<publish date>_<id>", or "<id>" for an article without a date
_FOLDER_RE = re.compile(r"(\d{4}-\d{2}-\d{2}_)?\d+")


@dataclass(frozen=True, slots=True)
class NewsArchiveSettings:
    """The archive's options, read from the config entry when the coordinator is built."""

    download: bool = False
    retention_days: int = DEFAULT_ATTACHMENT_RETENTION_DAYS
    text_length: int = DEFAULT_NEWS_EVENT_TEXT_LENGTH
    lookback_days: int = DEFAULT_NEWS_LOOKBACK_DAYS

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> NewsArchiveSettings:
        return cls(
            download=bool(options.get(OPTION_DOWNLOAD_ATTACHMENTS, False)),
            retention_days=int(
                options.get(
                    OPTION_ATTACHMENT_RETENTION_DAYS, DEFAULT_ATTACHMENT_RETENTION_DAYS
                )
            ),
            text_length=int(
                options.get(
                    OPTION_NEWS_EVENT_TEXT_LENGTH, DEFAULT_NEWS_EVENT_TEXT_LENGTH
                )
            ),
            lookback_days=max(
                NEWS_DAYS,
                int(options.get(OPTION_NEWS_LOOKBACK_DAYS, DEFAULT_NEWS_LOOKBACK_DAYS)),
            ),
        )


def safe_filename(name: str, fallback: str = "bilaga") -> str:
    """A file name that is safe on disk and in a media-source id: ASCII letters, digits, . _ -"""
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    cleaned = _UNSAFE_RE.sub("_", folded).strip("._")
    return cleaned[:120] or fallback


def article_folder(article: Mapping[str, Any]) -> str:
    """The article's folder name: its publish date and id, so folders sort by date."""
    published = str(article.get("publish_date") or "")
    article_id = str(article.get("id"))
    return f"{published}_{article_id}" if _DATE_RE.fullmatch(published) else article_id


def article_text(article: Mapping[str, Any]) -> str:
    """The article's whole text: the intro, then the body (Vklass keeps them in separate fields)."""
    parts = (
        str(article.get("intro") or "").strip(),
        str(article.get("text") or "").strip(),
    )
    return "\n\n".join(part for part in parts if part)


def published_within(
    news: Iterable[Mapping[str, Any]], days: int, today: date | None = None
) -> list[Mapping[str, Any]]:
    """Articles published within the last `days` days (an article without a date is kept)."""
    # Local time, like the cutoff in VklassClient.get_news
    cutoff = ((today or datetime.now().date()) - timedelta(days=days)).isoformat()
    return [a for a in news if (a.get("publish_date") or cutoff) >= cutoff]


def new_articles(
    news: Iterable[Mapping[str, Any]], seen: set[int]
) -> list[Mapping[str, Any]]:
    """Articles not announced yet, oldest first, so notifications arrive in publishing order."""
    fresh = [a for a in news if isinstance(a.get("id"), int) and a["id"] not in seen]
    return sorted(fresh, key=lambda a: (a.get("publish_date") or "", a["id"]))


class NewsArchive:
    """Announces new articles for one config entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        client: VklassClient,
        settings: NewsArchiveSettings | None = None,
    ) -> None:
        self._hass = hass
        self._entry_id = entry_id
        self._client = client
        self.settings = settings or NewsArchiveSettings()
        self._store: Store[dict[str, Any]] = Store(
            hass, STORE_VERSION, f"{DOMAIN}.news_seen.{entry_id}"
        )
        self._seen: list[int] | None = None
        self._lock = asyncio.Lock()
        self._last_cleanup: float | None = None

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
                first_run = False
                if self._seen is None:
                    stored = await self._store.async_load()
                    first_run = stored is None
                    self._seen = (
                        []
                        if stored is None
                        else [int(i) for i in stored.get("seen", [])]
                    )
                fresh = new_articles(news, set(self._seen))
                recent = {a["id"] for a in published_within(fresh, NEWS_DAYS)}
                for article in fresh:
                    await self.async_publish(
                        article, backfill=first_run or article["id"] not in recent
                    )
                    self._seen.append(article["id"])
                if fresh or first_run:
                    self._seen = self._seen[-MAX_SEEN:]
                    await self._store.async_save({"seen": self._seen})
            await self._async_cleanup()
        except Exception:  # A background task: log it instead of failing silently
            _LOGGER.exception("News archive: could not process new articles")

    async def async_publish(
        self, article: Mapping[str, Any], backfill: bool = False
    ) -> NewsArticleEvent:
        """Fire the event for one article, after saving its attachments if downloads are on.

        Also used to resend an article.
        """
        text = article_text(article)
        limit = self.settings.text_length
        if self.settings.download:
            files, failed = await self._async_save_files(article, text)
        else:
            files = [
                {
                    "name": str(f.get("name") or ""),
                    "url": f.get("url"),
                    "path": None,
                    "content_type": mimetypes.guess_type(str(f.get("name") or ""))[0],
                    "media_content_id": None,
                }
                for f in article.get("files") or []
            ]
            failed = []
        data: NewsArticleEvent = {
            "entry_id": self._entry_id,
            "id": article.get("id"),
            "title": article.get("title"),
            "url": article.get("url"),
            "publish_date": article.get("publish_date"),
            "author": article.get("author"),
            "children": [c for c in article.get("children") or [] if c],
            "tags": list(article.get("tags") or []),
            "text": text[:limit],
            "text_truncated": len(text) > limit,
            "backfill": backfill,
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
        self._hass.bus.async_fire(EVENT_NEW_ARTICLE, dict(data))
        _LOGGER.debug(
            "News archive: announced article %s (backfill: %s) with %d file(s), %d failed",
            data["id"],
            backfill,
            len(files),
            len(failed),
        )
        return data

    async def _async_save_files(
        self, article: Mapping[str, Any], text: str
    ) -> tuple[list[NewsEventFile], list[str]]:
        root, key = self._media_root()
        folder_name = article_folder(article)
        folder = root / folder_name
        await self._hass.async_add_executor_job(_write_text, folder, text)
        saved: list[NewsEventFile] = []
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
                        f"media-source://media_source/{key}/{MEDIA_SUBDIR}/{folder_name}/{filename}"
                        if key
                        else None
                    ),
                }
            )
        return saved, failed

    async def _async_cleanup(self) -> None:
        """Remove attachment folders older than the retention period (0 keeps them)."""
        days = self.settings.retention_days
        now = time.monotonic()
        if days <= 0 or (
            self._last_cleanup is not None
            and now - self._last_cleanup < CLEANUP_INTERVAL
        ):
            return
        self._last_cleanup = now
        root, _ = self._media_root()
        removed = await self._hass.async_add_executor_job(
            remove_old_folders, root, days * 86400
        )
        if removed:
            _LOGGER.debug(
                "News archive: removed %d attachment folder(s) older than %d days",
                removed,
                days,
            )


def remove_old_folders(root: pathlib.Path, max_age_seconds: float) -> int:
    """Remove article folders ("<date>_<id>" or "<id>") not changed within max_age_seconds."""
    if not root.is_dir():
        return 0
    cutoff = time.time() - max_age_seconds
    removed = 0
    for folder in root.iterdir():
        if (
            folder.is_dir()
            and not folder.is_symlink()
            and _FOLDER_RE.fullmatch(folder.name)
            and folder.stat().st_mtime < cutoff
        ):
            shutil.rmtree(folder, ignore_errors=True)
            removed += 1
    return removed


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
    if text:
        (folder / "article.txt").write_text(text, encoding="utf-8")


def _write_bytes(path: pathlib.Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(content)
    tmp.replace(path)
