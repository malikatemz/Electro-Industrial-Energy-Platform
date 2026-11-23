"""Tests for dashboard data generation helpers."""

from __future__ import annotations

from dashboard.app import _build_scenario_data


def test_scenario_data_builds_without_nan_forecast() -> None:
    """Scenario pipeline should produce finite, aligned forecast outputs."""
    data = _build_scenario_data(
        scenario_name="Kenya 50MW Solar Hybrid",
        flexible_workload_pct=0.4,
        renewable_penetration=0.55,
        tariff_volatility=0.16,
    )
    assert len(data.load) == len(data.forecast) == len(data.optimized)
    assert data.forecast["forecast_mw"].notna().all()
    assert (data.forecast["forecast_mw"] > 0).all()
