"""Every translation_key used in code must have a name in every language file."""

from __future__ import annotations

import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
INTEGRATION = ROOT / "custom_components" / "vklass"
LANGUAGES = ["en", "sv"]


def _keys_in_code() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for module, platform in [
        ("sensor.py", "sensor"),
        ("binary_sensor.py", "binary_sensor"),
    ]:
        text = (INTEGRATION / module).read_text()
        found[platform] = set(re.findall(r'translation_key="(\w+)"', text))
    found["calendar"] = set(
        re.findall(
            r'_attr_translation_key = "(\w+)"',
            (INTEGRATION / "calendar.py").read_text(),
        )
    )
    found["button"] = set(
        re.findall(
            r'_attr_translation_key = "(\w+)"', (INTEGRATION / "button.py").read_text()
        )
    )
    return found


def test_every_entity_key_has_a_name_in_every_language():
    keys = _keys_in_code()
    for lang in LANGUAGES:
        data = json.loads((INTEGRATION / "translations" / f"{lang}.json").read_text())
        for platform, used in keys.items():
            defined = set(data["entity"][platform])
            missing = used - defined
            assert not missing, (
                f"{lang}: missing {platform} names for {sorted(missing)}"
            )


# Names that are the same word in both languages. These are allowed on purpose.
SAME_IN_BOTH = {("sensor", "menu")}


def test_swedish_names_are_not_english_copies():
    base = INTEGRATION / "translations"
    sv = json.loads((base / "sv.json").read_text())["entity"]
    en = json.loads((base / "en.json").read_text())["entity"]
    same = {
        (platform, key)
        for platform in sv
        for key in sv[platform]
        if sv[platform][key] == en[platform][key]
        and (platform, key) not in SAME_IN_BOTH
    }
    assert not same, f"Swedish names identical to English for {sorted(same)}"


def _exception_keys_in_code() -> set[str]:
    keys: set[str] = set()
    for path in INTEGRATION.glob("*.py"):
        keys |= set(
            re.findall(
                r'translation_domain=DOMAIN,\s+translation_key="(\w+)"',
                path.read_text(),
            )
        )
    return keys


def test_every_exception_key_in_code_is_translated_in_every_language():
    base = INTEGRATION / "translations"
    entity_keys = {
        k
        for platform in json.loads((base / "en.json").read_text())["entity"].values()
        for k in platform
    }
    used = _exception_keys_in_code() - entity_keys
    for lang in LANGUAGES:
        defined = set(json.loads((base / f"{lang}.json").read_text())["exceptions"])
        assert used <= defined, f"{lang}: missing exceptions {sorted(used - defined)}"


def test_strings_json_matches_the_english_translation():
    strings = json.loads((INTEGRATION / "strings.json").read_text())
    english = json.loads((INTEGRATION / "translations" / "en.json").read_text())
    assert strings == english


def test_repairs_issue_and_service_texts_exist_in_every_language():
    base = INTEGRATION / "translations"
    for lang in LANGUAGES:
        data = json.loads((base / f"{lang}.json").read_text())
        for issue in ("session_expired", "care_schedule_unreadable"):
            assert {"title", "description"} <= set(data["issues"][issue]), lang
        service = data["services"]["set_care_day"]
        assert service["name"] and service["description"], lang
        assert {
            "student_id",
            "school_id",
            "date",
            "start",
            "end",
            "on_leave",
            "message",
        } <= set(service["fields"]), lang


if __name__ == "__main__":
    tests = [
        value for name, value in list(globals().items()) if name.startswith("test_")
    ]
    for test in tests:
        test()
        print(f"ok  {test.__name__}")
    print(f"{len(tests)} tests passed")


def test_every_entity_has_an_icon():
    """Icons live in icons.json, keyed like the entity translations."""
    icons = json.loads((INTEGRATION / "icons.json").read_text(encoding="utf-8"))[
        "entity"
    ]
    strings = json.loads((INTEGRATION / "strings.json").read_text(encoding="utf-8"))[
        "entity"
    ]
    for platform, keys in strings.items():
        for key in keys:
            assert "default" in icons[platform][key], f"{platform}.{key}"
