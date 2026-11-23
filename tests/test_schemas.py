"""Tests for request/response schema validation."""

from __future__ import annotations

from datetime import datetime, timezone, timedelta

import pytest
from pydantic import ValidationError

from app.models.schemas import ForecastRequest, OptimizationRequest


def test_forecast_request_length_validation() -> None:
    """Forecast request should enforce equal lengths."""
    now = datetime.now(timezone.utc)
    with pytest.raises(ValidationError):
        ForecastRequest(
            timestamps=[now, now + timedelta(hours=1)],
            load_kw=[100.0],
            horizon=2,
        )


def test_optimization_request_validation() -> None:
    """Optimization request should reject initial SOC beyond capacity."""
    with pytest.raises(ValidationError):
        OptimizationRequest(
            demand_kw=[10.0, 11.0],
            prices_per_kwh=[0.1, 0.2],
            battery_capacity_kwh=50,
            max_charge_kw=10,
            max_discharge_kw=10,
            initial_soc_kwh=80,
            charge_efficiency=0.95,
            discharge_efficiency=0.95,
        )
