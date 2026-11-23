"""Tests for demand training pipeline."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from app.pipeline.train import DemandTrainingPipeline


def _build_dataset(rows: int = 240) -> pd.DataFrame:
    """Create synthetic dataset with intentional irregular gaps and NaNs."""
    timestamps = pd.date_range("2025-01-01", periods=rows, freq="h", tz="UTC")
    load = 200 + 30 * np.sin(np.arange(rows) * 2 * np.pi / 24)
    frame = pd.DataFrame({"timestamp": timestamps, "load_kw": load})
    frame = frame.drop(index=[10, 11, 60]).reset_index(drop=True)
    frame.loc[5, "load_kw"] = np.nan
    return frame


def test_training_pipeline_train_and_model_cache(tmp_path: Path) -> None:
    """Pipeline should train, persist, and reload model payload successfully."""
    data_path = tmp_path / "train.csv"
    model_path = tmp_path / "model.joblib"
    _build_dataset().to_csv(data_path, index=False)

    pipeline = DemandTrainingPipeline()
    artifacts = pipeline.train(data_path=data_path, model_path=model_path)
    loaded = pipeline.load_model(model_path)

    assert model_path.exists()
    assert artifacts.signature_path.exists()
    signature_text = artifacts.signature_path.read_text(encoding="utf-8").strip()
    assert model_path.name in signature_text
    assert artifacts.metrics["mae"] >= 0
    assert artifacts.cv_metrics["cv_rmse"] >= 0
    assert "model" in loaded
    assert len(loaded["feature_columns"]) > 0


def test_feature_engineering_prediction_shape() -> None:
    """Feature engineering should produce non-empty design matrix with stable predictions."""
    pipeline = DemandTrainingPipeline()
    frame = _build_dataset().dropna().reset_index(drop=True)
    regular = pipeline.regularize_series(frame)
    featured = pipeline.feature_engineer(regular)

    x = featured.drop(columns=["timestamp", "load_kw"])
    y = featured["load_kw"]
    pipeline.model.fit(x, y)
    preds = pipeline.model.predict(x.tail(12))

    assert preds.shape == (12,)
    assert np.isfinite(preds).all()
