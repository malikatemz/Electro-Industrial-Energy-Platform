"""Tests for forecasting service."""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from app.services.forecasting import ForecastingService


def build_frame(rows: int = 72) -> pd.DataFrame:
    """Build deterministic time-series test dataframe."""
    timestamps = pd.date_range(end=datetime.now(timezone.utc), periods=rows, freq="h")
    load = np.linspace(100, 130, rows)
    return pd.DataFrame({"timestamp": timestamps, "load_kw": load})


def test_forecast_shape_and_non_negative() -> None:
    """Forecast output should match horizon shape and be non-negative."""
    svc = ForecastingService(min_training_rows=48)
    frame = build_frame(96)
    result = svc.forecast(frame, horizon=24)
    assert result.predictions.shape == (24,)
    assert len(result.timestamps) == 24
    assert (result.predictions >= 0).all()


def test_forecast_rejects_nan_and_negative() -> None:
    """Validation should catch NaNs and negative loads."""
    svc = ForecastingService(min_training_rows=10)
    frame = build_frame(20)
    frame.loc[0, "load_kw"] = np.nan
    with pytest.raises(ValueError):
        svc.forecast(frame, horizon=2)

    frame = build_frame(20)
    frame.loc[0, "load_kw"] = -1
    with pytest.raises(ValueError):
        svc.forecast(frame, horizon=2)


def test_forecast_stability_repeatability() -> None:
    """Forecast should remain stable across repeated calls on same input."""
    svc = ForecastingService(min_training_rows=48)
    frame = build_frame(96)
    r1 = svc.forecast(frame.copy(), horizon=12)
    r2 = svc.forecast(frame.copy(), horizon=12)
    np.testing.assert_allclose(r1.predictions, r2.predictions, rtol=1e-5, atol=1e-5)
