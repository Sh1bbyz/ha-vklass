"""Offline tests for the news archive (event vklass_new_article). Invented data only."""

from __future__ import annotations

import importlib
import os
import pathlib
import sys
import tempfile
import time
import types
from datetime import datetime, timedelta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _fakeha

_fakeha.install()

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = "vklass_under_test_news_archive"
_pkg = types.ModuleType(PKG)
_pkg.__path__ = [str(ROOT / "custom_components" / "vklass")]
sys.modules[PKG] = _pkg

api = importlib.import_module(f"{PKG}.api")
archive_mod = importlib.import_module(f"{PKG}.news_archive")

from _fakeaio import run_tests


class FakeBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def async_fire(self, event_type: str, data: dict) -> None:
        self.events.append((event_type, data))


class FakeHass:
    def __init__(self, media: pathlib.Path) -> None:
        self.bus = FakeBus()
        self.config = types.SimpleNamespace(
            media_dirs={"local": str(media)}, path=lambda *p: str(media.joinpath(*p))
        )

    async def async_add_executor_job(self, func, *args):
        return func(*args)


class FakeClient:
    def __init__(self, fail: set[str] | None = None) -> None:
        self.downloads: list[str] = []
        self.fail = fail or set()

    async def download_file(self, url: str):
        self.downloads.append(url)
        if url in self.fail:
            raise api.VklassConnectionError("HTTP 404")
        return b"%PDF-1.4 test\n%%EOF\n", "application/pdf"


def _article(article_id: int, date: str, files=None, text="Hela texten") -> dict:
    return {
        "id": article_id,
        "url": f"https://custodian.vklass.se/Home/News/{article_id}",
        "title": f"Veckobrev {article_id}",
        "publish_date": date,
        "author": "Lärare Testsson",
        "intro": "Kort intro",
        "text": text,
        "tags": ["6A26"],
        "files": files or [],
        "children": ["Barn A"],
    }


def _make(fail: set[str] | None = None, **settings):
    tmp = pathlib.Path(tempfile.mkdtemp())
    hass = FakeHass(tmp)
    client = FakeClient(fail)
    settings.setdefault("download", True)
    archive = archive_mod.NewsArchive(
        hass, "entry1", client, archive_mod.NewsArchiveSettings(**settings)
    )
    return archive, hass, client, tmp


def _days_ago(days: int) -> str:
    return (datetime.now().date() - timedelta(days=days)).isoformat()  # noqa: DTZ005


def test_safe_filename():
    assert archive_mod.safe_filename("Veckobrev v.3 åäö.pdf") == "Veckobrev_v.3_aao.pdf"
    assert archive_mod.safe_filename("../../etc/passwd") == "etc_passwd"
    assert archive_mod.safe_filename("///", "bilaga_1") == "bilaga_1"


def test_new_articles_oldest_first_and_skips_seen():
    news = [
        _article(3, "2027-01-12"),
        _article(1, "2027-01-10"),
        _article(2, "2027-01-11"),
    ]
    fresh = archive_mod.new_articles(news, {2})
    assert [a["id"] for a in fresh] == [1, 3]


def test_article_text_is_intro_then_body():
    assert (
        archive_mod.article_text({"intro": "Hej!", "text": "Mer text."})
        == "Hej!\n\nMer text."
    )
    assert archive_mod.article_text({"intro": "Bara intro", "text": ""}) == "Bara intro"
    assert archive_mod.article_text({"intro": None, "text": None}) == ""


async def test_no_article_txt_without_text():
    archive, _hass, _client, tmp = _make()
    article = _article(
        12,
        "2027-01-10",
        [{"name": "a.pdf", "url": "https://files.vklass.se/a.pdf"}],
        text="",
    )
    article["intro"] = ""
    await archive.async_publish(article)
    folder = tmp / "vklass" / "2027-01-10_12"
    assert (folder / "a.pdf").exists() and not (folder / "article.txt").exists()


def test_article_folder_is_date_and_id():
    assert (
        archive_mod.article_folder({"id": 7, "publish_date": "2026-12-11"})
        == "2026-12-11_7"
    )
    assert archive_mod.article_folder({"id": 7, "publish_date": None}) == "7"
    assert archive_mod.article_folder({"id": 7, "publish_date": "../x"}) == "7"


def test_settings_from_options_defaults_and_minimum_look_back():
    s = archive_mod.NewsArchiveSettings.from_options({})
    assert (s.download, s.retention_days, s.text_length, s.lookback_days) == (
        False,
        30,
        2000,
        3,
    )
    s = archive_mod.NewsArchiveSettings.from_options({"news_lookback_days": 1})
    assert s.lookback_days == 3  # never shorter than the news sensor's window


async def test_first_run_announces_current_articles_as_backfill():
    archive, hass, _client, _ = _make()
    await archive.async_process([_article(1, _days_ago(0))])
    [(_, data)] = hass.bus.events
    assert data["id"] == 1 and data["backfill"] is True
    assert archive._store.data == {"seen": [1]}


async def test_new_article_is_announced_once_with_files():
    archive, hass, client, tmp = _make()
    archive._store.data = {"seen": [1]}
    files = [{"name": "Veckobrev v3.pdf", "url": "https://files.vklass.se/abc.pdf"}]
    today = _days_ago(0)
    news = [_article(1, _days_ago(1)), _article(2, today, files)]
    await archive.async_process(news)
    await archive.async_process(news)  # second time: nothing new
    [(event_type, data)] = hass.bus.events
    assert event_type == "vklass_new_article"
    assert (
        data["id"] == 2 and data["children"] == ["Barn A"] and data["backfill"] is False
    )
    assert (
        data["text"] == "Kort intro\n\nHela texten" and data["text_truncated"] is False
    )
    [f] = data["files"]
    assert (
        f["media_content_id"]
        == f"media-source://media_source/local/vklass/{today}_2/Veckobrev_v3.pdf"
    )
    assert f["content_type"] == "application/pdf"
    assert data["attachments"] == [
        {
            "media_content_id": f["media_content_id"],
            "media_content_type": "application/pdf",
        }
    ]
    assert (
        tmp / "vklass" / f"{today}_2" / "Veckobrev_v3.pdf"
    ).read_bytes() == b"%PDF-1.4 test\n%%EOF\n"
    assert (tmp / "vklass" / f"{today}_2" / "article.txt").read_text(
        encoding="utf-8"
    ) == "Kort intro\n\nHela texten"
    assert client.downloads == ["https://files.vklass.se/abc.pdf"]


async def test_downloads_off_by_default_lists_files_without_saving():
    archive, hass, client, tmp = _make(download=False)
    archive._store.data = {"seen": []}
    files = [{"name": "Brev.pdf", "url": "https://files.vklass.se/b.pdf"}]
    await archive.async_process([_article(3, _days_ago(0), files)])
    [(_, data)] = hass.bus.events
    assert data["files"] == [
        {
            "name": "Brev.pdf",
            "url": "https://files.vklass.se/b.pdf",
            "path": None,
            "content_type": "application/pdf",
            "media_content_id": None,
        }
    ]
    assert data["attachments"] == [] and client.downloads == []
    assert not (tmp / "vklass").exists()


async def test_older_article_after_raised_look_back_is_backfill():
    archive, hass, _client, _ = _make(lookback_days=30)
    archive._store.data = {"seen": [1]}
    await archive.async_process([_article(1, _days_ago(0)), _article(9, _days_ago(10))])
    [(_, data)] = hass.bus.events
    assert data["id"] == 9 and data["backfill"] is True


async def test_failed_download_is_reported_and_article_still_announced():
    url = "https://files.vklass.se/missing.pdf"
    archive, hass, _client, _ = _make(fail={url})
    archive._store.data = {"seen": []}
    await archive.async_process(
        [_article(5, _days_ago(0), [{"name": "Brev.pdf", "url": url}])]
    )
    [(_, data)] = hass.bus.events
    assert data["files"] == [] and data["files_failed"] == ["Brev.pdf"]


async def test_text_is_cut_to_the_set_length():
    archive, hass, _client, _ = _make(text_length=100)
    archive._store.data = {"seen": []}
    await archive.async_process([_article(6, _days_ago(0), text="x" * 150)])
    [(_, data)] = hass.bus.events
    assert len(data["text"]) == 100 and data["text_truncated"] is True


async def test_text_length_zero_leaves_text_out():
    archive, hass, _client, _ = _make(text_length=0)
    archive._store.data = {"seen": []}
    await archive.async_process([_article(7, _days_ago(0))])
    [(_, data)] = hass.bus.events
    assert data["text"] == "" and data["text_truncated"] is True


async def test_resend_does_not_download_twice():
    archive, hass, client, _ = _make()
    files = [{"name": "a.pdf", "url": "https://files.vklass.se/a.pdf"}]
    article = _article(7, "2027-01-10", files)
    await archive.async_publish(article)
    await archive.async_publish(article)
    assert len(hass.bus.events) == 2
    assert client.downloads == ["https://files.vklass.se/a.pdf"]


def test_remove_old_folders_only_old_numeric_folders():
    root = pathlib.Path(tempfile.mkdtemp())
    old, legacy, new, other = (
        root / "2026-11-01_111",
        root / "112",
        root / "2026-12-20_222",
        root / "notes",
    )
    for folder in (old, legacy, new, other):
        folder.mkdir()
        (folder / "a.txt").write_text("x")
    past = time.time() - 40 * 86400
    for folder in (old, legacy, other):
        os.utime(folder, (past, past))
    assert archive_mod.remove_old_folders(root, 30 * 86400) == 2
    assert not old.exists() and not legacy.exists()
    assert new.exists() and other.exists()


async def test_cleanup_runs_with_retention_and_not_when_zero():
    for days, expect_gone in ((30, True), (0, False)):
        archive, _hass, _client, tmp = _make(retention_days=days)
        archive._store.data = {"seen": []}
        folder = tmp / "vklass" / "2026-11-01_123"
        folder.mkdir(parents=True)
        past = time.time() - 40 * 86400
        os.utime(folder, (past, past))
        await archive.async_process([])
        assert (not folder.exists()) is expect_gone


async def test_download_refuses_non_vklass_hosts():
    from _fakeaio import FakeSession

    session = FakeSession()
    client = api.VklassClient(session, cookie="TEST-COOKIE")
    for url in (
        "https://evil.example.com/a.pdf",
        "http://files.vklass.se/a.pdf",
        "https://vklass.se.evil.com/a.pdf",
    ):
        try:
            await client.download_file(url)
        except api.VklassConnectionError:
            continue
        raise AssertionError(f"expected refusal for {url}")
    assert session.calls == []


async def test_download_reads_the_whole_file_in_chunks():
    from _fakeaio import FakeResp, FakeSession

    body = b"%PDF-1.4 " + b"x" * 1000 + b" %%EOF"
    session = FakeSession(
        lambda m, u, **kw: FakeResp(
            body=body, headers={"Content-Type": "application/pdf"}, chunk_size=7
        )
    )
    client = api.VklassClient(session, cookie="TEST-COOKIE")
    data, content_type = await client.download_file("https://files.vklass.se/a.pdf")
    assert data == body and content_type == "application/pdf"


async def test_download_refuses_a_pdf_that_is_not_one():
    from _fakeaio import FakeResp, FakeSession

    session = FakeSession(
        lambda m, u, **kw: FakeResp(
            body=b'{"error": "denied"}', headers={"Content-Type": "application/json"}
        )
    )
    client = api.VklassClient(session, cookie="TEST-COOKIE")
    try:
        await client.download_file("https://files.vklass.se/a.pdf")
    except api.VklassConnectionError:
        return
    raise AssertionError("expected a refusal for a .pdf that is not a PDF")


async def test_a_broken_earlier_download_is_fetched_again():
    archive, _hass, client, tmp = _make()
    folder = tmp / "vklass" / "2027-01-10_8"
    folder.mkdir(parents=True)
    (folder / "a.pdf").write_bytes(b"%PDF-1.4 cut off")  # starts right, no end marker
    files = [{"name": "a.pdf", "url": "https://files.vklass.se/a.pdf"}]
    await archive.async_publish(_article(8, "2027-01-10", files))
    assert client.downloads == ["https://files.vklass.se/a.pdf"]
    assert (folder / "a.pdf").read_bytes() == b"%PDF-1.4 test\n%%EOF\n"


async def test_download_refuses_a_cut_off_body():
    from _fakeaio import FakeResp, FakeSession

    body = b"%PDF-1.4 " + b"x" * 100
    session = FakeSession(
        lambda m, u, **kw: FakeResp(
            body=body,
            headers={"Content-Type": "application/pdf", "Content-Length": "5000"},
        )
    )
    client = api.VklassClient(session, cookie="TEST-COOKIE")
    try:
        await client.download_file("https://files.vklass.se/a.pdf")
    except api.VklassConnectionError:
        return
    raise AssertionError("expected a refusal for a body shorter than Content-Length")


async def test_download_refuses_a_pdf_without_end_marker():
    from _fakeaio import FakeResp, FakeSession

    session = FakeSession(
        lambda m, u, **kw: FakeResp(
            body=b"%PDF-1.4 no end", headers={"Content-Type": "application/pdf"}
        )
    )
    client = api.VklassClient(session, cookie="TEST-COOKIE")
    try:
        await client.download_file("https://files.vklass.se/a.pdf")
    except api.VklassConnectionError:
        return
    raise AssertionError("expected a refusal for a PDF without %%EOF")


def test_is_complete_pdf():
    assert api.is_complete_pdf(b"%PDF-1.7", b"...\n%%EOF\n")
    assert not api.is_complete_pdf(b"%PDF-1.7", b"...cut")
    assert not api.is_complete_pdf(b"<html>", b"%%EOF")


async def test_download_refuses_a_redirect_outside_vklass():
    from _fakeaio import FakeResp, FakeSession

    session = FakeSession(
        lambda m, u, **kw: FakeResp(
            body=b"%PDF-1.4\n%%EOF\n",
            headers={"Content-Type": "application/pdf"},
            url="https://evil.example.com/a.pdf",
        )
    )
    client = api.VklassClient(session, cookie="TEST-COOKIE")
    try:
        await client.download_file("https://files.vklass.se/a.pdf")
    except api.VklassConnectionError:
        return
    raise AssertionError("expected a refusal after a redirect outside vklass.se")


if __name__ == "__main__":
    run_tests(globals())
