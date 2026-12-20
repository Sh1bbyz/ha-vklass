"""Internal data models."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from enum import StrEnum
from typing import Any, NotRequired, TypedDict


class AbsenceReportResult(StrEnum):
    """What happened when an absence was reported."""

    REPORTED = "reported"
    ALREADY_ABSENT = "already_absent"


# Shapes of the data the API client returns. TypedDicts, not dataclasses: the same data goes
# out unchanged as entity attributes, which Home Assistant needs as plain dicts.


class RawChild(TypedDict):
    """A child from the welcome page."""

    name: str
    id: int
    school_id: int | None
    caretime: str | None
    check: str | None
    food: dict[str, list[str]]
    # Set by the config flow when it looks up the child's schools
    school_candidates: NotRequired[list[int]]


class CalendarItem(TypedDict):
    """A calendar event as the API client returns it. Not Home Assistant's CalendarEvent."""

    title: str | None
    code: str
    start: str
    end: str | None
    event_type: int | None
    class_name: str
    category: str
    location: str | None
    cancelled: bool
    all_day: bool
    # Id from the event's detail page link, and the link itself (absolute)
    id: NotRequired[int | None]
    url: NotRequired[str | None]
    # Plain-text description. Set for everything except lessons, where the text is the room code.
    description: NotRequired[str]


class AssignmentFile(TypedDict):
    """A file or link on an assignment's page."""

    name: str
    url: str
    extension: str | None
    size: int | None
    # Set when attachment downloads are on and the file was saved
    content_type: NotRequired[str | None]
    media_content_id: NotRequired[str | None]
    # A signed link to the saved file, which opens without signing in (it expires)
    local_url: NotRequired[str | None]


class AttachmentRef(TypedDict):
    """A saved file, in the shape ai_task.generate_data's attachments field takes."""

    media_content_id: str
    media_content_type: str


class EventDetails(TypedDict):
    """What an assignment's (or event's) detail page adds to the calendar list."""

    tags: list[str]
    assessment: str | None
    files: list[AssignmentFile]


class Assignment(TypedDict):
    """An upcoming assignment: homework, a test or another task, with its details."""

    id: int | None
    title: str | None
    start: str
    all_day: bool
    tags: list[str]
    description: str
    assessment: str | None
    files: list[AssignmentFile]
    url: str | None
    # Saved files, for ai_task. Set when attachment downloads are on.
    attachments: NotRequired[list[AttachmentRef]]
    # A signed link to the assignment saved as text. Set when attachment downloads are on.
    info_url: NotRequired[str]


class NewsFile(TypedDict):
    name: str
    url: str


class NewsEventFile(TypedDict):
    """An attachment in the vklass_new_article event. Path and media id are None if not saved."""

    name: str
    url: str | None
    path: str | None
    content_type: str | None
    media_content_id: str | None


class NewsEventAttachment(TypedDict):
    media_content_id: str
    media_content_type: str


class NewsArticleEvent(TypedDict):
    """Data of the vklass_new_article event."""

    entry_id: str
    id: int | None
    title: str | None
    url: str | None
    publish_date: str | None
    author: str | None
    children: list[str]
    tags: list[str]
    text: str
    text_truncated: bool
    backfill: bool
    files: list[NewsEventFile]
    files_failed: list[str]
    attachments: list[NewsEventAttachment]


class NewsItem(TypedDict):
    id: int | None
    url: str | None
    title: str | None
    publish_date: str | None
    author: str | None
    intro: str | None
    text: str
    tags: list[str] | None
    files: list[NewsFile]
    children: list[str | None]


class Holiday(TypedDict):
    name: str | None
    start: str | None
    end: str | None
    confirm_by: str | None
    confirmed: bool


class CareDay(TypedDict):
    start: str | None
    end: str | None
    on_leave: bool
    closed: bool
    message: str | None


class CareChild(TypedDict):
    """One child's care schedule: holidays to confirm and days by ISO date."""

    holidays: list[Holiday]
    schedule: dict[str, CareDay]


class Grades(TypedDict):
    terms: list[str]
    subjects: dict[str, dict[str, str]]
    merit: dict[str, float]


class Course(TypedDict):
    subject: str | None
    active: bool
    judgement: str | None
    judgement_date: str | None
    judgement_author: str | None
    published: bool
    attendance_percent: float | None
    criteria_achieved: int | None
    criteria_total: int | None


class Courses(TypedDict):
    courses: list[Course]
    school_id: int | None


class AbsenceReport(TypedDict):
    id: int | None
    start: str
    end: str
    type: str | None
    created: str | None
    created_by: str | None


class Scoreboard(TypedDict, total=False):
    """Unread counters. Vklass may add keys, so none are required."""

    messages: int
    notifications: int


@dataclass(frozen=True, slots=True)
class NewsSummary:
    """The news sensor's value and attributes, built once per refresh."""

    count: int
    articles: list[dict[str, Any]]
    latest_text: str

    def as_attributes(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "articles": self.articles,
            "latest_text": self.latest_text,
        }


@dataclass(slots=True)
class ChildData:
    """One child: what Vklass returned, plus values derived from it.

    Raw fields are set when fetched. Derived fields are set by the summaries via apply().
    Entities only read these fields.
    """

    # From the welcome page
    id: int | None = None
    name: str = ""
    school_id: int | None = None
    caretime: str | None = None
    check: str | None = None
    food: dict[str, list[str]] = field(default_factory=dict)
    school_candidates: list[int] = field(default_factory=list)
    # Raw data from other pages
    calendar_events: list[CalendarItem] = field(default_factory=list)
    # Assignments in the next ASSIGNMENT_DAYS days, with details, as fetched
    assignment_items: list[Assignment] = field(default_factory=list)
    care_raw: CareChild | None = None
    absence_reports: list[AbsenceReport] | None = None
    # Derived from the calendar
    next_calendar_event: CalendarItem | None = None
    idrott_today: bool = False
    idrott_tomorrow: bool = False
    next_event: dict[str, Any] | None = None
    # Derived from assignment_items: those that are not past, soonest first
    assignments: list[Assignment] = field(default_factory=list)
    # Derived from the care schedule
    care_today: dict[str, Any] = field(default_factory=dict)
    care_tomorrow: dict[str, Any] = field(default_factory=dict)
    care_week: list[dict[str, Any]] = field(default_factory=list)
    care_schedule: list[dict[str, Any]] = field(default_factory=list)
    holidays: list[Holiday] = field(default_factory=list)
    pending_holidays: list[Holiday] = field(default_factory=list)
    # Derived from the menu
    menu_state: str | None = None
    menu_date: str | None = None
    menu_days: list[dict[str, Any]] = field(default_factory=list)
    # Derived from absence reports
    absences: list[AbsenceReport] | None = None
    absences_upcoming: int | None = None
    absent_now: bool | None = None
    # Grades and courses
    grade_term: str | None = None
    grades_current: dict[str, str] = field(default_factory=dict)
    grades_history: dict[str, dict[str, str]] = field(default_factory=dict)
    merit_term: str | None = None
    merit_value: float | None = None
    merit_history: dict[str, float] = field(default_factory=dict)
    courses: list[Course] = field(default_factory=list)
    courses_active: int | None = None
    courses_attendance: float | None = None

    @classmethod
    def from_api(cls, raw: Mapping[str, Any]) -> ChildData:
        """Build from a child returned by the API client."""
        return cls().apply(raw)

    def apply(self, values: Mapping[str, Any]) -> ChildData:
        """Set fields from a summary. Unknown keys are a programming error."""
        unknown = set(values) - _CHILD_FIELDS
        if unknown:
            raise KeyError(f"Unknown child fields: {sorted(unknown)}")
        for key, value in values.items():
            setattr(self, key, value)
        return self


_CHILD_FIELDS = frozenset(f.name for f in fields(ChildData))


@dataclass(slots=True)
class VklassData:
    """Everything one refresh fetches. The coordinator's `data`."""

    children: dict[str, ChildData]
    news: list[NewsItem]
    news_summary: NewsSummary
    scoreboard: Scoreboard
