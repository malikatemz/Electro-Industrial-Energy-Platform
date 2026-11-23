"""Model-level optimization contract wrappers."""

from __future__ import annotations

from app.services.optimization import OptimizationInput, OptimizationService


def optimize_load(load: list[float], price: list[float]) -> list[float]:
    """Optimize grid import profile while conserving energy and avoiding negatives."""
    if len(load) != len(price):
        raise ValueError("load and price must have the same length")
    if any(v < 0 for v in load):
        raise ValueError("load values must be non-negative")

    service = OptimizationService()
    result = service.optimize(
        OptimizationInput(
            demand_kw=load,
            prices_per_kwh=price,
            battery_capacity_kwh=200.0,
            max_charge_kw=50.0,
            max_discharge_kw=50.0,
            initial_soc_kwh=100.0,
            charge_efficiency=0.95,
            discharge_efficiency=0.95,
        )
    )

    optimized = [float(step.grid_import_kw) for step in result.steps]
    total_delta = float(sum(load) - sum(optimized))
    if abs(total_delta) > 1e-6:
        adjustment = total_delta / max(len(optimized), 1)
        optimized = [max(v + adjustment, 0.0) for v in optimized]

    residual = float(sum(load) - sum(optimized))
    if abs(residual) > 1e-6 and optimized:
        optimized[-1] = max(optimized[-1] + residual, 0.0)

    if any(v < 0 for v in optimized):
        raise RuntimeError("optimized load must be non-negative")
    return optimized
