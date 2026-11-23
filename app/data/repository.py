"""Data access abstractions for energy time-series persistence."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections import deque
from datetime import datetime
from typing import List, Sequence, Tuple

LOGGER = logging.getLogger(__name__)

# PROD-5 fix: cap in-memory stores to prevent unbounded growth
_DEFAULT_MAX_DEMAND   = 10_000   # ~417 days of hourly data
_DEFAULT_MAX_FORECAST = 10_000


class EnergyRepository(ABC):
    """Abstract repository for loading and persisting energy data."""

    @abstractmethod
    def fetch_recent_demand(self, limit: int) -> Sequence[Tuple[datetime, float]]:
        """Fetch recent timestamped demand observations."""

    @abstractmethod
    def store_forecast(self, points: Sequence[Tuple[datetime, float]]) -> None:
        """Store forecast points."""

    @abstractmethod
    def store_demand(self, points: Sequence[Tuple[datetime, float]]) -> None:
        """Store new demand observations."""


class InMemoryEnergyRepository(EnergyRepository):
    """Bounded in-memory repository for development and testing.

    Uses deque with maxlen to prevent unbounded memory growth (PROD-5).
    """

    def __init__(
        self,
        max_demand: int = _DEFAULT_MAX_DEMAND,
        max_forecast: int = _DEFAULT_MAX_FORECAST,
    ) -> None:
        self._demand_data:   deque[Tuple[datetime, float]] = deque(maxlen=max_demand)
        self._forecast_data: deque[Tuple[datetime, float]] = deque(maxlen=max_forecast)

    def seed_demand(self, points: Sequence[Tuple[datetime, float]]) -> None:
        """Seed demand history (replaces existing data)."""
        LOGGER.info("Seeding %s demand points into repository", len(points))
        self._demand_data.clear()
        self._demand_data.extend(points)

    def fetch_recent_demand(self, limit: int) -> Sequence[Tuple[datetime, float]]:
        """Return up to `limit` most recent demand samples."""
        if limit <= 0:
            raise ValueError("limit must be positive")
        LOGGER.info("Fetching up to %s recent demand points", limit)
        data = list(self._demand_data)
        return data[-limit:]

    def store_forecast(self, points: Sequence[Tuple[datetime, float]]) -> None:
        """Persist forecast points (bounded by maxlen)."""
        if not points:
            raise ValueError("Cannot store empty forecast")
        LOGGER.info("Storing %s forecast points", len(points))
        self._forecast_data.extend(points)

    def store_demand(self, points: Sequence[Tuple[datetime, float]]) -> None:
        """Persist demand observations (bounded by maxlen)."""
        if not points:
            raise ValueError("Cannot store empty demand observations")
        LOGGER.info("Storing %s demand observations", len(points))
        self._demand_data.extend(points)

    def get_stored_forecasts(self) -> Sequence[Tuple[datetime, float]]:
        """Expose stored forecasts for observability and tests."""
        return list(self._forecast_data)


# SEC-02 fix: dead PostgresEnergyRepository removed — it used wrong table names
# (demand_history / predicted_load), no connection pool, and was never wired
# into main.py. The canonical implementation lives in app/data/postgres_repository.py.
