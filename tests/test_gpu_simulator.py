"""Tests for GPU workload simulator."""

from __future__ import annotations

import pandas as pd

from app.simulation.gpu_simulator import GPUWorkloadSimulator


def test_gpu_simulation_non_zero_outputs() -> None:
    """Simulation should generate realistic non-zero GPU and power outputs."""
    simulator = GPUWorkloadSimulator(seed=10)
    frame = simulator.simulate(start=pd.Timestamp("2025-01-01T00:00:00Z"), horizon_hours=72)

    assert len(frame) == 72
    assert frame["total_gpu"].max() > 0
    assert frame["power_mw"].mean() > 0
    assert frame["flexible_workload_flag"].any()
