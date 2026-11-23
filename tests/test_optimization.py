"""Tests for optimization service."""

from __future__ import annotations

import pytest

from app.services.optimization import OptimizationInput, OptimizationService


def sample_input() -> OptimizationInput:
    """Build baseline optimization input."""
    return OptimizationInput(
        demand_kw=[100.0] * 24,
        prices_per_kwh=[0.1] * 12 + [0.3] * 12,
        battery_capacity_kwh=200.0,
        max_charge_kw=50.0,
        max_discharge_kw=50.0,
        initial_soc_kwh=100.0,
        charge_efficiency=0.95,
        discharge_efficiency=0.95,
    )


def test_optimization_energy_conservation() -> None:
    """Optimization output should conserve energy at each interval."""
    service = OptimizationService()
    result = service.optimize(sample_input())
    assert len(result.steps) == 24
    for step in result.steps:
        lhs = step.grid_import_kw + step.battery_discharge_kw
        rhs = step.demand_kw + step.battery_charge_kw
        assert abs(lhs - rhs) < 1e-4


def test_optimization_rejects_empty_series() -> None:
    """Optimization should reject empty demand input."""
    service = OptimizationService()
    bad_input = OptimizationInput(
        demand_kw=[],
        prices_per_kwh=[],
        battery_capacity_kwh=100,
        max_charge_kw=10,
        max_discharge_kw=10,
        initial_soc_kwh=10,
        charge_efficiency=0.95,
        discharge_efficiency=0.95,
    )
    with pytest.raises(ValueError):
        service.optimize(bad_input)
