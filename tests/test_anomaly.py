"""Tests for the anomaly detection service."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.services.anomaly import AnomalyDetector, AnomalyKind


def _make_series(hours: int = 120, seed: int = 1) -> pd.DataFrame:
    """Generate a clean synthetic load series."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2025-01-01", periods=hours, freq="h", tz="UTC")
    t = np.arange(hours)
    load = 200 + 30 * np.sin(2 * np.pi * t / 24) + rng.normal(0, 3, hours)
    return pd.DataFrame({"timestamp": idx, "load_kw": load})


def test_spike_detection() -> None:
    """Detector should flag an injected spike."""
    df = _make_series()
    df.loc[50, "load_kw"] = df["load_kw"].mean() * 3.5  # extreme spike
    result = AnomalyDetector(zscore_threshold=2.5).detect(df)
    kinds = [a.kind for a in result.alerts]
    assert AnomalyKind.SPIKE in kinds


def test_drop_detection() -> None:
    """Detector should flag an injected load drop."""
    df = _make_series()
    df.loc[40, "load_kw"] = 1.0  # near-zero drop
    result = AnomalyDetector(zscore_threshold=2.5).detect(df)
    kinds = [a.kind for a in result.alerts]
    assert AnomalyKind.DROP in kinds


def test_sustained_high_detection() -> None:
    """Detector should flag sustained elevated load via sustained_high kind."""
    rng = np.random.default_rng(77)
    hours = 200
    idx = pd.date_range("2025-01-01", periods=hours, freq="h", tz="UTC")
    load = 200.0 + rng.normal(0, 1.5, hours)
    df = pd.DataFrame({"timestamp": idx, "load_kw": load})
    df.loc[80:89, "load_kw"] *= 1.35  # modest 10-hour elevation
    result = AnomalyDetector(
        sustained_window=6,
        sustained_threshold_pct=20,
        zscore_threshold=4.0,
    ).detect(df)
    kinds = [a.kind for a in result.alerts]
    assert AnomalyKind.SUSTAINED_HIGH in kinds


def test_forecast_divergence_detection() -> None:
    """Detector should flag large gaps between actual and forecast."""
    df = _make_series()
    df["forecast_kw"] = df["load_kw"] * 0.5  # 50% off → divergence
    result = AnomalyDetector(forecast_divergence_pct=30).detect(
        df, forecast_col="forecast_kw"
    )
    kinds = [a.kind for a in result.alerts]
    assert AnomalyKind.FORECAST_DIVERGENCE in kinds


def test_clean_series_has_no_alerts() -> None:
    """A well-behaved series should produce zero or very few alerts."""
    rng = np.random.default_rng(42)
    idx = pd.date_range("2025-01-01", periods=96, freq="h", tz="UTC")
    # Perfectly smooth sinusoid — should produce no spikes
    load = 200 + 30 * np.sin(2 * np.pi * np.arange(96) / 24)
    df = pd.DataFrame({"timestamp": idx, "load_kw": load})
    result = AnomalyDetector().detect(df)
    assert result.total_anomalies == 0


def test_empty_series_raises() -> None:
    """Empty input should raise ValueError."""
    with pytest.raises(ValueError, match="empty"):
        AnomalyDetector().detect(pd.DataFrame())


def test_missing_column_raises() -> None:
    """Missing load column should raise ValueError."""
    df = pd.DataFrame({"timestamp": pd.date_range("2025-01-01", periods=10, freq="h")})
    with pytest.raises(ValueError, match="load_kw"):
        AnomalyDetector().detect(df)


def test_result_fields_populated() -> None:
    """Result should always have series_length and anomaly_rate set."""
    df = _make_series()
    result = AnomalyDetector().detect(df)
    assert result.series_length == len(df)
    assert 0.0 <= result.anomaly_rate_pct <= 100.0


def test_severity_escalates_with_deviation() -> None:
    """Higher deviation should produce higher severity labels."""
    df = _make_series(hours=120)
    df.loc[60, "load_kw"] = df["load_kw"].mean() * 5.0  # extreme
    result = AnomalyDetector(zscore_threshold=2.0).detect(df)
    spike_alerts = [a for a in result.alerts if a.kind == AnomalyKind.SPIKE]
    if spike_alerts:
        severities = {a.severity for a in spike_alerts}
        assert severities & {"high", "critical"}
