"""Offline tests for assignments: descriptions, detail pages and the assignment summary.

The detail page below has the same structure as a real Vklass assignment page,
but every name, id, date and text is invented.
"""

from __future__ import annotations

import html
import importlib
import json
import pathlib
import sys
import types
from datetime import datetime

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = "vklass_under_test_assignments"
_pkg = types.ModuleType(PKG)
_pkg.__path__ = [str(ROOT / "custom_components" / "vklass")]
sys.modules[PKG] = _pkg

api = importlib.import_module(f"{PKG}.api")
pages = importlib.import_module(f"{PKG}.pages")
summaries = importlib.import_module(f"{PKG}.summaries")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _fakeaio import FakeResp, FakeSession

CHILD = 111111

FILES = [
    {
        "iconName": "description",
        "name": "Test sheet",
        "nameWithExtension": "Test sheet.pdf",
        "fileName": "00000000-0000-0000-0000-000000000001.pdf",
        "extension": ".pdf",
        "accessToken": None,
        "url": "https://files.vklass.se/00000000-0000-0000-0000-000000000001.pdf",
        "fileSize": 12345,
        "isFolder": False,
    },
    {"name": "A folder", "url": "https://files.vklass.se/folder", "isFolder": True},
    {"name": "No link"},
]


def _detail_page(assessment: str = "Ingen bedömning", files=FILES) -> str:
    files_attr = html.escape(json.dumps(files), quote=True)
    return f"""
<div aurelia-app="main"><div id="x"><div class="razor-load-area"><div class="render-body">
<div class="vk-event-detail" id="d">
  <section class="content-padding"><div class="content-container">
    <header>
      <div class="text-tags">Läxa, Testämne</div>
      <h1 class="margin-bottom-xs">Läxa i Testämne</h1>
    </header>
    <div class="vk-field vk-display-string vk-display">
      <span class="vk-field__label"><span class="vk-field__label__text" aria-hidden="true">När</span>
      <span class="sr-only">När.</span></span>
      <div class="vk-field__value"><div class="inline keep-newlines"
        innerhtml.bind="'1 december 08:00' || '-' | removeHTML | linkify"></div></div>
    </div>
    <div class="vk-field vk-display-string vk-display">
      <span class="vk-field__label"><span class="vk-field__label__text" aria-hidden="true">Bedömningstyp</span>
      <span class="sr-only">Bedömningstyp.</span></span>
      <div class="vk-field__value"><div class="inline keep-newlines"
        innerhtml.bind="'{assessment}' || '-' | removeHTML | linkify"></div></div>
    </div>
    <vkau-files-in-flat-list class="vk-field-spacer" hide-label.bind="false"
      files.bind="{files_attr}"></vkau-files-in-flat-list>
  </div></section>
</div></div></div></div></div>
"""


def test_html_to_text_keeps_lines_and_lists():
    text = api.html_to_text(
        "<p>Läs <strong>sidan 12</strong>.</p><ul><li>Ord ett</li><li>Ord&nbsp;två</li></ul><p>Klart<br>Slut</p>"
    )
    assert text == "Läs sidan 12.\n- Ord ett\n- Ord två\nKlart\nSlut"


def test_html_to_text_empty():
    assert api.html_to_text(None) == ""
    assert api.html_to_text("") == ""


def test_detail_page_tags_assessment_and_files():
    details = pages.parse_event_detail(_detail_page())
    assert details["tags"] == ["Läxa", "Testämne"]
    assert details["assessment"] == "Ingen bedömning"
    assert details["files"] == [
        {
            "name": "Test sheet.pdf",
            "url": "https://files.vklass.se/00000000-0000-0000-0000-000000000001.pdf",
            "extension": ".pdf",
            "size": 12345,
        }
    ]


def test_detail_page_dash_means_no_assessment_and_no_files():
    details = pages.parse_event_detail(_detail_page(assessment="", files=[]))
    assert details["assessment"] is None
    assert details["files"] == []


def test_detail_page_without_the_expected_markup_gives_empty_details():
    assert pages.parse_event_detail("<html><body>Changed page</body></html>") == {
        "tags": [],
        "assessment": None,
        "files": [],
    }


async def test_calendar_adds_id_url_and_description_but_not_for_lessons():
    client = api.VklassClient(FakeSession(), "user", "pass")
    payload = [
        {
            "title": "Läxa i Testämne",
            "start": "2026-12-01 08:00",
            "end": None,
            "allDay": True,
            "text": "<p>Läs kapitel 3</p>",
            "detailUrl": "/Calendar/Assignment/4000001",
            "eventType": 2,
            "className": "vk-cl-event-assignment",
            "cancelled": False,
        },
        {
            "title": "Testämne",
            "start": "2026-12-01 09:00",
            "end": "2026-12-01 10:00",
            "allDay": False,
            "text": "<i>TA</i>",
            "detailUrl": "/Calendar/Lecture/5000001",
            "eventType": 1,
            "className": "vk-cl-event-lecture",
            "cancelled": False,
        },
    ]

    async def fake(method, url, **kw):
        return FakeResp(status=200, text=json.dumps(payload))

    client._request = fake
    events = await client.get_calendar(CHILD)
    assignment, lesson = events
    assert assignment["id"] == 4000001
    assert (
        assignment["url"] == "https://custodian.vklass.se/Calendar/Assignment/4000001"
    )
    assert assignment["description"] == "Läs kapitel 3"
    assert lesson["description"] == ""
    assert lesson["code"] == "TA"


async def test_event_details_only_fetches_vklass_pages():
    client = api.VklassClient(FakeSession(), "user", "pass")
    called: list[str] = []

    async def fake(method, url, **kw):
        called.append(url)
        return FakeResp(status=200, text=_detail_page())

    client._request = fake

    async def run_now(func, *args):
        return func(*args)

    client._in_executor = run_now
    details = await client.get_event_details(
        "https://custodian.vklass.se/Calendar/Assignment/4000001"
    )
    assert details["files"][0]["name"] == "Test sheet.pdf"
    try:
        await client.get_event_details("https://example.invalid/Calendar/Assignment/1")
    except api.VklassConnectionError:
        pass
    else:
        raise AssertionError("a link outside Vklass must not be fetched")
    assert called == ["https://custodian.vklass.se/Calendar/Assignment/4000001"]


def _event(event_id, start, **extra):
    return {
        "title": f"Uppgift {event_id}",
        "code": "",
        "start": start,
        "end": None,
        "event_type": 2,
        "class_name": "vk-cl-event-assignment",
        "category": "assignment",
        "location": None,
        "cancelled": False,
        "all_day": True,
        "id": event_id,
        "url": f"https://custodian.vklass.se/Calendar/Assignment/{event_id}",
        "description": "Text",
        **extra,
    }


def test_build_assignments_merges_details_dedupes_and_sorts():
    lesson = {**_event(9, "2026-12-01T08:00:00"), "category": "lecture"}
    events = [
        _event(2, "2026-12-03T08:00:00"),
        _event(1, "2026-12-02T08:00:00"),
        _event(2, "2026-12-03T08:00:00"),
        _event(3, "2026-12-04T08:00:00", cancelled=True),
        lesson,
    ]
    details = {1: {"tags": ["Prov"], "assessment": "Skriftligt", "files": []}}
    items = summaries.build_assignments(events, details)
    assert [a["id"] for a in items] == [1, 2]
    assert items[0]["tags"] == ["Prov"]
    assert items[0]["assessment"] == "Skriftligt"
    assert items[1]["tags"] == [] and items[1]["assessment"] is None


def test_build_assignments_cuts_long_descriptions():
    items = summaries.build_assignments(
        [_event(1, "2026-12-02T08:00:00", description="x" * 5000)], {}
    )
    assert len(items[0]["description"]) <= summaries.ASSIGNMENT_TEXT_MAX + 1


def test_summarize_assignments_drops_past_ones():
    items = summaries.build_assignments(
        [_event(1, "2026-11-30T08:00:00"), _event(2, "2026-12-01T13:00:00")], {}
    )
    now = datetime(2026, 12, 1, 15, 0)
    assert [
        a["id"] for a in summaries.summarize_assignments(items, now)["assignments"]
    ] == [2]
