"""Pydantic models for request and response contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, List

from pydantic import BaseModel, Field, field_validator, model_validator

_MAX_FORECAST_ROWS  = 8_760   # 1 year hourly
_MAX_OPTIMIZE_STEPS = 168     # 1 week — beyond this CBC solve time is unbounded


# ── Shared error schema (FIX-14) ──────────────────────────────────────────────
class ErrorResponse(BaseModel):
    """Structured error payload returned on all 4xx/5xx responses."""
    error: str
    code: str = "INTERNAL_ERROR"
    request_id: str | None = None


# ── Forecast ──────────────────────────────────────────────────────────────────
class ForecastPoint(BaseModel):
    timestamp: datetime
    predicted_load: float = Field(..., ge=0)


class ForecastRequest(BaseModel):
    timestamps: Annotated[List[datetime], Field(min_length=1, max_length=_MAX_FORECAST_ROWS)]
    load_kw:    Annotated[List[float],    Field(min_length=1, max_length=_MAX_FORECAST_ROWS)]
    horizon: int = Field(default=24, ge=1, le=168)

    @model_validator(mode="after")
    def check_lengths(self) -> "ForecastRequest":
        if len(self.timestamps) != len(self.load_kw):
            raise ValueError("timestamps and load_kw must have the same length")
        return self

    @field_validator("load_kw")
    @classmethod
    def validate_loads(cls, values: List[float]) -> List[float]:
        for v in values:
            if v is None:
                raise ValueError("load values cannot be null")
            if v < 0:
                raise ValueError("load values cannot be negative")
        return values


# ── Optimization ──────────────────────────────────────────────────────────────
class OptimizationRequest(BaseModel):
    demand_kw:       Annotated[List[float], Field(min_length=1, max_length=_MAX_OPTIMIZE_STEPS)]
    prices_per_kwh:  Annotated[List[float], Field(min_length=1, max_length=_MAX_OPTIMIZE_STEPS)]
    battery_capacity_kwh: float = Field(..., gt=0)
    max_charge_kw:        float = Field(..., gt=0)
    max_discharge_kw:     float = Field(..., gt=0)
    initial_soc_kwh:      float = Field(..., ge=0)
    charge_efficiency:    float = Field(default=0.95, gt=0, le=1)
    discharge_efficiency: float = Field(default=0.95, gt=0, le=1)

    @model_validator(mode="after")
    def validate_consistency(self) -> "OptimizationRequest":
        if len(self.demand_kw) != len(self.prices_per_kwh):
            raise ValueError("demand_kw and prices_per_kwh must have same length")
        if self.initial_soc_kwh > self.battery_capacity_kwh:
            raise ValueError("initial_soc_kwh cannot exceed battery_capacity_kwh")
        for d in self.demand_kw:
            if d < 0:
                raise ValueError("demand_kw cannot contain negative values")
        return self


class OptimizationStep(BaseModel):
    interval:             int
    demand_kw:            float
    grid_import_kw:       float
    battery_charge_kw:    float
    battery_discharge_kw: float
    state_of_charge_kwh:  float


class OptimizationResponse(BaseModel):
    total_cost: float
    steps: List[OptimizationStep]


# ── Health / Readiness (FIX-6, FIX-12) ───────────────────────────────────────
class HealthResponse(BaseModel):
    status: str
    version: str
    db: str          # "ok" | "unavailable" | "not_configured"
    uptime_seconds: float


class ReadinessResponse(BaseModel):
    ready: bool
    checks: dict[str, str]   # component → "ok" | "fail" | reason
