"""Fixtures for tests that run in a real Home Assistant (pytest-homeassistant-custom-component).

Vklass is never called: the API client is replaced by FakeVklassClient. Invented data only.
"""

from __future__ import annotations

import sys
from collections.abc import Generator
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

# The repository root, so Home Assistant finds custom_components/vklass
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pytest_plugins = "pytest_homeassistant_custom_component"

STUDENT_A = 900001
STUDENT_B = 900002
SCHOOL = 9001


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load integrations from custom_components."""


def make_child(student_id: int, name: str) -> dict[str, Any]:
    return {
        "name": name,
        "id": student_id,
        "school_id": SCHOOL,
        "caretime": "07:30-16:00",
        "check": None,
        "food": {"Idag": ["Testsoppa"]},
    }


class FakeVklassClient:
    """Stands in for VklassClient. Counts calls so tests can check how often Vklass is asked."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.calls: list[str] = []
        # Tests may add or remove children between refreshes
        self.children: dict[str, dict[str, Any]] = {
            str(STUDENT_A): make_child(STUDENT_A, "Test Child A"),
            str(STUDENT_B): make_child(STUDENT_B, "Test Child B"),
        }
        # Calendar events by student id. Tests add assignments here.
        self.events: dict[int, list[dict[str, Any]]] = {}

    async def ensure_login(self) -> None:
        self.calls.append("login")

    async def login(self) -> None:
        self.calls.append("login")

    async def get_children(
        self, known: dict[int, str] | None = None
    ) -> dict[str, dict[str, Any]]:
        self.calls.append("children")
        return {key: dict(child) for key, child in self.children.items()}

    async def discover_school_ids(self, student_id: int) -> list[int]:
        self.calls.append("discover")
        return [SCHOOL]

    async def get_care_schedule(self) -> dict[int, dict[str, Any]]:
        self.calls.append("care")
        today = date.today().isoformat()
        day = {
            "start": "07:30",
            "end": "16:00",
            "on_leave": False,
            "closed": False,
            "message": None,
        }
        return {
            STUDENT_A: {"holidays": [], "schedule": {today: day}},
            STUDENT_B: {"holidays": [], "schedule": {}},
        }

    async def get_care_days(self, monday: date) -> dict[int, dict[str, Any]]:
        self.calls.append("care_days")
        return {}

    async def get_absences(self) -> dict[int, list[dict[str, Any]]]:
        self.calls.append("absences")
        return {}

    async def get_calendar(self, student_id: int, *args: Any) -> list[dict[str, Any]]:
        self.calls.append("calendar")
        return [dict(e) for e in self.events.get(student_id, [])]

    async def get_event_details(self, url: str) -> dict[str, Any]:
        self.calls.append("event_details")
        return {
            "tags": ["Prov", "Testämne"],
            "assessment": "Skriftligt",
            "files": [
                {
                    "name": "Test.pdf",
                    "url": "https://files.vklass.se/test.pdf",
                    "extension": ".pdf",
                    "size": 100,
                }
            ],
        }

    async def get_grades(self, student_id: int, school_id: int) -> dict[str, Any]:
        self.calls.append("grades")
        return {"terms": [], "subjects": {}, "merit": {}}

    async def get_courses(self, student_id: int, school_id: int) -> dict[str, Any]:
        self.calls.append("courses")
        return {"courses": []}

    async def get_scoreboard(self, *, retry: bool = True) -> dict[str, Any]:
        self.calls.append("scoreboard")
        return {"messages": 2, "notifications": 0}

    async def set_care_day(self, *args: Any) -> None:
        self.calls.append("set_care_day")

    async def get_news(self, days: int = 3) -> list[dict[str, Any]]:
        self.calls.append("news")
        return []


@pytest.fixture
def fake_client() -> Generator[FakeVklassClient]:
    client = FakeVklassClient()
    with patch(
        "custom_components.vklass.coordinator.client_for_data",
        return_value=client,
    ):
        yield client
