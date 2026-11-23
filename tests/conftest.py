"""Pytest configuration — path setup and shared fixtures."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def reset_settings_cache():
    """M5 fix: clear lru_cache on get_settings() between every test.

    Without this, any test that sets env vars (e.g. APP_ENV=production)
    contaminates subsequent tests because Settings is cached at module level.
    """
    from app.core.config import get_settings
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
