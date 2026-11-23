"""Synthetic dataset generator for regional load profiles."""

from __future__ import annotations

import numpy as np
import pandas as pd


def generate_dataset(region: str, base_load_mw: float, hours: int = 168, seed: int = 42) -> pd.DataFrame:
    """Generate a realistic hourly load dataset without NaNs."""
    if not region.strip():
        raise ValueError("region must be non-empty")
    if base_load_mw <= 0:
        raise ValueError("base_load_mw must be positive")
    if hours <= 0:
        raise ValueError("hours must be positive")

    rng = np.random.default_rng(seed)
    t = np.arange(hours)
    daily_cycle = 1.0 + 0.15 * np.sin((2.0 * np.pi * t) / 24.0)
    noise = rng.normal(loc=0.0, scale=0.05, size=hours)
    load_mw = np.maximum(base_load_mw * daily_cycle * (1.0 + noise), 1.0)
    load_mw = np.minimum(load_mw, base_load_mw * 1.6)

    frame = pd.DataFrame(
        {
            "region": region,
            "timestamp": pd.date_range(end=pd.Timestamp.utcnow().floor("h"), periods=hours, freq="h"),
            "load_mw": load_mw,
        }
    )
    if frame.isna().any().any():
        raise RuntimeError("generated dataset contains NaNs")
    return frame
