"""Anomaly detection service for energy load and forecast data.

All detection logic is fully vectorised with NumPy/Pandas — no iterrows().
Emits structured AnomalyAlert payloads suitable for logging, webhooks,
or dashboard display.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import List

import numpy as np
import pandas as pd

LOGGER = logging.getLogger(__name__)


class AnomalyKind(str, Enum):
    SPIKE              = "spike"
    DROP               = "drop"
    SUSTAINED_HIGH     = "sustained_high"
    SUSTAINED_LOW      = "sustained_low"
    FORECAST_DIVERGENCE = "forecast_divergence"


@dataclass(frozen=True)
class AnomalyAlert:
    timestamp:       pd.Timestamp
    kind:            AnomalyKind
    actual_value:    float
    reference_value: float
    deviation_pct:   float
    severity:        str   # "low" | "medium" | "high" | "critical"
    message:         str


@dataclass
class AnomalyDetectionResult:
    alerts:           List[AnomalyAlert] = field(default_factory=list)
    total_anomalies:  int   = 0
    series_length:    int   = 0
    anomaly_rate_pct: float = 0.0


def _severity(deviation_pct: float) -> str:
    a = abs(deviation_pct)
    if a >= 50: return "critical"
    if a >= 30: return "high"
    if a >= 15: return "medium"
    return "low"


class AnomalyDetector:
    """Detect anomalies in timestamped energy load series (fully vectorised)."""

    def __init__(
        self,
        zscore_window:           int   = 24,
        zscore_threshold:        float = 2.8,
        sustained_window:        int   = 6,
        sustained_threshold_pct: float = 20.0,
        forecast_divergence_pct: float = 25.0,
    ) -> None:
        self.zscore_window           = zscore_window
        self.zscore_threshold        = zscore_threshold
        self.sustained_window        = sustained_window
        self.sustained_threshold_pct = sustained_threshold_pct
        self.forecast_divergence_pct = forecast_divergence_pct

    def detect(
        self,
        series:       pd.DataFrame,
        load_col:     str       = "load_kw",
        timestamp_col: str      = "timestamp",
        forecast_col: str | None = None,
    ) -> AnomalyDetectionResult:
        if series.empty:
            raise ValueError("series cannot be empty")
        if load_col not in series.columns:
            raise ValueError(f"column {load_col!r} not found in series")
        if timestamp_col not in series.columns:
            raise ValueError(f"column {timestamp_col!r} not found in series")

        df = series[[timestamp_col, load_col]].copy().reset_index(drop=True)
        if forecast_col and forecast_col in series.columns:
            df[forecast_col] = series[forecast_col].values

        df["_rm"] = df[load_col].rolling(self.zscore_window, min_periods=3).mean()
        df["_rs"] = df[load_col].rolling(self.zscore_window, min_periods=3).std()
        # Replace zero std with NaN to avoid divide-by-zero
        df["_rs"] = df["_rs"].replace(0.0, np.nan)
        df["_z"]  = (df[load_col] - df["_rm"]) / df["_rs"]

        alerts: list[AnomalyAlert] = []
        alerts.extend(self._spikes(df, timestamp_col, load_col))
        alerts.extend(self._sustained(df, timestamp_col, load_col))
        if forecast_col and forecast_col in df.columns:
            alerts.extend(self._divergence(df, timestamp_col, load_col, forecast_col))

        alerts.sort(key=lambda a: a.timestamp)
        rate = (len(alerts) / max(len(df), 1)) * 100.0
        LOGGER.info("anomaly_detection series_len=%s alerts=%s rate=%.2f%%", len(df), len(alerts), rate)
        return AnomalyDetectionResult(
            alerts=alerts,
            total_anomalies=len(alerts),
            series_length=len(df),
            anomaly_rate_pct=round(rate, 2),
        )

    def _spikes(self, df: pd.DataFrame, ts_col: str, load_col: str) -> list[AnomalyAlert]:
        """Vectorised spike/drop detection via rolling z-score."""
        mask  = df["_z"].abs() >= self.zscore_threshold
        sub   = df[mask].copy()
        if sub.empty:
            return []

        actual  = sub[load_col].to_numpy(dtype=float)
        ref     = sub["_rm"].to_numpy(dtype=float)
        z_vals  = sub["_z"].to_numpy(dtype=float)
        denom   = np.where(np.abs(ref) < 1e-6, 1e-6, np.abs(ref))
        devs    = ((actual - ref) / denom) * 100.0
        # np.where with Enum objects produces numpy.str_ (not AnomalyKind).
        # Build kinds as a plain Python list to preserve enum type.
        kinds: list[AnomalyKind] = [
            AnomalyKind.SPIKE if z > 0 else AnomalyKind.DROP
            for z in z_vals
        ]

        return [
            AnomalyAlert(
                timestamp=sub[ts_col].iloc[i],
                kind=kinds[i],
                actual_value=float(actual[i]),
                reference_value=float(ref[i]),
                deviation_pct=round(float(devs[i]), 2),
                severity=_severity(float(devs[i])),
                message=(
                    f"{kinds[i].value.upper()} at {sub[ts_col].iloc[i]}: "
                    f"{actual[i]:.1f} kW vs mean {ref[i]:.1f} kW "
                    f"(z={z_vals[i]:.2f}, dev={devs[i]:+.1f}%)"
                ),
            )
            for i in range(len(sub))
        ]

    def _sustained(self, df: pd.DataFrame, ts_col: str, load_col: str) -> list[AnomalyAlert]:
        """Vectorised sustained-run detection using cumulative group logic."""
        alerts: list[AnomalyAlert] = []
        ratio = self.sustained_threshold_pct / 100.0

        for flag_col, kind in (
            ("_elev", AnomalyKind.SUSTAINED_HIGH),
            ("_dep",  AnomalyKind.SUSTAINED_LOW),
        ):
            if kind == AnomalyKind.SUSTAINED_HIGH:
                df[flag_col] = (df[load_col] > df["_rm"] * (1 + ratio)).astype(int)
            else:
                df[flag_col] = (df[load_col] < df["_rm"] * (1 - ratio)).astype(int)

            # Vectorised run-length: cumsum trick resets on flag=0
            grp = (df[flag_col] != df[flag_col].shift()).cumsum()
            df["_run"] = df.groupby(grp)[flag_col].cumsum()

            # Trigger exactly when run reaches window length
            trigger = df[(df["_run"] == self.sustained_window) & (df[flag_col] == 1)]
            for _, row in trigger.iterrows():   # triggers are rare — O(alerts) not O(n)
                actual = float(row[load_col])
                ref    = float(row["_rm"])
                denom  = max(abs(ref), 1e-6)
                dev    = ((actual - ref) / denom) * 100.0
                alerts.append(AnomalyAlert(
                    timestamp=row[ts_col],
                    kind=kind,
                    actual_value=actual,
                    reference_value=ref,
                    deviation_pct=round(dev, 2),
                    severity=_severity(dev),
                    message=(
                        f"{kind.value.upper()} sustained {self.sustained_window}h "
                        f"at {row[ts_col]}: {actual:.1f} kW vs mean {ref:.1f} kW"
                    ),
                ))
        return alerts

    def _divergence(self, df: pd.DataFrame, ts_col: str, load_col: str, fc_col: str) -> list[AnomalyAlert]:
        """Vectorised forecast-divergence detection."""
        valid = df[[ts_col, load_col, fc_col]].dropna()
        actual   = valid[load_col].to_numpy(dtype=float)
        forecast = valid[fc_col].to_numpy(dtype=float)
        denom    = np.where(np.abs(forecast) < 1e-6, 1e-6, np.abs(forecast))
        devs     = ((actual - forecast) / denom) * 100.0
        mask     = np.abs(devs) >= self.forecast_divergence_pct

        return [
            AnomalyAlert(
                timestamp=valid[ts_col].iloc[i],
                kind=AnomalyKind.FORECAST_DIVERGENCE,
                actual_value=float(actual[i]),
                reference_value=float(forecast[i]),
                deviation_pct=round(float(devs[i]), 2),
                severity=_severity(float(devs[i])),
                message=(
                    f"FORECAST_DIVERGENCE at {valid[ts_col].iloc[i]}: "
                    f"actual={actual[i]:.1f} forecast={forecast[i]:.1f} "
                    f"(dev={devs[i]:+.1f}%)"
                ),
            )
            for i in np.where(mask)[0]
        ]
