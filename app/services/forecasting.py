"""Demand forecasting service backed by XGBoost."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Tuple

import numpy as np
import pandas as pd
from tenacity import RetryError, retry, stop_after_attempt, wait_exponential

LOGGER = logging.getLogger(__name__)

# PROD-4 fix: single canonical XGBoost wrapper shared with pipeline/train.py
# Duplicate inline NativeXGBRegressor class removed — use only this import.
from app.models.xgb_wrapper import NativeXGBRegressor  # noqa: F401
from app.core.config import get_settings


@dataclass(frozen=True)
class ForecastResult:
    """Result container for forecast timestamps and values."""

    timestamps: pd.Series
    predictions: np.ndarray


class ForecastingService:
    """Train and execute short-term demand forecasting using gradient boosting."""

    def __init__(self, min_training_rows: int = 48) -> None:
        """Initialize service with minimum training data threshold."""
        self.min_training_rows = min_training_rows

    @staticmethod
    def _build_model(seed: int) -> NativeXGBRegressor:
        """Create a fresh XGBoost model instance.

        Not cached — each forecast call gets a new model fitted on its input
        data (PROD-3: lru_cache on a stateful model caused stale predictions).
        """
        params: dict[str, float | int | str] = {
            "max_depth": 6,
            "eta": 0.05,
            "subsample": 0.9,
            "colsample_bytree": 0.9,
            "objective": "reg:squarederror",
            "seed": seed,
            "nthread": get_settings().xgb_nthread,
        }
        return NativeXGBRegressor(params=params, num_boost_round=300)

    def _validate_frame(self, frame: pd.DataFrame) -> None:
        """Validate data frame shape and values before training."""
        if frame.empty:
            raise ValueError("input data cannot be empty")
        if len(frame) < self.min_training_rows:
            raise ValueError(f"at least {self.min_training_rows} rows are required")
        if frame["load_kw"].isna().any():
            raise ValueError("load_kw contains NaN values")
        if (frame["load_kw"] < 0).any():
            raise ValueError("load_kw contains negative values")

    @staticmethod
    def _build_features(frame: pd.DataFrame) -> Tuple[pd.DataFrame, pd.Series]:
        """Construct feature matrix and target vector from timestamped load data."""
        feature_frame = pd.DataFrame(index=frame.index)
        feature_frame["hour"] = frame["timestamp"].dt.hour
        feature_frame["day_of_week"] = frame["timestamp"].dt.dayofweek
        feature_frame["month"] = frame["timestamp"].dt.month
        feature_frame["lag_1"] = frame["load_kw"].shift(1)
        feature_frame["lag_24"] = frame["load_kw"].shift(24)
        feature_frame["rolling_mean_24"] = frame["load_kw"].rolling(24).mean()

        clean = feature_frame.copy()
        clean["target"] = frame["load_kw"]
        clean = clean.dropna()
        if clean.empty:
            raise ValueError("insufficient data after feature engineering")
        target = clean.pop("target")
        return clean, target

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=0.5, min=0.5, max=2), reraise=True)
    def _fit_and_forecast(self, frame: pd.DataFrame, horizon: int) -> ForecastResult:
        """Train model and forecast with retry handling for transient model failures."""
        features, target = self._build_features(frame)
        model = self._build_model(seed=42)
        model.fit(features, target)
        LOGGER.info("Forecast model trained on %s rows", len(features))

        history = frame.copy()
        preds: list[float] = []
        ts: list[pd.Timestamp] = []
        for _ in range(horizon):
            next_ts = history["timestamp"].iloc[-1] + timedelta(hours=1)
            lag_1 = float(history["load_kw"].iloc[-1])
            lag_24 = float(history["load_kw"].iloc[-24]) if len(history) >= 24 else lag_1
            rolling_mean_24 = float(history["load_kw"].tail(24).mean())
            row = pd.DataFrame(
                {
                    "hour": [next_ts.hour],
                    "day_of_week": [next_ts.dayofweek],
                    "month": [next_ts.month],
                    "lag_1": [lag_1],
                    "lag_24": [lag_24],
                    "rolling_mean_24": [rolling_mean_24],
                }
            )
            pred = float(model.predict(row)[0])
            pred = max(pred, 0.0)
            preds.append(pred)
            ts.append(next_ts)
            history.loc[len(history)] = {"timestamp": next_ts, "load_kw": pred}

        return ForecastResult(timestamps=pd.Series(ts), predictions=np.array(preds))

    def forecast(self, frame: pd.DataFrame, horizon: int) -> ForecastResult:
        """Validate data and produce a stable horizon forecast."""
        LOGGER.info("Starting forecast for horizon=%s and rows=%s", horizon, len(frame))
        self._validate_frame(frame)
        if horizon <= 0:
            raise ValueError("horizon must be positive")
        try:
            result = self._fit_and_forecast(frame, horizon)
        except RetryError as exc:
            LOGGER.exception("Forecast retries exhausted")
            raise RuntimeError("forecast failed after retries") from exc
        if result.predictions.shape[0] != horizon:
            raise RuntimeError("forecast output shape mismatch")
        return result
