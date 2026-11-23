"""Model-level forecasting contract wrappers."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from app.services.forecasting import ForecastingService


@dataclass(frozen=True)
class ForecastModel:
    """Simple forecasting contract exposing train/predict semantics."""

    model_frame: pd.DataFrame


def train(frame: pd.DataFrame, min_training_rows: int = 48) -> ForecastModel:
    """Validate and prepare a forecasting model frame.

    This module-level train function aligns with code_map contract.
    """
    service = ForecastingService(min_training_rows=min_training_rows)
    required = {"timestamp", "load_kw"}
    if not required.issubset(frame.columns):
        raise ValueError("frame must include timestamp and load_kw columns")

    clean = frame.copy()
    clean["timestamp"] = pd.to_datetime(clean["timestamp"], errors="coerce")
    clean = clean.dropna(subset=["timestamp", "load_kw"]).sort_values("timestamp").reset_index(drop=True)
    service._validate_frame(clean)
    return ForecastModel(model_frame=clean)


def predict(model: ForecastModel, horizon: int) -> list[float]:
    """Generate numeric future predictions for the given horizon."""
    service = ForecastingService()
    result = service.forecast(model.model_frame.copy(), horizon=horizon)
    return [float(x) for x in result.predictions]
