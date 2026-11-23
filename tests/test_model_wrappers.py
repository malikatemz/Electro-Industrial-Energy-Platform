"""Tests for code-map model contract wrappers."""

from __future__ import annotations

import numpy as np
import pandas as pd

from app.models.forecasting import predict, train
from app.models.optimization import optimize_load
from data.generate_dataset import generate_dataset


def test_forecasting_wrapper_handles_missing_rows_and_predicts_numeric() -> None:
    frame = pd.DataFrame(
        {
            "timestamp": pd.date_range("2025-01-01", periods=80, freq="h"),
            "load_kw": np.linspace(100.0, 130.0, 80),
        }
    )
    frame.loc[3, "load_kw"] = np.nan
    model = train(frame, min_training_rows=48)
    preds = predict(model, horizon=8)
    assert len(preds) == 8
    assert all(isinstance(v, float) for v in preds)


def test_optimization_wrapper_conserves_total_energy() -> None:
    load = [100.0] * 24
    price = [0.1] * 12 + [0.3] * 12
    optimized = optimize_load(load, price)
    assert len(optimized) == len(load)
    assert min(optimized) >= 0.0
    assert abs(sum(optimized) - sum(load)) < 1e-3


def test_dataset_generator_has_no_nans_and_realistic_bounds() -> None:
    dataset = generate_dataset(region="kenya", base_load_mw=50.0, hours=72)
    assert not dataset.isna().any().any()
    assert dataset["load_mw"].between(1.0, 80.0).all()
