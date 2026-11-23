"""Shared XGBoost wrapper used by both forecasting service and training pipeline."""

from __future__ import annotations

import numpy as np
import pandas as pd
import xgboost as xgb


class NativeXGBRegressor:
    """Sklearn-compatible wrapper around the XGBoost native C++ API."""

    def __init__(self, params: dict, num_boost_round: int) -> None:
        self.params = params
        self.num_boost_round = num_boost_round
        self.booster: xgb.Booster | None = None

    def fit(self, x_frame: pd.DataFrame, y_series: pd.Series) -> None:
        """Train on feature matrix and target vector."""
        dtrain = xgb.DMatrix(
            x_frame.to_numpy(dtype=float),
            label=y_series.to_numpy(dtype=float),
            feature_names=list(x_frame.columns),
        )
        self.booster = xgb.train(
            self.params, dtrain, num_boost_round=self.num_boost_round
        )

    def predict(self, x_frame: pd.DataFrame) -> np.ndarray:
        """Predict for feature matrix."""
        if self.booster is None:
            raise RuntimeError("Model has not been fitted")
        dmatrix = xgb.DMatrix(
            x_frame.to_numpy(dtype=float),
            feature_names=list(x_frame.columns),
        )
        return self.booster.predict(dmatrix)
