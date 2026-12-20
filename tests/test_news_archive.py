"""Offline tests for the news archive (event vklass_new_article). Invented data only."""

from __future__ import annotations

import importlib
import pathlib
import sys
import tempfile
import types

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


def _make(fail: set[str] | None = None):
    tmp = pathlib.Path(tempfile.mkdtemp())
    hass = FakeHass(tmp)
    client = FakeClient(fail)
    return archive_mod.NewsArchive(hass, "entry1", client), hass, client, tmp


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


async def test_first_run_records_without_announcing():
    archive, hass, _client, _ = _make()
    await archive.async_process([_article(1, "2027-01-10")])
    assert hass.bus.events == []
    assert archive._store.data == {"seen": [1]}


async def test_new_article_is_announced_once_with_files():
    archive, hass, client, tmp = _make()
    await archive.async_process([_article(1, "2027-01-10")])
    files = [{"name": "Veckobrev v3.pdf", "url": "https://files.vklass.se/abc.pdf"}]
    news = [_article(1, "2027-01-10"), _article(2, "2027-01-11", files)]
    await archive.async_process(news)
    await archive.async_process(news)  # second time: nothing new
    assert len(hass.bus.events) == 1
    event_type, data = hass.bus.events[0]
    assert event_type == "vklass_new_article"
    assert data["id"] == 2 and data["children"] == ["Barn A"]
    assert data["text"] == "Hela texten" and data["text_truncated"] is False
    [f] = data["files"]
    assert (
        f["media_content_id"]
        == "media-source://media_source/local/vklass/2/Veckobrev_v3.pdf"
    )
    assert f["content_type"] == "application/pdf"
    assert data["attachments"] == [
        {
            "media_content_id": f["media_content_id"],
            "media_content_type": "application/pdf",
        }
    ]
    assert (
        tmp / "vklass" / "2" / "Veckobrev_v3.pdf"
    ).read_bytes() == b"%PDF-1.4 test\n%%EOF\n"
    assert (tmp / "vklass" / "2" / "article.txt").read_text(
        encoding="utf-8"
    ) == "Hela texten"
    assert client.downloads == ["https://files.vklass.se/abc.pdf"]


async def test_failed_download_is_reported_and_article_still_announced():
    url = "https://files.vklass.se/missing.pdf"
    archive, hass, _client, _ = _make(fail={url})
    archive._store.data = {"seen": []}
    await archive.async_process(
        [_article(5, "2027-01-10", [{"name": "Brev.pdf", "url": url}])]
    )
    [(_, data)] = hass.bus.events
    assert data["files"] == [] and data["files_failed"] == ["Brev.pdf"]


async def test_long_text_is_cut_in_the_event():
    archive, hass, _client, _ = _make()
    archive._store.data = {"seen": []}
    await archive.async_process([_article(6, "2027-01-10", text="x" * 9000)])
    [(_, data)] = hass.bus.events
    assert (
        len(data["text"]) == archive_mod.MAX_EVENT_TEXT
        and data["text_truncated"] is True
    )


async def test_resend_does_not_download_twice():
    archive, hass, client, _ = _make()
    files = [{"name": "a.pdf", "url": "https://files.vklass.se/a.pdf"}]
    article = _article(7, "2027-01-10", files)
    await archive.async_publish(article)
    await archive.async_publish(article)
    assert len(hass.bus.events) == 2
    assert client.downloads == ["https://files.vklass.se/a.pdf"]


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
    folder = tmp / "vklass" / "8"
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


if __name__ == "__main__":
    run_tests(globals())
