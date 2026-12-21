"""HTML parsing is keyed on class names and attributes, not on whitespace or attribute order."""

from __future__ import annotations

import asyncio
import importlib
import pathlib
import sys
import types
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = "vklass_under_test"
if PKG not in sys.modules:
    _pkg = types.ModuleType(PKG)
    _pkg.__path__ = [str(ROOT / "custom_components" / "vklass")]
    sys.modules[PKG] = _pkg
api = importlib.import_module(f"{PKG}.api")
pages = importlib.import_module(f"{PKG}.pages")

HOLIDAY_PAGE = (
    (pathlib.Path(__file__).parent / "fixtures_welcome_holiday.html")
    .read_bytes()
    .decode("utf-8")
)

CARD = """<div class="vk-student-card"><div class="vk-student-card-header">
<h2 class="vk-student-card-header__text">Alex</h2></div>
<a class="vk-link" href="#/Calendar/Schedule?date=2026-12-01&amp;studentIds=111111">Schema</a>
<a class="vk-link" href="#/CareSchedule/Overview"><span class="vk-link__text">07:30 &#x2013; 16:00</span></a>
<div class="vk-flex vk-flex--v-align-center"><span class="text-bold">Närvarande </span></div>
<div class="vk-student-card__day" data-day="1"><h3>Måndag</h3>
<div class="vk-student-card__day__food"><ul><li>Soppa</li><li>Sallad</li></ul></div></div>
</div>"""


def _reformatted(page: str) -> str:
    """The same markup on one line, with other attribute order and extra spaces."""
    page = " ".join(page.split())
    return page.replace(
        '<div class="vk-flex vk-flex--v-align-center">',
        '<div   data-x="1" class="vk-flex--v-align-center vk-flex" >',
    )


def test_card_fields() -> None:
    (card,) = pages.welcome_cards(CARD)
    assert card.name == "Alex"
    assert card.student_id == 111111
    assert card.caretime == "07:30-16:00"
    assert card.check == "Närvarande "
    assert card.food == {"Måndag": ["Soppa", "Sallad"]}


def test_card_survives_formatting_changes() -> None:
    assert pages.welcome_cards(_reformatted(CARD)) == pages.welcome_cards(CARD)


def test_holiday_fixture_survives_formatting_changes() -> None:
    original = pages.welcome_cards(HOLIDAY_PAGE)
    assert len(original) == 3
    assert all(card.student_id is None for card in original)
    assert pages.welcome_cards(_reformatted(HOLIDAY_PAGE)) == original


def test_card_id_from_data_attribute() -> None:
    page = '<div class="vk-student-card"><h2 class="vk-student-card-header__text">Kim</h2><div data-student-id="222222"></div></div>'
    assert pages.welcome_cards(page)[0].student_id == 222222


def test_account_children_reads_only_ids_and_names() -> None:
    page = """<section class="content-padding">
    <input type="hidden" value="333333" name="Children[0].StudentId">
    <h2><span class="text-hard">Alex Testsson</span></h2>
    <input name="Phone" value="0000">
    </section>"""
    assert pages.account_children(page) == {333333: "Alex Testsson"}


def test_token_and_input_value_ignore_attribute_order() -> None:
    page = '<form><input value="tok" type="hidden" name="__RequestVerificationToken"><input value="2026-01-01" id="Notify_MinimumStartDateTime" type="hidden"></form>'
    assert pages.request_token(page) == "tok"
    assert pages.input_value(page, "Notify_MinimumStartDateTime") == "2026-01-01"
    assert pages.request_token("<p></p>") is None


def test_school_ids_selected_first() -> None:
    page = '<select class="x" id="SchoolId"><option value="">-</option><option value="5">A</option><option selected value="7">B</option><option value="5">A</option></select>'
    assert pages.school_ids(page) == [7, 5]
    assert pages.school_ids("<p></p>") == []


def test_bound_json_decodes_entities() -> None:
    page = '<div with.bind="{&quot;absences&quot;: []}"></div><div with.bind="{&quot;other&quot;: 1}"></div>'
    assert pages.bound_json(page, "with.bind", "absences") == [{"absences": []}]


def test_client_parses_in_the_given_executor() -> None:
    calls: list[str] = []

    async def executor(func: Any, *args: Any) -> Any:
        calls.append(func.__name__)
        return func(*args)

    async def run() -> None:
        client = api.VklassClient(object(), "u", "p", executor=executor)  # type: ignore[arg-type]
        assert await client._in_executor(pages.request_token, "<p></p>") is None

    asyncio.run(run())
    assert calls == ["request_token"]


def test_html_text_keeps_paragraphs_and_lists() -> None:
    fragment = (
        "<p>Hej</p><p>Mötet&nbsp;är <b>imorgon</b>.<br>Ta med:</p>"
        "<ul><li>Penna</li><li>Bok</li></ul>\r\n<p></p><p></p><p>Mvh</p>"
    )
    assert pages.html_text(fragment) == (
        "Hej\nMötet är imorgon.\nTa med:\n- Penna\n- Bok\n\nMvh"
    )
    assert pages.html_text(None) == ""
    assert pages.html_text("Plain\r\ntext") == "Plain\ntext"
