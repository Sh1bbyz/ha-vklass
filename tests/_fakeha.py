"""Minimal offline stand-ins for the few Home Assistant and voluptuous names the platform
modules import, so diagnostics, services and button can be tested without Home Assistant.

install() does nothing when the real packages are importable.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from typing import Any


def _module(name: str, **attrs: Any) -> types.ModuleType:
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


class HomeAssistantError(Exception):
    def __init__(
        self,
        *args: Any,
        translation_domain: str | None = None,
        translation_key: str | None = None,
        translation_placeholders: dict[str, str] | None = None,
    ) -> None:
        super().__init__(*args)
        self.translation_domain = translation_domain
        self.translation_key = translation_key
        self.translation_placeholders = translation_placeholders


class Unauthorized(HomeAssistantError):
    def __init__(self, context: Any = None, **kw: Any) -> None:
        super().__init__(**kw)
        self.context = context


class _Any:
    """A base class that accepts any construction, standing in for HA base classes."""

    def __class_getitem__(cls, item: Any) -> type:
        return cls

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass


def _redact(data: dict[str, Any], to_redact: set[str]) -> dict[str, Any]:
    return {k: ("**REDACTED**" if k in to_redact else v) for k, v in data.items()}


class MemoryStore:
    """In-memory stand-in for homeassistant.helpers.storage.Store."""

    def __init__(self, hass: Any, version: int, key: str, **kw: Any) -> None:
        self.key = key
        self.data: Any = None

    async def async_load(self) -> Any:
        return self.data

    async def async_save(self, data: Any) -> None:
        self.data = data


def install() -> None:
    if "homeassistant" in sys.modules:
        return
    if importlib.util.find_spec("homeassistant") is not None:
        return
    _module("homeassistant")
    _module("homeassistant.components")
    _module("homeassistant.components.diagnostics", async_redact_data=_redact)
    _module("homeassistant.components.button", ButtonEntity=_Any)
    _module("homeassistant.components.http", HomeAssistantView=_Any, KEY_HASS="hass")
    _module(
        "homeassistant.components.http.auth",
        async_sign_path=lambda hass, path, expiration, **kw: f"{path}?authSig=test",
    )
    _module(
        "homeassistant.const",
        EntityCategory=types.SimpleNamespace(CONFIG="config", DIAGNOSTIC="diagnostic"),
    )
    _module(
        "homeassistant.config_entries",
        ConfigEntry=_Any,
        ConfigEntryState=types.SimpleNamespace(
            LOADED="loaded", NOT_LOADED="not_loaded"
        ),
    )
    _module(
        "homeassistant.core",
        CALLBACK_TYPE=_Any,
        HomeAssistant=_Any,
        ServiceCall=_Any,
        ServiceResponse=_Any,
        SupportsResponse=types.SimpleNamespace(
            NONE="none", OPTIONAL="optional", ONLY="only"
        ),
        callback=lambda f: f,
    )
    _module(
        "homeassistant.exceptions",
        HomeAssistantError=HomeAssistantError,
        Unauthorized=Unauthorized,
        ConfigEntryAuthFailed=HomeAssistantError,
    )
    _module("homeassistant.helpers")
    _module("homeassistant.helpers.entity_platform", AddEntitiesCallback=_Any)
    _module("homeassistant.helpers.storage", Store=MemoryStore)
    _module("homeassistant.helpers.device_registry", DeviceInfo=dict)
    _module(
        "homeassistant.helpers.aiohttp_client",
        async_create_clientsession=lambda hass: None,
    )
    _module(
        "homeassistant.helpers.event",
        async_call_later=lambda *a, **k: lambda: None,
        async_track_time_interval=lambda *a, **k: lambda: None,
        async_track_time_change=lambda *a, **k: lambda: None,
    )
    issues: list[tuple[str, str]] = []
    ir = _module(
        "homeassistant.helpers.issue_registry",
        IssueSeverity=types.SimpleNamespace(ERROR="error", WARNING="warning"),
        async_create_issue=lambda hass, domain, issue_id, **kw: issues.append(
            ("create", issue_id)
        ),
        async_delete_issue=lambda hass, domain, issue_id: issues.append(
            ("delete", issue_id)
        ),
        recorded=issues,
    )
    sys.modules["homeassistant.helpers"].issue_registry = ir  # type: ignore[attr-defined]
    _module(
        "homeassistant.helpers.update_coordinator",
        CoordinatorEntity=_Any,
        DataUpdateCoordinator=_Any,
        UpdateFailed=HomeAssistantError,
    )
    cv = _module(
        "homeassistant.helpers.config_validation",
        positive_int=int,
        date=str,
        string=str,
        boolean=bool,
    )
    sys.modules["homeassistant.helpers"].config_validation = cv  # type: ignore[attr-defined]

    class Schema:
        def __init__(self, schema: Any) -> None:
            self.schema = schema

    _module(
        "voluptuous",
        Schema=Schema,
        Required=lambda k: k,
        Optional=lambda k, default=None: k,
        All=lambda *validators: validators[-1],
        Coerce=lambda kind: kind,
        Range=lambda **kw: lambda v: v,
    )
