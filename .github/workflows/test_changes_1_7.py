"""Tests for the seven changes from the review document. Invented data only."""

from __future__ import annotations

import importlib
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
INTEGRATION = ROOT / "custom_components" / "vklass"
PKG = "vklass_under_test_changes"
_pkg = types.ModuleType(PKG)
_pkg.__path__ = [str(INTEGRATION)]
sys.modules[PKG] = _pkg

api = importlib.import_module(f"{PKG}.api")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _fakeaio import FakeResp, FakeSession, run_tests


# ── Change 1: strip credentials ──────────────────────────────────────────────
def test_config_flow_strips_whitespace_from_password():
    source = (INTEGRATION / "config_flow.py").read_text()
    # password.strip() must appear before it is stored or validated
    assert "user_input[DATA_PASSWORD].strip()" in source


def test_reauth_confirm_strips_password():
    source = (INTEGRATION / "config_flow.py").read_text()
    assert (
        source.count(".strip()") >= 4
    )  # username, password, cookie x2, reauth password


# ── Change 2: User-Agent ─────────────────────────────────────────────────────
async def test_client_sends_user_agent_header():
    session = FakeSession(lambda method, url, **kw: FakeResp(200, "ok"))
    client = api.VklassClient(session, "u", "p")
    await client._fetch_raw("GET", "https://example.invalid/")
    assert "Mozilla" in session.calls[0]["headers"]["User-Agent"]


def test_user_agent_constant_exists():
    assert (
        hasattr(api, "USER_AGENT")
        or "USER_AGENT" in (INTEGRATION / "const.py").read_text()
    )


# ── Change 3: catch-all parse guards ─────────────────────────────────────────
def test_broken_care_schedule_raises_connection_error():
    # Valid marker but broken JSON payload
    page = (
        "requirejs(['common/core/aurelia-enhancer'], (enhancer) => { "
        "enhancer.enhanceServerHtml('careschedule-overview', 'common/views/careschedule/careschedule-overview', "
        "'{{{broken', 'careScheduleOverviewClientModel', '', null) });"
    )
    try:
        api.parse_care_schedule(page)
    except api.VklassConnectionError:
        return
    raise AssertionError("expected VklassConnectionError for broken JSON")


def test_broken_grades_raises_connection_error():
    page = (
        "<script>enhanceServerHtml('results-gradeselementaryschool', '', "
        "'{{{broken', '', '', null)</script>"
    )
    try:
        api.parse_grades(page)
    except api.VklassConnectionError:
        return
    raise AssertionError("expected VklassConnectionError for broken JSON")


def test_broken_courses_raises_connection_error():
    page = (
        "<script>enhanceServerHtml('studyoverview-courses', '', "
        "'{{{broken', '', '', null)</script>"
    )
    try:
        api.parse_courses(page)
    except api.VklassConnectionError:
        return
    raise AssertionError("expected VklassConnectionError for broken JSON")


def test_broken_absences_raises_connection_error():
    import html

    garbage = html.escape("{{{broken", quote=True)
    page = f'<template with.bind="{garbage}"></template>'
    try:
        api.parse_absences(page)
    except api.VklassConnectionError:
        return
    raise AssertionError("expected VklassConnectionError for broken JSON")


# ── Change 4: fetch timing logged ────────────────────────────────────────────
def test_fetch_timing_logged_at_debug():
    source = (INTEGRATION / "coordinator.py").read_text()
    assert "time.monotonic()" in source
    assert "Vklass refresh completed in" in source
    assert "_elapsed > 60" in source


# ── Change 5: per-child entities are added and removed as children come and go ──
def test_all_platforms_use_async_add_child_entities():
    # Entities are removed by Home Assistant with the child's device, not by the integration
    assert "async_remove()" not in (INTEGRATION / "entity.py").read_text()
    for fname in ["sensor.py", "binary_sensor.py", "button.py", "calendar.py"]:
        src = (INTEGRATION / fname).read_text()
        assert "async_add_child_entities" in src, f"{fname} missing call"


# ── Change 6: news sensor caps intros and count ───────────────────────────────
def test_news_sensor_caps_intro_and_article_count():
    summaries = importlib.import_module(f"{PKG}.summaries")
    news = [
        {"publish_date": f"2026-01-{day:02d}", "intro": "x" * 500, "text": "body"}
        for day in range(1, 13)
    ]
    attrs = summaries.summarize_news(news).as_attributes()
    assert attrs["count"] == 12
    assert len(attrs["articles"]) == summaries.NEWS_ARTICLE_LIMIT == 10
    assert len(attrs["articles"][0]["intro"]) == summaries.NEWS_INTRO_LIMIT + 1


# ── Change 7: migration stub ─────────────────────────────────────────────────
def test_async_migrate_entry_exists():
    source = (INTEGRATION / "__init__.py").read_text()
    assert "async_migrate_entry" in source
    assert "return True" in source


if __name__ == "__main__":
    run_tests(globals())
