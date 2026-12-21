"""HTML parsing of Vklass pages with BeautifulSoup.

Elements are found by class names, ids and attributes, so whitespace and the order of
attributes do not matter. JSON that Vklass embeds inside JavaScript strings is read in
api.py with regular expressions instead: an HTML parser does not look inside scripts.

Parsing a full page takes tens of milliseconds, more on a small computer, so the API
client runs these functions in an executor, never in the event loop.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Final

from bs4 import BeautifulSoup, Tag

PARSER: Final = "html.parser"

_STUDENT_IDS_HREF: Final = re.compile(r"studentIds=(\d+)")
_STUDENT_ATTR: Final = re.compile(r"student", re.IGNORECASE)
_ACCOUNT_CHILD_FIELD: Final = re.compile(r"^Children\[\d+\]\.StudentId$")
_TERM_PROPERTY: Final = re.compile(r"^gradeOrderTerm(\d)$")


def soup(page: str) -> BeautifulSoup:
    return BeautifulSoup(page, PARSER)


def _text(element: Tag | None) -> str:
    return element.get_text(" ", strip=True) if element is not None else ""


def _attr(element: Tag, name: str) -> str | None:
    value = element.get(name)
    return value if isinstance(value, str) else None


@dataclass(slots=True)
class WelcomeCard:
    """One child's card on the welcome page. student_id is None on holidays."""

    name: str
    student_id: int | None
    caretime: str | None
    check: str | None
    food: dict[str, list[str]] = field(default_factory=dict)


def _card_student_id(card: Tag) -> int | None:
    """From the link to today's schedule, else from any attribute with "student" in its name."""
    link = card.find("a", href=_STUDENT_IDS_HREF)
    if isinstance(link, Tag):
        match = _STUDENT_IDS_HREF.search(_attr(link, "href") or "")
        if match:
            return int(match.group(1))
    for element in card.find_all(True):
        for name, value in element.attrs.items():
            if (
                _STUDENT_ATTR.search(name)
                and isinstance(value, str)
                and value.isdigit()
            ):
                return int(value)
    return None


def _card_food(card: Tag) -> dict[str, list[str]]:
    menu: dict[str, list[str]] = {}
    for day in card.select("div.vk-student-card__day"):
        food = day.select_one("div.vk-student-card__day__food")
        if food is None:
            continue
        items = [_text(li).replace("\r", "").strip() for li in food.find_all("li")]
        menu[_text(day.find("h3"))] = [item for item in items if item]
    return menu


# Elements that start a new line when HTML is turned into text
_BLOCK_TAGS: Final = (
    "p",
    "div",
    "li",
    "ul",
    "ol",
    "tr",
    "table",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "blockquote",
    "pre",
)


def html_text(fragment: str | None) -> str:
    """Plain text from an HTML fragment, such as a news article's body.

    Paragraphs and other blocks become lines, <br> a line break, and list items start with "- ".
    Runs of blank lines are kept to one.
    """
    if not fragment:
        return ""
    document = soup(fragment)
    for br in document.find_all("br"):
        br.replace_with("\n")
    for item in document.find_all("li"):
        item.insert(0, "- ")
    for block in document.find_all(_BLOCK_TAGS):
        block.insert_after("\n")
    lines = [
        " ".join(line.replace("\xa0", " ").split())
        for line in document.get_text().replace("\r\n", "\n").split("\n")
    ]
    text = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", text)


def welcome_cards(page: str) -> list[WelcomeCard]:
    """The child cards on the welcome page, in page order."""
    cards: list[WelcomeCard] = []
    for card in soup(page).select("div.vk-student-card"):
        care_link = card.select_one('a.vk-link[href="#/CareSchedule/Overview"]')
        caretime = (
            _text(care_link.select_one("span.vk-link__text")) if care_link else ""
        )
        check = card.select_one("div.vk-flex--v-align-center span.text-bold")
        cards.append(
            WelcomeCard(
                name=_text(card.select_one("h2.vk-student-card-header__text")),
                student_id=_card_student_id(card),
                caretime=caretime.replace("\u2013", "-").replace(" ", "") or None,
                # Kept as Vklass writes it, trailing space included
                check=check.get_text() if check is not None else None,
                food=_card_food(card),
            )
        )
    return cards


def referenced_student_ids(page: str) -> set[int]:
    """Student ids in links anywhere on the page, also outside the cards."""
    ids: set[int] = set()
    for link in soup(page).find_all("a", href=_STUDENT_IDS_HREF):
        match = _STUDENT_IDS_HREF.search(_attr(link, "href") or "")
        if match:
            ids.add(int(match.group(1)))
    return ids


def account_children(page: str) -> dict[int, str]:
    """Student id and full name of each child on the account settings page.

    Only these two values are read. The page also holds phone numbers and e-mail addresses.
    """
    children: dict[int, str] = {}
    for field_ in soup(page).find_all("input", attrs={"name": _ACCOUNT_CHILD_FIELD}):
        value = _attr(field_, "value") or ""
        heading = field_.find_next("span", class_="text-hard")
        if value.isdigit() and heading is not None:
            children[int(value)] = _text(heading)
    return children


def request_token(page: str) -> str | None:
    """The anti-forgery token of the page's form."""
    element = soup(page).find("input", attrs={"name": "__RequestVerificationToken"})
    return _attr(element, "value") if isinstance(element, Tag) else None


def school_ids(page: str) -> list[int]:
    """School ids from the school selector on the study overview page, the selected school first."""
    select = soup(page).find("select", id="SchoolId")
    if not isinstance(select, Tag):
        return []
    selected: list[int] = []
    others: list[int] = []
    for option in select.find_all("option"):
        value = _attr(option, "value") or ""
        if not value.isdigit():
            continue
        school_id = int(value)
        if school_id in selected or school_id in others:
            continue
        (selected if option.has_attr("selected") else others).append(school_id)
    return selected + others


def grade_terms(page: str) -> dict[int, str]:
    """Term number (1-5) to its label, from the column headers of the grades table."""
    terms: dict[int, str] = {}
    for header in soup(page).find_all(
        True, attrs={"order-by-property": _TERM_PROPERTY}
    ):
        match = _TERM_PROPERTY.match(_attr(header, "order-by-property") or "")
        if match:
            terms[int(match.group(1))] = _attr(header, "text") or ""
    return terms


def merit_cells(page: str) -> list[str]:
    """The merit value cells, one per term, from the row after "Meritvärde"."""
    document = soup(page)
    label = document.find(string=re.compile("Meritvärde"))
    if label is None:
        return []
    cells: list[str] = []
    for element in label.find_all_next(True):
        if element.get("id") == "meritRowDetail":
            break
        if "vk-flex__item--narrow" in element.get_attribute_list("class"):
            cells.append(element.get_text(strip=True))
    return cells


def bound_json(page: str, attribute: str, first_key: str) -> list[Any]:
    """JSON objects in an attribute (such as with.bind), for elements whose JSON starts with first_key.

    The parser decodes the HTML entities, so the value is plain JSON.
    """
    found: list[Any] = []
    for element in soup(page).find_all(True, attrs={attribute: True}):
        value = _attr(element, attribute) or ""
        if not value.lstrip().startswith(f'{{"{first_key}"'):
            continue
        try:
            found.append(json.loads(value))
        except ValueError:
            continue
    return found


def input_value(page: str, element_id: str) -> str | None:
    """Value of a form input, found by its id."""
    element = soup(page).find("input", id=element_id)
    return _attr(element, "value") if isinstance(element, Tag) else None


# The value of a display field is an Aurelia expression such as 'Ingen bedömning' || '-' | removeHTML
_BOUND_STRING: Final = re.compile(r"^\s*'((?:\\.|[^'\\])*)'")
_ASSESSMENT_LABEL: Final = re.compile(r"bedömning|assessment", re.IGNORECASE)


def _bound_string(expression: str) -> str | None:
    match = _BOUND_STRING.match(expression)
    if match is None:
        return None
    value = re.sub(r"\\(.)", r"\1", match.group(1)).strip()
    return value or None


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse_event_detail(page: str) -> dict[str, Any]:
    """Tags, assessment type and files from an assignment's or event's detail page.

    The page is a template that Aurelia fills in the browser. Values are in bound attributes:
    display fields in innerhtml.bind, files as JSON in files.bind.
    """
    document = soup(page)
    root = document.select_one(".vk-event-detail") or document

    tags_element = root.select_one(".text-tags")
    tags = [t.strip() for t in _text(tags_element).split(",") if t.strip()]

    assessment: str | None = None
    for display in root.select(".vk-field"):
        label = _text(display.select_one(".vk-field__label__text"))
        if not _ASSESSMENT_LABEL.search(label):
            continue
        bound = display.find(True, attrs={"innerhtml.bind": True})
        if isinstance(bound, Tag):
            value = _bound_string(_attr(bound, "innerhtml.bind") or "")
            assessment = None if value in (None, "-") else value
        break

    files: list[dict[str, Any]] = []
    for element in root.find_all(True, attrs={"files.bind": True}):
        try:
            entries = json.loads(_attr(element, "files.bind") or "")
        except ValueError:
            continue
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("isFolder"):
                continue
            url = entry.get("url")
            if not isinstance(url, str) or not url:
                continue
            files.append(
                {
                    "name": entry.get("nameWithExtension")
                    or entry.get("name")
                    or "Attachment",
                    "url": url,
                    "extension": entry.get("extension") or None,
                    "size": _int_or_none(entry.get("fileSize")),
                }
            )
    return {"tags": tags, "assessment": assessment, "files": files}
