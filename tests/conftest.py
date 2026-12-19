"""Shared fixtures for the offline tests."""

from __future__ import annotations

import sys
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def reset_login_pacing() -> Iterator[None]:
    """Sign-in pacing is kept for the whole run, so each test starts without it."""
    for module in list(sys.modules.values()):
        for name in ("_LOGIN_PACING", "_LAST_GOOD_LOGIN"):
            state = getattr(module, name, None)
            if isinstance(state, dict) and module.__name__.endswith(".api"):
                state.clear()
    yield
