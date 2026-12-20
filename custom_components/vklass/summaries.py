"""Pure summary helpers.

No Home Assistant imports here, so these functions can be tested without Home Assistant.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from typing import Any, Final, cast

from .const import (
    ASSIGNMENT_TEXT_MAX,
    IDROTT_CATEGORY,
    LESSON_CATEGORIES,
    LESSON_START_RECALC_DELAY,
    PRESENCE_AFTERNOON_END,
    PRESENCE_AFTERNOON_START,
    PRESENCE_END,
    PRESENCE_START,
    SESSION_SEPARATOR,
)
from .models import (
    AbsenceReport,
    Assignment,
    CalendarItem,
    CareChild,
    CareDay,
    ChildData,
    Course,
    Courses,
    EventDetails,
    Grades,
    Holiday,
    NewsItem,
    NewsSummary,
)


def _span(event: CalendarItem) -> tuple[datetime, datetime]:
    start = datetime.fromisoformat(event["start"])
    raw_end = event.get("end")
    end = datetime.fromisoformat(raw_end) if raw_end else start + timedelta(hours=1)
    return start, end


def _lesson_block(
    lessons: Sequence[CalendarItem], now: datetime
) -> dict[str, Any] | None:
    """The next lesson, plus every lesson that overlaps it. Titles are joined with SESSION_SEPARATOR."""
    upcoming = [(event, *_span(event)) for event in lessons if _span(event)[1] > now]
    if not upcoming:
        return None

    first, first_start, first_end = min(upcoming, key=lambda item: item[1])
    group = sorted(
        (item for item in upcoming if item[1] < first_end and item[2] > first_start),
        key=lambda item: item[1],
    )
    return {
        "title": SESSION_SEPARATOR.join(
            f"{begins:%H:%M} {e.get('title') or e.get('code') or ''}".strip()
            for e, begins, _ in group
        ),
        "start": first_start.isoformat(),
        "end": first_end.isoformat(),
        "location": first.get("location"),
        "conflict": len(group) > 1,
        "events": [
            {
                "title": e.get("title"),
                "start": s.isoformat(),
                "end": en.isoformat(),
                "location": e.get("location"),
            }
            for e, s, en in group
        ],
    }


def build_assignments(
    events: Sequence[CalendarItem], details: Mapping[int, EventDetails]
) -> list[Assignment]:
    """Assignments from calendar events, with details from their pages where fetched.

    Cancelled assignments are left out. The same assignment in two fetched windows is kept once.
    """
    seen: set[int] = set()
    items: list[Assignment] = []
    for event in events:
        if event.get("category") != "assignment" or event.get("cancelled"):
            continue
        event_id = event.get("id")
        if event_id is not None:
            if event_id in seen:
                continue
            seen.add(event_id)
        extra = details.get(event_id) if event_id is not None else None
        description = event.get("description") or ""
        if len(description) > ASSIGNMENT_TEXT_MAX:
            description = description[:ASSIGNMENT_TEXT_MAX].rstrip() + "…"
        items.append(
            {
                "id": event_id,
                "title": event.get("title"),
                "start": event["start"],
                "all_day": bool(event.get("all_day")),
                "tags": list(extra["tags"]) if extra else [],
                "description": description,
                "assessment": extra["assessment"] if extra else None,
                "files": list(extra["files"]) if extra else [],
                "url": event.get("url"),
            }
        )
    items.sort(key=lambda a: a["start"])
    return items


def summarize_assignments(items: Sequence[Assignment], now: datetime) -> dict[str, Any]:
    """Assignments due today or later, soonest first."""
    today = now.date()
    return {
        "assignments": [
            a for a in items if datetime.fromisoformat(a["start"]).date() >= today
        ]
    }


def summarize_calendar(events: Sequence[CalendarItem], now: datetime) -> dict[str, Any]:
    """Idrott today/tomorrow (idrott lessons only) and the next lesson block.

    Lessons are categories in LESSON_CATEGORIES, which includes calendar events (type 4).
    Idrott is a lecture with the idrott code, so a type 4 event never counts as idrott.
    """
    today = now.date()
    tomorrow = today + timedelta(days=1)
    lessons = [
        e
        for e in events
        if e.get("category") in LESSON_CATEGORIES and not e.get("cancelled")
    ]

    idrott_today = False
    idrott_tomorrow = False
    for event in events:
        if event.get("category") != IDROTT_CATEGORY or event.get("cancelled"):
            continue
        if not is_idrott(event):
            continue
        day = _span(event)[0].date()
        idrott_today = idrott_today or day == today
        idrott_tomorrow = idrott_tomorrow or day == tomorrow

    return {
        "idrott_today": idrott_today,
        "idrott_tomorrow": idrott_tomorrow,
        "next_event": _lesson_block(lessons, now),
    }


def _care_state(entry: CareDay | None) -> dict[str, Any]:
    """Turn one care schedule day into a state string plus details."""
    if entry is None:
        return {"state": "Unknown"}
    if entry["closed"]:
        state = "Closed"
    elif entry["on_leave"]:
        state = "On leave"
    elif entry["start"] and entry["end"]:
        state = f"{entry['start']}-{entry['end']}"
    else:
        state = "Not scheduled"
    return {
        "state": state,
        "start": entry["start"],
        "end": entry["end"],
        "on_leave": entry["on_leave"],
        "closed": entry["closed"],
        "message": entry["message"],
    }


WEEKDAY_NAMES: Final = ["måndag", "tisdag", "onsdag", "torsdag", "fredag"]


WEEKEND_START: Final = 5  # Saturday


def shown_week_monday(today: date) -> date:
    """Monday of the week shown. From Saturday on, that is the coming week."""
    monday = today - timedelta(days=today.weekday())
    if today.weekday() >= WEEKEND_START:
        monday += timedelta(days=7)
    return monday


def current_week(schedule: Mapping[str, CareDay], today: date) -> list[dict[str, Any]]:
    """Monday to Friday of the week shown.

    The school week ends on Friday. From Saturday on, the week shown is the coming one,
    so the family can prepare for it.
    """
    monday = shown_week_monday(today)
    week = []
    for offset, weekday in enumerate(WEEKDAY_NAMES):
        day = monday + timedelta(days=offset)
        week.append(
            {
                "date": day.isoformat(),
                "weekday": weekday,
                **_care_state(schedule.get(day.isoformat())),
            }
        )
    return week


def summarize_care(care: CareChild | None, today: date) -> dict[str, Any]:
    """Derive today/tomorrow care times and pending holiday confirmations."""
    schedule: Mapping[str, CareDay] = care["schedule"] if care else {}
    tomorrow = today + timedelta(days=1)
    holidays: list[Holiday] = care["holidays"] if care else []

    return {
        "care_today": _care_state(schedule.get(today.isoformat())),
        "care_tomorrow": _care_state(schedule.get(tomorrow.isoformat())),
        "care_week": current_week(schedule, today),
        "care_schedule": [
            {"date": day, **_care_state(entry)}
            for day, entry in sorted(schedule.items())
        ],
        "holidays": holidays,
        "pending_holidays": [h for h in holidays if not h["confirmed"]],
    }


def summarize_grades(grades: Grades | None) -> dict[str, Any]:
    """Pick the latest term with real grades. Grades in parentheses are from an earlier term.

    None means the grades could not be read.
    """
    terms: list[str] = grades["terms"] if grades else []
    subjects: dict[str, dict[str, str]] = grades["subjects"] if grades else {}
    merit: dict[str, float] = grades["merit"] if grades else {}

    latest = None
    for term in terms:
        if any(
            not values[term].startswith("(")
            for values in subjects.values()
            if term in values
        ):
            latest = term

    current = (
        {
            subject: values[latest]
            for subject, values in subjects.items()
            if latest in values and not values[latest].startswith("(")
        }
        if latest
        else {}
    )

    merit_term = next((t for t in reversed(terms) if t in merit), None)
    return {
        "grade_term": latest,
        "grades_current": current,
        "grades_history": subjects,
        "merit_term": merit_term,
        "merit_value": merit[merit_term] if merit_term else None,
        "merit_history": merit,
    }


def summarize_courses(courses: Courses | None) -> dict[str, Any]:
    """Count active courses and average attendance. None or no courses means no data, not zero."""
    items: list[Course] = courses["courses"] if courses else []
    if not items:
        return {"courses": [], "courses_active": None, "courses_attendance": None}

    active = [c for c in items if c["active"]]
    percents = [
        c["attendance_percent"] for c in active if c["attendance_percent"] is not None
    ]
    average = round(sum(percents) / len(percents), 1) if percents else None
    return {
        "courses": items,
        "courses_active": len(active),
        "courses_attendance": average,
    }


def summarize_absences(
    absences: Mapping[int, Sequence[AbsenceReport]] | None,
    student_id: int | None,
    now: datetime,
) -> dict[str, Any]:
    """Absence reports for one child. None means the page could not be read, not "no absences"."""
    if absences is None:
        return {"absences": None, "absences_upcoming": None, "absent_now": None}

    items = sorted(
        absences.get(student_id, []) if student_id is not None else [],
        key=lambda a: a["start"],
        reverse=True,
    )
    upcoming = [a for a in items if datetime.fromisoformat(a["end"]) >= now]
    absent_now = any(
        datetime.fromisoformat(a["start"]) <= now <= datetime.fromisoformat(a["end"])
        for a in items
    )
    return {
        "absences": items[:20],
        "absences_upcoming": len(upcoming),
        "absent_now": absent_now,
    }


def is_multiday_all_day(event: CalendarItem) -> bool:
    """True for all-day events that span more than one day, such as a whole term or a plan."""
    raw_end = event.get("end")
    if not event.get("all_day") or not raw_end:
        return False
    start = datetime.fromisoformat(event["start"])
    end = datetime.fromisoformat(raw_end)
    return end - start > timedelta(days=1)


def _has_care(child: ChildData) -> bool:
    return bool(child.care_schedule or child.caretime or child.check)


# Entities that only make sense for some children. Everything else is enabled.
def _has_grades(child: ChildData) -> bool:
    return child.grade_term is not None or child.merit_value is not None


def _has_courses(child: ChildData) -> bool:
    return bool(child.courses) or child.courses_active is not None


ENTITY_RELEVANCE: Final[dict[str, Callable[[ChildData], bool]]] = {
    "care_tomorrow": _has_care,
    "care_time": _has_care,
    "attendance": _has_care,
    "merit_value": _has_grades,
    "current_grades": _has_grades,
    "courses_active": _has_courses,
    "course_attendance": _has_courses,
    "report_absence": lambda child: False,
}


def entity_enabled_by_default(child: ChildData, key: str) -> bool:
    """Whether an entity is enabled when it is first registered.

    Only applies to new entities. Users can enable any entity later in Home Assistant.
    """
    rule = ENTITY_RELEVANCE.get(key)
    return True if rule is None else rule(child)


_WEEKDAYS = {
    "måndag": 0,
    "tisdag": 1,
    "onsdag": 2,
    "torsdag": 3,
    "fredag": 4,
    "lördag": 5,
    "söndag": 6,
}


def _label_date(label: str, today: date) -> date | None:
    """The date a menu label refers to: Idag, Imorgon, or the next occurrence of a weekday."""
    text = label.strip().lower()
    if text == "idag":
        return today
    if text == "imorgon":
        return today + timedelta(days=1)
    if text in _WEEKDAYS:
        return today + timedelta(days=(_WEEKDAYS[text] - today.weekday()) % 7)
    return None


MENU_SWITCH_TIME: Final = time(15, 0)


def summarize_menu(food: dict[str, list[str]], now: datetime) -> dict[str, Any]:
    """The lunch to show, every day as an attribute.

    Until MENU_SWITCH_TIME the state is today's lunch. From then on it is the next day that has a menu.
    """
    today = now.date()
    days: list[dict[str, Any]] = [
        {"date": day.isoformat() if day else None, "label": label, "items": items}
        for label, items in food.items()
        for day in [_label_date(label, today)]
    ]
    days.sort(key=lambda d: d["date"] or "9999-12-31")

    first_day = today if now.time() < MENU_SWITCH_TIME else today + timedelta(days=1)
    shown = next(
        (
            d
            for d in days
            if d["date"] and d["items"] and date.fromisoformat(d["date"]) >= first_day
        ),
        None,
    )
    return {
        "menu_state": " / ".join(shown["items"]) if shown else None,
        "menu_date": shown["date"] if shown else None,
        "menu_days": days,
    }


def is_presence_window(now: datetime) -> bool:
    """True on weekdays from PRESENCE_START to PRESENCE_END, and from PRESENCE_AFTERNOON_START to
    PRESENCE_AFTERNOON_END. Attendance and care times are refreshed often in these windows."""
    if now.weekday() >= 5:
        return False
    current = now.time()
    return (PRESENCE_START <= current < PRESENCE_END) or (
        PRESENCE_AFTERNOON_START <= current < PRESENCE_AFTERNOON_END
    )


def next_lesson_boundary(
    children: dict[str, ChildData], now: datetime
) -> datetime | None:
    """The next moment to recalculate: 10 minutes after a lesson starts, or just after it ends.

    Across all children. None if there is no such moment left in the calendar window.
    """
    moments = []
    for child in children.values():
        for event in child.calendar_events or []:
            if event.get("category") not in LESSON_CATEGORIES or event.get("cancelled"):
                continue
            start, end = _span(event)
            for trigger in (
                start + LESSON_START_RECALC_DELAY,
                end + timedelta(seconds=1),
            ):
                if trigger > now:
                    moments.append(trigger)
    return min(moments, default=None)


NEWS_ARTICLE_LIMIT: Final = 10
NEWS_INTRO_LIMIT: Final = 200
NEWS_LATEST_TEXT_LIMIT: Final = 4000


def summarize_news(news: Sequence[NewsItem]) -> NewsSummary:
    """Value and attributes for the news sensor.

    `articles` lists the 10 newest articles with a short intro and no body text. `latest_text` is the body
    of the newest article, capped, so an automation can read it and propose calendar events.
    """
    newest_first = sorted(news, key=lambda a: a.get("publish_date") or "", reverse=True)
    articles = []
    for article in newest_first[:NEWS_ARTICLE_LIMIT]:
        entry: dict[str, Any] = {
            k: v for k, v in cast(Mapping[str, Any], article).items() if k != "text"
        }
        intro = article.get("intro") or ""
        if len(intro) > NEWS_INTRO_LIMIT:
            entry["intro"] = intro[:NEWS_INTRO_LIMIT] + "\u2026"
        articles.append(entry)
    latest_text = (newest_first[0].get("text") or "") if newest_first else ""
    if len(latest_text) > NEWS_LATEST_TEXT_LIMIT:
        latest_text = latest_text[:NEWS_LATEST_TEXT_LIMIT] + "\u2026"
    return NewsSummary(count=len(news), articles=articles, latest_text=latest_text)


IDROTT_PATTERN: Final = re.compile(r"\bidh\b|idrott|gympa|\bidr\b")


def is_idrott(event: CalendarItem) -> bool:
    """An idrott lesson: code IDH, or a title that says idrott, gympa or idr. Vklass uses short codes like IDH."""
    text = f"{event.get('title') or ''} {event.get('code') or ''}".lower()
    return bool(IDROTT_PATTERN.search(text))


def next_calendar_event(
    events: Sequence[CalendarItem],
    now: datetime,
    allowed_categories: set[str],
    hide_multiday_all_day: bool,
) -> CalendarItem | None:
    """The earliest event that has not ended yet, among the ones the user allows."""
    best: CalendarItem | None = None
    for raw in events:
        if raw["category"] not in allowed_categories or raw["cancelled"]:
            continue
        if hide_multiday_all_day and is_multiday_all_day(raw):
            continue
        end = datetime.fromisoformat(raw.get("end") or raw["start"])
        if end >= now and (best is None or raw["start"] < best["start"]):
            best = raw
    return best


def care_today(children: dict[str, ChildData], today: date) -> bool | None:
    """Whether any child has care today. None when no care schedule is known at all."""
    known = False
    for child in children.values():
        schedule = child.care_raw["schedule"] if child.care_raw else {}
        if not schedule:
            continue
        known = True
        entry = schedule.get(today.isoformat())
        if (
            entry
            and entry["start"]
            and entry["end"]
            and not entry["on_leave"]
            and not entry["closed"]
        ):
            return True
    return False if known else None
