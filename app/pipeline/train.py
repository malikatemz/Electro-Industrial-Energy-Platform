"""Production training pipeline for time-series demand forecasting."""

from __future__ import annotations

import argparse
import hashlib
import logging
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import xgboost as xgb
from app.core.logging_config import configure_logging

try:
    import joblib
except ImportError:  # pragma: no cover - environment fallback
    import pickle

    class _JoblibFallback:
        """Minimal joblib-compatible fallback using pickle."""

        @staticmethod
        def dump(obj: object, path: Path) -> None:
            with open(path, "wb") as handle:
                pickle.dump(obj, handle)

        @staticmethod
        def load(path: Path) -> dict[str, Any]:
            with open(path, "rb") as handle:
                return pickle.load(handle)

    joblib = _JoblibFallback()

try:
    from sklearn.metrics import mean_absolute_error, mean_squared_error
    from sklearn.model_selection import TimeSeriesSplit
except ImportError:  # pragma: no cover - environment fallback
    def mean_absolute_error(y_true: pd.Series, y_pred: np.ndarray) -> float:
        return float(np.mean(np.abs(y_true.to_numpy(dtype=float) - y_pred)))

    def mean_squared_error(y_true: pd.Series, y_pred: np.ndarray) -> float:
        return float(np.mean((y_true.to_numpy(dtype=float) - y_pred) ** 2))

    class TimeSeriesSplit:
        """Lightweight fallback for sklearn.model_selection.TimeSeriesSplit."""

        def __init__(self, n_splits: int = 5) -> None:
            self.n_splits = n_splits

        def split(self, x: pd.DataFrame):
            n = len(x)
            fold = n // (self.n_splits + 1)
            if fold <= 0:
                raise ValueError("not enough rows for time series split")
            for idx in range(1, self.n_splits + 1):
                train_end = fold * idx
                valid_end = fold * (idx + 1)
                yield np.arange(0, train_end), np.arange(train_end, min(valid_end, n))

LOGGER = logging.getLogger(__name__)

TIMESTAMP_COLUMN = "timestamp"
TARGET_COLUMN = "load_kw"
DEFAULT_MODEL_PATH = Path("artifacts/demand_model.joblib")
HOURS_IN_DAY = 24


class NativeXGBRegressor:
    """Sklearn-like regressor wrapper using xgboost native training."""

    def __init__(self, params: dict[str, float | int | str], num_boost_round: int) -> None:
        self.params = params
        self.num_boost_round = num_boost_round
        self.booster: xgb.Booster | None = None

    def fit(self, x_frame: pd.DataFrame, y_series: pd.Series) -> None:
        """Fit model on feature matrix and target vector."""
        dtrain = xgb.DMatrix(x_frame.to_numpy(dtype=float), label=y_series.to_numpy(dtype=float), feature_names=list(x_frame.columns))
        self.booster = xgb.train(self.params, dtrain, num_boost_round=self.num_boost_round)

    def predict(self, x_frame: pd.DataFrame) -> np.ndarray:
        """Predict target values for a feature matrix."""
        if self.booster is None:
            raise RuntimeError("Model has not been fitted")
        dmatrix = xgb.DMatrix(x_frame.to_numpy(dtype=float), feature_names=list(x_frame.columns))
        return self.booster.predict(dmatrix)
# PROD-4 fix: canonical implementation lives in app/models/xgb_wrapper.py
from app.models.xgb_wrapper import NativeXGBRegressor  # noqa: F401


@dataclass(frozen=True)
class DatasetSplit:
    """Container for train/validation/test arrays."""

    x_train: pd.DataFrame
    y_train: pd.Series
    x_valid: pd.DataFrame
    y_valid: pd.Series
    x_test: pd.DataFrame
    y_test: pd.Series


@dataclass(frozen=True)
class TrainingArtifacts:
    """Training result package with metrics and model path."""

    metrics: dict[str, float]
    cv_metrics: dict[str, float]
    model_path: Path
    signature_path: Path


class DemandTrainingPipeline:
    """Reusable sklearn/XGBoost pipeline for demand model training."""

    def __init__(
        self,
        n_estimators: int = 300,
        max_depth: int = 8,
        learning_rate: float = 0.05,
        subsample: float = 0.9,
        colsample_bytree: float = 0.9,
        random_state: int = 42,
    ) -> None:
        """Initialize training pipeline with configurable model hyperparameters."""
        params: dict[str, float | int | str] = {
            "max_depth": max_depth,
            "eta": learning_rate,
            "subsample": subsample,
            "colsample_bytree": colsample_bytree,
            "objective": "reg:squarederror",
            "seed": random_state,
            "nthread": 4,
        }
        self.model = NativeXGBRegressor(params=params, num_boost_round=n_estimators)
        self.model_params = params
        self.n_estimators = n_estimators
        self.feature_columns: list[str] = []

    @staticmethod
    def _mape(y_true: pd.Series, y_pred: np.ndarray) -> float:
        """Compute MAPE while avoiding divide-by-zero failures."""
        denom = np.maximum(np.abs(y_true.to_numpy(dtype=float)), 1e-6)
        return float(np.mean(np.abs((y_true.to_numpy(dtype=float) - y_pred) / denom)) * 100)

    @staticmethod
    def load_data(path: Path) -> pd.DataFrame:
        """Load raw CSV data and validate base columns."""
        LOGGER.info("Loading training data from %s", path)
        frame = pd.read_csv(path)
        if TIMESTAMP_COLUMN not in frame.columns or TARGET_COLUMN not in frame.columns:
            raise ValueError(f"Input data must contain {TIMESTAMP_COLUMN!r} and {TARGET_COLUMN!r} columns")
        frame[TIMESTAMP_COLUMN] = pd.to_datetime(frame[TIMESTAMP_COLUMN], utc=True, errors="coerce")
        frame = frame.dropna(subset=[TIMESTAMP_COLUMN]).sort_values(TIMESTAMP_COLUMN).reset_index(drop=True)
        if frame.empty:
            raise ValueError("No valid timestamp rows found after parsing")
        return frame

    @staticmethod
    def regularize_series(frame: pd.DataFrame) -> pd.DataFrame:
        """Handle missing timestamps and irregular intervals by regularizing hourly cadence."""
        series = frame[[TIMESTAMP_COLUMN, TARGET_COLUMN]].copy()
        series[TARGET_COLUMN] = pd.to_numeric(series[TARGET_COLUMN], errors="coerce")
        series = series.drop_duplicates(subset=[TIMESTAMP_COLUMN], keep="last")
        series = series.sort_values(TIMESTAMP_COLUMN)
        inferred = series[TIMESTAMP_COLUMN].diff().median()
        if pd.isna(inferred) or inferred <= pd.Timedelta(0):
            inferred = pd.Timedelta(hours=1)
        full_index = pd.date_range(
            start=series[TIMESTAMP_COLUMN].min(),
            end=series[TIMESTAMP_COLUMN].max(),
            freq=inferred,
            tz="UTC",
        )
        series = series.set_index(TIMESTAMP_COLUMN).reindex(full_index)
        series.index.name = TIMESTAMP_COLUMN
        series[TARGET_COLUMN] = series[TARGET_COLUMN].interpolate(method="time", limit_direction="both")
        series[TARGET_COLUMN] = series[TARGET_COLUMN].ffill().bfill()
        series = series.reset_index()
        if series[TARGET_COLUMN].isna().any():
            raise ValueError("Failed to impute NaN values in load series")
        return series

    @staticmethod
    def feature_engineer(frame: pd.DataFrame) -> pd.DataFrame:
        """Build lag, rolling, and calendar features for demand forecasting."""
        data = frame.copy()
        timestamp = data[TIMESTAMP_COLUMN]
        data["hour"] = timestamp.dt.hour
        data["day_of_week"] = timestamp.dt.dayofweek
        data["is_weekend"] = (data["day_of_week"] >= 5).astype(int)

        for lag in (1, 6, HOURS_IN_DAY):
            data[f"lag_{lag}"] = data[TARGET_COLUMN].shift(lag)
        for window in (3, 6, HOURS_IN_DAY):
            data[f"rolling_mean_{window}"] = data[TARGET_COLUMN].rolling(window=window).mean()

        cleaned = data.dropna().reset_index(drop=True)
        if cleaned.empty:
            raise ValueError("No rows remain after feature engineering; provide more historical data")
        return cleaned

    @staticmethod
    def split_data(features: pd.DataFrame, train_ratio: float = 0.7, valid_ratio: float = 0.15) -> DatasetSplit:
        """Perform time-ordered train/validation/test split."""
        n_rows = len(features)
        train_end = int(n_rows * train_ratio)
        valid_end = int(n_rows * (train_ratio + valid_ratio))
        x = features.drop(columns=[TIMESTAMP_COLUMN, TARGET_COLUMN])
        y = features[TARGET_COLUMN]
        split = DatasetSplit(
            x_train=x.iloc[:train_end],
            y_train=y.iloc[:train_end],
            x_valid=x.iloc[train_end:valid_end],
            y_valid=y.iloc[train_end:valid_end],
            x_test=x.iloc[valid_end:],
            y_test=y.iloc[valid_end:],
        )
        if min(len(split.x_train), len(split.x_valid), len(split.x_test)) == 0:
            raise ValueError("Split configuration produced an empty train/valid/test partition")
        return split

    def cross_validate(self, x_train: pd.DataFrame, y_train: pd.Series, n_splits: int = 5) -> dict[str, float]:
        """Run time-series cross-validation to estimate robustness."""
        splitter = TimeSeriesSplit(n_splits=n_splits)
        mae_scores: list[float] = []
        rmse_scores: list[float] = []
        mape_scores: list[float] = []

        for fold, (train_idx, valid_idx) in enumerate(splitter.split(x_train), start=1):
            model = NativeXGBRegressor(params=self.model_params, num_boost_round=self.n_estimators)
            model.fit(x_train.iloc[train_idx], y_train.iloc[train_idx])
            preds = model.predict(x_train.iloc[valid_idx])
            y_fold_valid = y_train.iloc[valid_idx]
            mae_scores.append(float(mean_absolute_error(y_fold_valid, preds)))
            rmse_scores.append(float(np.sqrt(mean_squared_error(y_fold_valid, preds))))
            mape_scores.append(self._mape(y_fold_valid, preds))
            LOGGER.info("Fold %s complete", fold)

        return {
            "cv_mae": float(np.mean(mae_scores)),
            "cv_rmse": float(np.mean(rmse_scores)),
            "cv_mape": float(np.mean(mape_scores)),
        }

    def train(self, data_path: Path, model_path: Path = DEFAULT_MODEL_PATH) -> TrainingArtifacts:
        """Train model end-to-end, evaluate, and persist artifacts."""
        raw = self.load_data(data_path)
        featured = self.feature_engineer(self.regularize_series(raw))
        split = self.split_data(featured)
        self.feature_columns = split.x_train.columns.tolist()

        cv_metrics = self.cross_validate(split.x_train, split.y_train)
        self.model.fit(split.x_train, split.y_train)
        test_preds = self.model.predict(split.x_test)
        metrics = {
            "mae": float(mean_absolute_error(split.y_test, test_preds)),
            "rmse": float(np.sqrt(mean_squared_error(split.y_test, test_preds))),
            "mape": self._mape(split.y_test, test_preds),
        }

        payload: dict[str, Any] = {
            "model": self.model,
            "feature_columns": self.feature_columns,
            "metadata": {
                "rows": len(featured),
                "interval": "regularized",
                "seed": int(self.model_params["seed"]),
            },
        }
        model_path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(payload, model_path)
        signature_path = self._write_signature(model_path)
        LOGGER.info("training_run_completed model=%s signature=%s", model_path, signature_path)
        return TrainingArtifacts(metrics=metrics, cv_metrics=cv_metrics, model_path=model_path, signature_path=signature_path)

    @staticmethod
    def _write_signature(model_path: Path) -> Path:
        """Write SHA256 signature for persisted model artifact."""
        model_bytes = model_path.read_bytes()
        digest = hashlib.sha256(model_bytes).hexdigest()
        signature_path = model_path.with_suffix(f"{model_path.suffix}.sha256")
        signature_path.write_text(f"{digest}  {model_path.name}\n", encoding="utf-8")
        return signature_path

    @staticmethod
    def load_model(model_path: Path) -> dict[str, Any]:
        """Load persisted model payload from disk.

        SEC-10 fix: verifies SHA256 signature before deserializing to prevent
        loading a tampered or untrusted model artifact.
        """
        signature_path = model_path.with_suffix(f"{model_path.suffix}.sha256")
        if signature_path.exists():
            expected_digest = signature_path.read_text(encoding="utf-8").split()[0]
            actual_digest = hashlib.sha256(model_path.read_bytes()).hexdigest()
            if not secrets.compare_digest(expected_digest, actual_digest):
                raise ValueError(
                    f"Model integrity check failed for {model_path}. "
                    "File may have been tampered with."
                )
            LOGGER.info("Model integrity verified: %s", model_path)
        else:
            LOGGER.warning(
                "No signature file found for %s — skipping integrity check", model_path
            )
        return joblib.load(model_path)


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI parser for training pipeline entrypoint."""
    parser = argparse.ArgumentParser(description="Train demand forecasting model")
    parser.add_argument("--data", required=True, type=Path, help="Path to CSV dataset")
    parser.add_argument("--model-out", required=False, type=Path, default=DEFAULT_MODEL_PATH, help="Output path for persisted model")
    return parser


def main() -> None:
    """CLI entrypoint for standalone model training."""
    configure_logging(level=logging.INFO)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_arg_parser().parse_args()
    artifacts = DemandTrainingPipeline().train(data_path=args.data, model_path=args.model_out)
    LOGGER.info("Training complete | metrics=%s | cv=%s", artifacts.metrics, artifacts.cv_metrics)


if __name__ == "__main__":
    main()
