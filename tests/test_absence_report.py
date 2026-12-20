"""Offline tests for reporting an absence for today. Invented data only."""

from __future__ import annotations

import html
import importlib
import json
import pathlib
import sys
import types
from datetime import datetime

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = "vklass_under_test_absence"
_pkg = types.ModuleType(PKG)
_pkg.__path__ = [str(ROOT / "custom_components" / "vklass")]
sys.modules[PKG] = _pkg

api = importlib.import_module(f"{PKG}.api")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _fakeaio import FakeResp, FakeSession, run_tests

CHILD_A = 111111
NOW = datetime(2026, 11, 9, 10, 0)


def _form(
    absences, minimum="2026-11-09 08:00:00", maximum="2026-11-11 20:00:00"
) -> str:
    template = html.escape(json.dumps({"absences": absences}), quote=True)
    return (
        '<input name="__RequestVerificationToken" type="hidden" value="TEST-TOKEN" />'
        f'<input type="hidden" id="Notify_MinimumStartDateTime" name="Notify.MinimumStartDateTime" value="{minimum}" />'
        f'<input type="hidden" id="Notify_MaximumEndDateTime" name="Notify.MaximumEndDateTime" value="{maximum}" />'
        f'<template with.bind="{template}"></template>'
    )


def _report(start: str, end: str) -> dict:
    return {
        "id": 9,
        "studentId": CHILD_A,
        "absenceType": "VALID",
        "createdBy": "Test Teacher",
        "startDateTime": start,
        "endDateTime": end,
    }


class Fake:
    def __init__(self, gets):
        self.gets = list(gets)
        self.posts = []

    async def __call__(self, method, url, **kw):
        if method == "POST":
            self.posts.append(kw.get("data", {}))
            return FakeResp(status=200, text="")
        return FakeResp(status=200, text=self.gets.pop(0))


def _client(fake: Fake):
    client = api.VklassClient(FakeSession(), "user", "pass")
    client._request = fake
    return client


async def test_reports_absence_and_verifies_it():
    fake = Fake([_form([]), _form([_report("2026-11-09 10:00", "2026-11-09 23:59")])])
    assert await _client(fake).report_absence_today(CHILD_A, NOW) == "reported"
    data = fake.posts[0]
    assert data["__RequestVerificationToken"] == "TEST-TOKEN"
    assert data["Notify.SelectedStudentIds"] == str(CHILD_A)
    assert data["Notify.StartDate"] == "2026-11-09"
    assert data["Notify.StartTime"] == "10:00"
    assert data["Notify.EndTime"] == "23:59"
    assert data["Notify.QuickOptionDateIsNull"] == "True"


async def test_does_not_report_twice():
    fake = Fake([_form([_report("2026-11-09 07:00", "2026-11-09 23:59")])])
    assert await _client(fake).report_absence_today(CHILD_A, NOW) == "already_absent"
    assert fake.posts == []


async def test_fails_when_vklass_does_not_confirm():
    fake = Fake([_form([]), _form([])])
    try:
        await _client(fake).report_absence_today(CHILD_A, NOW)
    except api.VklassConnectionError:
        return
    raise AssertionError(
        "expected VklassConnectionError when the report is not confirmed"
    )


async def test_fails_when_the_window_for_today_is_closed():
    fake = Fake([_form([], minimum="2026-11-10 08:00:00")])
    try:
        await _client(fake).report_absence_today(CHILD_A, NOW)
    except api.VklassConnectionError:
        assert fake.posts == []
        return
    raise AssertionError("expected VklassConnectionError when today's window is closed")


if __name__ == "__main__":
    run_tests(globals())
