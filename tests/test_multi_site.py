"""Tests for multi-site optimization model."""

from __future__ import annotations

from app.models.multi_site import MultiSiteInput, MultiSiteOptimizer


def _build_input() -> MultiSiteInput:
    """Create deterministic 2-site optimization input."""
    return MultiSiteInput(
        load=[[10.0, 11.0, 12.0], [8.0, 7.0, 9.0]],
        price=[[90.0, 100.0, 110.0], [80.0, 85.0, 95.0]],
        renewable=[[3.0, 3.0, 3.0], [2.0, 2.0, 2.0]],
        carbon_intensity=[[0.6, 0.6, 0.6], [0.5, 0.5, 0.5]],
        capacity=[20.0, 20.0],
        transfer_capacity=[[0.0, 5.0], [5.0, 0.0]],
        latency_penalty=[[0.0, 0.2], [0.2, 0.0]],
        carbon_cost_per_kg=0.1,
    )


def test_multi_site_energy_conservation() -> None:
    """Total shifted workload must equal total original load per timestep."""
    optimizer = MultiSiteOptimizer()
    model_input = _build_input()
    result = optimizer.optimize(model_input)

    for t in range(3):
        original = sum(site[t] for site in model_input.load)
        shifted = sum(site[t] for site in result.shifted_load)
        assert abs(original - shifted) < 1e-6
