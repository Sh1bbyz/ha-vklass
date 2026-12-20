"""Attachments of upcoming assignments: saved in the local media folder, with links that open them.

Only used when attachment downloads are turned on (the same option as for news attachments).
Files on files.vklass.se need a signed-in Vklass session, so a dashboard cannot link to them. They are
saved with the integration's own session in `media/vklass/uppgifter/<date>_<id>/`, and each file gets:

- `media_content_id`, for ai_task.generate_data's attachments,
- `local_url`, a link to AssignmentFileView signed by Home Assistant, which opens the file without
  signing in. (Home Assistant's own /media view only serves audio, video and images, not PDFs.)

The assignment itself (title, date, type, description, assessment and file names) is also saved as
`_uppgift.txt` in the same folder, linked as the assignment's `info_url`, so nothing needs Vklass.

Signed links stop working after LINK_VALIDITY, and at every Home Assistant restart (the signing secret
is made at start-up). Every full refresh signs them again, so the links in the sensor stay usable.
Anyone who has a link can open that file until it expires.
"""

from __future__ import annotations

import logging
import mimetypes
import pathlib
import re
from collections.abc import Sequence
from datetime import timedelta
from typing import Final

from aiohttp import web
from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant

from .api import VklassClient, VklassConnectionError
from .models import Assignment, AssignmentFile
from .news_archive import (
    MEDIA_SUBDIR,
    _usable_file,
    _write_bytes,
    remove_old_folders,
    safe_filename,
)

_LOGGER = logging.getLogger(__name__)

ASSIGNMENT_SUBDIR: Final = "uppgifter"
# Longer than the time between two full refreshes, so a link never expires while it is shown
LINK_VALIDITY: Final = timedelta(days=3)
# The assignment as text. safe_filename strips leading underscores, so no attachment gets this name.
INFO_FILENAME: Final = "_uppgift.txt"


VIEW_URL: Final = "/api/vklass/uppgifter"
_FOLDER_NAME_RE: Final = re.compile(r"\d{4}-\d{2}-\d{2}_\d+")
# Names safe_filename makes. A leading dot and unfinished downloads (.part) are never served.
_FILE_NAME_RE: Final = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")


def media_root(hass: HomeAssistant) -> tuple[pathlib.Path, str | None]:
    """The folder assignment files are saved in, and the media-source key that serves it."""
    dirs = hass.config.media_dirs
    key = "local" if "local" in dirs else next(iter(dirs), None)
    root = pathlib.Path(dirs[key]) if key else pathlib.Path(hass.config.path("media"))
    return root / MEDIA_SUBDIR / ASSIGNMENT_SUBDIR, key


class AssignmentFileView(HomeAssistantView):
    """Serves saved assignment files. Needs a signed-in user or a signed link."""

    url = VIEW_URL + "/{folder}/{filename}"
    name = "api:vklass:assignment_file"
    requires_auth = True

    async def get(
        self, request: web.Request, folder: str, filename: str
    ) -> web.StreamResponse:
        if (
            not _FOLDER_NAME_RE.fullmatch(folder)
            or not _FILE_NAME_RE.fullmatch(filename)
            or filename.endswith(".part")
        ):
            raise web.HTTPNotFound
        hass: HomeAssistant = request.app[KEY_HASS]
        path = media_root(hass)[0] / folder / filename
        if not await hass.async_add_executor_job(path.is_file):
            raise web.HTTPNotFound
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        if content_type.startswith("text/"):
            content_type += "; charset=utf-8"
        return web.FileResponse(
            path,
            headers={
                "Content-Type": content_type,
                "Content-Disposition": f'inline; filename="{filename}"',
                "Cache-Control": "private, no-store",
            },
        )


def assignment_folder(assignment: Assignment) -> str:
    """The assignment's folder: its date and id, so folders sort by date."""
    return f"{assignment['start'][:10]}_{assignment['id']}"


def assignment_text(assignment: Assignment, child: str | None = None) -> str:
    """The assignment as plain text, for _uppgift.txt."""
    lines = [assignment["title"] or "Uppgift", ""]
    if child:
        lines.append(f"Barn: {child}")
    lines.append(f"Datum: {assignment['start'][:10]}")
    if assignment["tags"]:
        lines.append(f"Typ: {', '.join(assignment['tags'])}")
    if assignment["assessment"]:
        lines.append(f"Bedömning: {assignment['assessment']}")
    if assignment["description"]:
        lines += ["", assignment["description"]]
    if assignment["files"]:
        lines += ["", "Bilagor:"] + [f"- {f['name']}" for f in assignment["files"]]
    return "\n".join(lines) + "\n"


def _write_info(folder: pathlib.Path, text: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / INFO_FILENAME
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")
    else:
        # Unchanged: still mark the folder as in use, so the clean-up keeps it while it is listed
        path.touch()


class AssignmentFiles:
    """Saves assignment attachments for one config entry."""

    def __init__(self, hass: HomeAssistant, client: VklassClient) -> None:
        self._hass = hass
        self._client = client

    async def async_attach(
        self,
        assignments: Sequence[Assignment],
        retention_days: int,
        child: str | None = None,
    ) -> list[Assignment]:
        """The assignments with their text and files saved and linked.

        A file that fails keeps only its Vklass URL and gets no local_url.
        """
        root, key = media_root(self._hass)
        result: list[Assignment] = []
        for assignment in assignments:
            if assignment["id"] is None:
                result.append(assignment)
                continue
            folder_name = assignment_folder(assignment)
            await self._hass.async_add_executor_job(
                _write_info, root / folder_name, assignment_text(assignment, child)
            )
            files: list[AssignmentFile] = []
            used: set[str] = set()
            for index, file in enumerate(assignment["files"]):
                files.append(
                    await self._async_save(
                        file, root, key, folder_name, index, used, assignment["id"]
                    )
                )
            saved = [f for f in files if f.get("media_content_id")]
            result.append(
                {
                    **assignment,
                    "info_url": async_sign_path(
                        self._hass,
                        f"{VIEW_URL}/{folder_name}/{INFO_FILENAME}",
                        LINK_VALIDITY,
                        use_content_user=True,
                    ),
                    "files": files,
                    # Ready for ai_task.generate_data's attachments field
                    "attachments": [
                        {
                            "media_content_id": f["media_content_id"] or "",
                            "media_content_type": f.get("content_type")
                            or "application/octet-stream",
                        }
                        for f in saved
                    ],
                }
            )
        if retention_days > 0:
            removed = await self._hass.async_add_executor_job(
                remove_old_folders, root, retention_days * 86400
            )
            if removed:
                _LOGGER.debug(
                    "Assignment files: removed %d folder(s) older than %d days",
                    removed,
                    retention_days,
                )
        return result

    async def _async_save(
        self,
        file: AssignmentFile,
        root: pathlib.Path,
        key: str | None,
        folder_name: str,
        index: int,
        used: set[str],
        assignment_id: int,
    ) -> AssignmentFile:
        filename = safe_filename(file["name"], f"bilaga_{index + 1}")
        if filename in used:
            filename = f"{index + 1}_{filename}"
        used.add(filename)
        path = root / folder_name / filename
        content_type = mimetypes.guess_type(filename)[0]
        if not await self._hass.async_add_executor_job(_usable_file, path):
            try:
                content, served_type = await self._client.download_file(file["url"])
            except VklassConnectionError as err:
                _LOGGER.warning(
                    "Assignment files: could not download %s from assignment %s: %s",
                    file["name"],
                    assignment_id,
                    err,
                )
                return file
            await self._hass.async_add_executor_job(_write_bytes, path, content)
            if served_type and served_type.split(";")[0].strip() not in (
                "application/octet-stream",
                "binary/octet-stream",
            ):
                content_type = served_type.split(";")[0].strip()
        relative = f"{MEDIA_SUBDIR}/{ASSIGNMENT_SUBDIR}/{folder_name}/{filename}"
        return {
            **file,
            "content_type": content_type,
            "media_content_id": f"media-source://media_source/{key}/{relative}"
            if key
            else None,
            "local_url": async_sign_path(
                self._hass,
                f"{VIEW_URL}/{folder_name}/{filename}",
                LINK_VALIDITY,
                use_content_user=True,
            ),
        }
