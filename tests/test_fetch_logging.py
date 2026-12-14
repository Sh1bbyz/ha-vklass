"""Debug logging for each page that is fetched. Invented data only."""

from __future__ import annotations

import importlib
import logging
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = "vklass_under_test_fetch_logging"
_pkg = types.ModuleType(PKG)
_pkg.__path__ = [str(ROOT / "custom_components" / "vklass")]
sys.modules[PKG] = _pkg

api = importlib.import_module(f"{PKG}.api")
LOGGER = logging.getLogger(api.__name__)

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _fakeaio import FakeResp, FakeSession, run_tests


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record):
        self.messages.append(record.getMessage())


class TextSession(FakeSession):
    def __init__(self, text: str):
        super().__init__()
        self.text = text

    def respond(self, method, url, **kw):
        return FakeResp(status=200, text=self.text)


def test_path_masks_long_numbers_and_drops_the_query():
    assert (
        api._path(f"{api.BASE_URL}/StudyOverview/Grades/1234567?school=9876")
        == "/StudyOverview/Grades/<id>"
    )


async def test_each_fetch_logs_the_page_without_ids_or_query():
    handler = Capture()
    LOGGER.addHandler(handler)
    LOGGER.setLevel(logging.DEBUG)
    try:
        client = api.VklassClient(
            TextSession("<html></html>"), "test-user", "test-pass"
        )
        await client.get_news()
    finally:
        LOGGER.removeHandler(handler)
    fetched = [
        m for m in handler.messages if m.startswith(("GET ", "POST ", "Fetched"))
    ]
    assert fetched, handler.messages
    assert "/Home/News/" in fetched[0]
    assert "?" not in fetched[0]


SECRET_NAME = "Secretchild Testsson"


def _care_page(model_text: str) -> str:
    return (
        "e.enhanceServerHtml('careschedule-overview', 'common/views/x', '"
        + model_text
        + "', 'careScheduleOverviewClientModel', '', null)"
    )


def _captured(fn) -> list[str]:
    capture = Capture()
    LOGGER.addHandler(capture)
    LOGGER.setLevel(logging.DEBUG)
    try:
        fn()
    finally:
        LOGGER.removeHandler(capture)
    return capture.messages


def test_care_schedule_content_is_never_logged():
    good = (
        '{"childInSchoolItems": [{"student": {"id": 987654, "name": "'
        + SECRET_NAME
        + '"}, "schoolId": 9001, "holidayData": {}}], "schoolHolidayData": {},'
        ' "schoolClosedData": {}, "scheduleData": []}'
    )
    messages = _captured(lambda: api.parse_care_schedule(_care_page(good)))
    bad = good.replace('"schoolId"', '\\q"schoolId"')

    def parse_bad():
        try:
            api.parse_care_schedule(_care_page(bad))
        except api.VklassConnectionError:
            pass

    messages += _captured(parse_bad)
    text = "\n".join(messages)
    assert messages
    assert SECRET_NAME not in text
    assert "987654" not in text


async def test_error_messages_hide_student_ids():
    class Refused(FakeSession):
        def respond(self, method, url, **kw):
            return FakeResp(status=500, text="")

    client = api.VklassClient(Refused(), cookie="TEST-COOKIE")
    try:
        await client.get_grades(987654, 9001)
    except api.VklassConnectionError as err:
        assert "987654" not in str(err)
        return
    raise AssertionError("expected VklassConnectionError")


if __name__ == "__main__":
    run_tests(globals())
