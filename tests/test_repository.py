"""Tests for data repository layer."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from app.data.repository import InMemoryEnergyRepository


def test_repository_fetch_recent_and_store_forecast() -> None:
    """Repository should fetch latest demand and persist forecast points."""
    repo = InMemoryEnergyRepository()
    now = datetime.now(timezone.utc)
    demand = [(now + timedelta(hours=i), float(i)) for i in range(10)]
    repo.seed_demand(demand)

    recent = repo.fetch_recent_demand(3)
    assert len(recent) == 3
    assert recent[0][1] == 7.0

    repo.store_forecast(recent)
    assert len(repo.get_stored_forecasts()) == 3


def test_repository_rejects_invalid_input() -> None:
    """Repository should reject invalid fetch and store calls."""
    repo = InMemoryEnergyRepository()
    with pytest.raises(ValueError):
        repo.fetch_recent_demand(0)
    with pytest.raises(ValueError):
        repo.store_forecast([])
