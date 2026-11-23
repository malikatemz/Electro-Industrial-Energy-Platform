"""WebSocket endpoints for real-time energy data streaming.

Routes:
    /ws/forecast-stream  — pulls live demand from repository, streams forecasts
    /ws/anomaly-stream   — accepts a load series, streams per-alert results

Both coroutines are registered directly on the FastAPI app via
add_api_websocket_route(). The repository is read from app.state.repository
which is set in the lifespan handler in main.py.

Auth: x-api-key header or ?api_key=... query param when REQUIRE_API_KEY=true.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from typing import Any

import numpy as np
import pandas as pd
from fastapi import WebSocket, WebSocketDisconnect

from app.core.config import get_settings
from app.services.anomaly import AnomalyDetector
from app.services.forecasting import ForecastingService

LOGGER = logging.getLogger(__name__)

_forecasting_service = ForecastingService()
_MIN_ROWS = 48  # ForecastingService.min_training_rows


def _auth_ws(websocket: WebSocket) -> bool:
    """Validate API key for WebSocket connections."""
    settings = get_settings()
    if not settings.require_api_key:
        return True
    key = (
        websocket.query_params.get("api_key")
        or websocket.headers.get("x-api-key")
    )
    # SEC-01 fix: use constant-time comparison to prevent timing side-channel
    return bool(key and secrets.compare_digest(key, settings.api_key))


def _synthetic_fallback(hours: int = 120, seed: int = 0) -> pd.DataFrame:
    """Synthetic load series — used only when repo has < _MIN_ROWS rows."""
    rng = np.random.default_rng(seed)
    now = pd.Timestamp.utcnow().floor("h")
    idx = pd.date_range(end=now, periods=hours, freq="h", tz="UTC")
    t = np.arange(hours)
    load = 200 + 40 * np.sin(2 * np.pi * t / 24) + rng.normal(0, 8, hours)
    return pd.DataFrame({"timestamp": idx, "load_kw": np.maximum(load, 10.0)})


def _frame_from_repo(repository: Any, limit: int = 200) -> tuple[pd.DataFrame, str]:
    """Build a DataFrame from repository demand history.

    Returns (frame, source) where source is 'live' or 'synthetic'.
    """
    rows = repository.fetch_recent_demand(limit=limit)
    if len(rows) >= _MIN_ROWS:
        df = pd.DataFrame(rows, columns=["timestamp", "load_kw"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
        df["load_kw"] = df["load_kw"].astype(float)
        return df, "live"

    LOGGER.warning(
        "ws/forecast-stream: repo has %s rows (need %s) — using synthetic fallback",
        len(rows), _MIN_ROWS,
    )
    return _synthetic_fallback(), "synthetic"


async def forecast_stream(websocket: WebSocket) -> None:
    """Stream rolling forecast updates from live repository data.

    Client sends config once after connect:
        {"horizon": 12, "interval_seconds": 5, "ticks": 20}

    Server streams:
        {
            "tick": 1,
            "generated_at": "2026-...",
            "horizon": 12,
            "source": "live" | "synthetic",
            "forecast": [{"timestamp": "...", "predicted_load": 213.4}, ...]
        }

    ticks=0 streams indefinitely until client disconnects.
    """
    await websocket.accept()

    if not _auth_ws(websocket):
        await websocket.send_json({"error": "Unauthorized"})
        await websocket.close(code=1008)
        return

    # Repository is set on app.state in the lifespan handler (main.py)
    repository = websocket.app.state.repository

    try:
        raw = await asyncio.wait_for(websocket.receive_text(), timeout=10.0)
        config: dict[str, Any] = json.loads(raw)
    except asyncio.TimeoutError:
        await websocket.send_json({"error": "Config timeout — send config within 10s"})
        await websocket.close()
        return
    except json.JSONDecodeError as exc:
        await websocket.send_json({"error": f"Invalid JSON: {exc}"})
        await websocket.close()
        return

    horizon   = max(1, min(int(config.get("horizon", 12)), 48))
    interval  = max(0.0, float(config.get("interval_seconds", 5)))
    max_ticks = int(config.get("ticks", 20))

    LOGGER.info(
        "ws/forecast-stream open horizon=%s interval=%s ticks=%s",
        horizon, interval, max_ticks,
    )

    tick = 0
    try:
        while max_ticks == 0 or tick < max_ticks:
            frame, source = _frame_from_repo(repository)
            result = _forecasting_service.forecast(frame=frame, horizon=horizon)

            await websocket.send_json({
                "tick": tick + 1,
                "generated_at": pd.Timestamp.utcnow().isoformat(),
                "horizon": horizon,
                "source": source,
                "forecast": [
                    {
                        "timestamp": result.timestamps.iloc[i].isoformat(),
                        "predicted_load": round(float(result.predictions[i]), 3),
                    }
                    for i in range(horizon)
                ],
            })
            tick += 1

            if interval > 0:
                await asyncio.sleep(interval)

    except WebSocketDisconnect:
        LOGGER.info("ws/forecast-stream disconnected after %s ticks", tick)
    except Exception as exc:
        LOGGER.exception("ws/forecast-stream error after tick %s: %s", tick, exc)
        try:
            await websocket.send_json({"error": "Internal server error"})
        except Exception:
            pass
    finally:
        LOGGER.info("ws/forecast-stream closed tick=%s", tick)


async def anomaly_stream(websocket: WebSocket) -> None:
    """Stream anomaly alerts for a submitted load series.

    Client sends payload once after connect:
        {
            "series": [{"timestamp": "...", "load_kw": 213.4}, ...],
            "zscore_threshold": 2.8
        }

    Server streams one message per alert:
        {
            "index": 0, "timestamp": "...", "kind": "spike",
            "actual_value": 340.1, "reference_value": 210.3,
            "deviation_pct": 61.7, "severity": "critical",
            "message": "SPIKE detected ..."
        }

    Final message:
        {"done": true, "total_anomalies": 3, "series_length": 168, "anomaly_rate_pct": 1.79}
    """
    await websocket.accept()

    if not _auth_ws(websocket):
        await websocket.send_json({"error": "Unauthorized"})
        await websocket.close(code=1008)
        return

    try:
        raw = await asyncio.wait_for(websocket.receive_text(), timeout=15.0)
        payload: dict[str, Any] = json.loads(raw)
    except asyncio.TimeoutError:
        await websocket.send_json({"error": "Payload timeout"})
        await websocket.close()
        return
    except json.JSONDecodeError as exc:
        await websocket.send_json({"error": f"Invalid JSON: {exc}"})
        await websocket.close()
        return

    series_data = payload.get("series", [])
    if not series_data:
        await websocket.send_json({"error": "series cannot be empty"})
        await websocket.close()
        return

    try:
        df = pd.DataFrame(series_data)
        df["timestamp"] = pd.to_datetime(df["timestamp"])
        df["load_kw"] = pd.to_numeric(df["load_kw"], errors="coerce")
        df = df.dropna(subset=["timestamp", "load_kw"]).reset_index(drop=True)
    except Exception as exc:
        await websocket.send_json({"error": f"Series parse error: {exc}"})
        await websocket.close()
        return

    if df.empty:
        await websocket.send_json({"error": "No valid rows after parsing"})
        await websocket.close()
        return

    zscore_threshold = float(payload.get("zscore_threshold", 2.8))
    detector = AnomalyDetector(zscore_threshold=zscore_threshold)

    LOGGER.info("ws/anomaly-stream open series_len=%s", len(df))

    result = None
    try:
        result = detector.detect(df)
        for i, alert in enumerate(result.alerts):
            ts = alert.timestamp
            await websocket.send_json({
                "index":           i,
                "timestamp":       ts.isoformat() if hasattr(ts, "isoformat") else str(ts),
                "kind":            alert.kind.value,
                "actual_value":    alert.actual_value,
                "reference_value": alert.reference_value,
                "deviation_pct":   alert.deviation_pct,
                "severity":        alert.severity,
                "message":         alert.message,
            })
            await asyncio.sleep(0.05)

        await websocket.send_json({
            "done":             True,
            "total_anomalies":  result.total_anomalies,
            "series_length":    result.series_length,
            "anomaly_rate_pct": result.anomaly_rate_pct,
        })

    except WebSocketDisconnect:
        LOGGER.info("ws/anomaly-stream client disconnected")
    except Exception as exc:
        LOGGER.exception("ws/anomaly-stream error: %s", exc)
        try:
            await websocket.send_json({"error": "Internal server error"})
        except Exception:
            pass
    finally:
        n = result.total_anomalies if result is not None else "n/a"
        try:
            await websocket.close()
        except Exception:
            pass
        LOGGER.info("ws/anomaly-stream closed alerts=%s", n)
