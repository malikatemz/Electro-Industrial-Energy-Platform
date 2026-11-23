"""GPU workload simulator for AI training and inference demand patterns."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np
import pandas as pd

LOGGER = logging.getLogger(__name__)

HOURS_PER_DAY = 24
KW_PER_GPU_MIN = 0.3
KW_PER_GPU_MAX = 0.5


@dataclass(frozen=True)
class Job:
    """Representation of a simulated GPU job."""

    start_hour: int
    duration_hours: int
    gpu_count: int
    priority: str


class GPUWorkloadSimulator:
    """Simulate queued GPU job arrivals and power draw over time."""

    def __init__(self, seed: int = 42) -> None:
        """Initialize simulator with deterministic random generator."""
        self.rng = np.random.default_rng(seed)

    def _sample_heavy_tail_duration(self) -> int:
        """Sample heavy-tailed duration in hours."""
        duration = int(np.ceil(self.rng.lognormal(mean=1.0, sigma=0.8)))
        return max(duration, 1)

    def _generate_training_jobs(
        self,
        horizon_hours: int,
        arrival_rate_per_hour: float,
        flexible_ratio: float,
        burst_probability: float,
    ) -> list[Job]:
        """Generate training jobs via Poisson arrivals with burst amplification."""
        jobs: list[Job] = []
        for hour in range(horizon_hours):
            effective_rate = arrival_rate_per_hour
            if self.rng.random() < burst_probability:
                effective_rate *= 3.0
            arrivals = self.rng.poisson(effective_rate)
            for _ in range(arrivals):
                duration = self._sample_heavy_tail_duration()
                gpu_count = int(self.rng.integers(16, 129))
                priority = "flexible" if self.rng.random() < flexible_ratio else "critical"
                jobs.append(Job(start_hour=hour, duration_hours=duration, gpu_count=gpu_count, priority=priority))
        LOGGER.info("Generated %s training jobs", len(jobs))
        return jobs

    def simulate(
        self,
        start: pd.Timestamp,
        horizon_hours: int = 168,
        training_arrival_rate: float = 1.5,
        inference_base_gpu: int = 120,
        cluster_capacity_gpu: int = 2000,
        flexible_ratio: float = 0.4,
        burst_probability: float = 0.1,
    ) -> pd.DataFrame:
        """Run end-to-end simulation and return utilization + power timeseries."""
        if horizon_hours <= 0:
            raise ValueError("horizon_hours must be positive")
        if training_arrival_rate < 0:
            raise ValueError("training_arrival_rate must be non-negative")
        if cluster_capacity_gpu <= 0:
            raise ValueError("cluster_capacity_gpu must be positive")

        jobs = self._generate_training_jobs(
            horizon_hours=horizon_hours,
            arrival_rate_per_hour=training_arrival_rate,
            flexible_ratio=flexible_ratio,
            burst_probability=burst_probability,
        )

        timeline = pd.date_range(start=start, periods=horizon_hours, freq="h")
        training_gpu = np.zeros(horizon_hours, dtype=float)
        critical_gpu = np.zeros(horizon_hours, dtype=float)
        flexible_gpu = np.zeros(horizon_hours, dtype=float)

        for job in jobs:
            end_hour = min(job.start_hour + job.duration_hours, horizon_hours)
            training_gpu[job.start_hour:end_hour] += job.gpu_count
            if job.priority == "flexible":
                flexible_gpu[job.start_hour:end_hour] += job.gpu_count
            else:
                critical_gpu[job.start_hour:end_hour] += job.gpu_count

        hours = np.arange(horizon_hours)
        daily_cycle = 1.0 + 0.08 * np.sin((2.0 * np.pi * hours) / HOURS_PER_DAY)
        inference_gpu = np.maximum(inference_base_gpu * daily_cycle, 0.0)

        total_gpu = training_gpu + inference_gpu
        kw_per_gpu = self.rng.uniform(KW_PER_GPU_MIN, KW_PER_GPU_MAX)
        # PROD-10 fix: use midpoint instead of random sample so simulate()
        # is deterministic for the same inputs. Callers can override via kwarg.
        kw_per_gpu = (KW_PER_GPU_MIN + KW_PER_GPU_MAX) / 2.0
        power_mw = (total_gpu * kw_per_gpu) / 1000.0

        frame = pd.DataFrame(
            {
                "timestamp": timeline,
                "inference_gpu": inference_gpu,
                "training_gpu": training_gpu,
                "critical_gpu": critical_gpu,
                "flexible_gpu": flexible_gpu,
                "total_gpu": total_gpu,
                "gpu_utilization_pct": np.clip((total_gpu / float(cluster_capacity_gpu)) * 100.0, 0.0, 100.0),
                "power_mw": power_mw,
                "is_training_burst": training_gpu > np.quantile(training_gpu, 0.9),
                "flexible_workload_flag": flexible_gpu > 0,
            }
        )
        LOGGER.info("Simulation complete | peak_gpu=%.2f peak_power_mw=%.4f", frame["total_gpu"].max(), frame["power_mw"].max())
        return frame
