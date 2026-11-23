"""Tests for WebSocket streaming endpoints."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.api.main import app


@pytest.fixture(scope="module")
def lifespan_client():
    """M6 fix: TestClient with lifespan enabled so app.state.repository is seeded."""
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c


# Module-level client for non-lifespan-dependent tests (anomaly stream, etc.)
client = TestClient(app)


def _load_series(hours: int = 120) -> list[dict]:
    """Build a synthetic load series payload."""
    idx = pd.date_range("2025-01-01", periods=hours, freq="h", tz="UTC")
    t = np.arange(hours)
    load = 200 + 30 * np.sin(2 * np.pi * t / 24) + np.random.default_rng(5).normal(0, 5, hours)
    return [
        {"timestamp": str(idx[i]), "load_kw": float(load[i])}
        for i in range(hours)
    ]


def test_forecast_stream_returns_ticks(lifespan_client) -> None:
    """WebSocket forecast stream should return the requested number of ticks."""
    with lifespan_client.websocket_connect("/ws/forecast-stream") as ws:
        ws.send_json({"horizon": 4, "interval_seconds": 0, "ticks": 3})
        messages = [ws.receive_json() for _ in range(3)]

    assert len(messages) == 3
    for i, msg in enumerate(messages):
        assert msg["tick"] == i + 1
        assert len(msg["forecast"]) == 4
        for point in msg["forecast"]:
            assert "timestamp" in point
            assert point["predicted_load"] >= 0


def test_forecast_stream_forecast_shape(lifespan_client) -> None:
    """Each streamed forecast should match the requested horizon."""
    with lifespan_client.websocket_connect("/ws/forecast-stream") as ws:
        ws.send_json({"horizon": 8, "interval_seconds": 0, "ticks": 1})
        msg = ws.receive_json()
    assert len(msg["forecast"]) == 8


def test_anomaly_stream_clean_series() -> None:
    """Anomaly stream should report done with low anomaly rate for a clean series."""
    series = _load_series(hours=96)
    # Make it very clean — perfectly smooth sinusoid
    idx = pd.date_range("2025-01-01", periods=96, freq="h", tz="UTC")
    t = np.arange(96)
    load = [float(200 + 30 * float(np.sin(2 * np.pi * t[i] / 24))) for i in range(96)]
    clean = [{"timestamp": str(idx[i]), "load_kw": load[i]} for i in range(96)]

    with client.websocket_connect("/ws/anomaly-stream") as ws:
        ws.send_json({"series": clean})
        messages = []
        while True:
            msg = ws.receive_json()
            messages.append(msg)
            if msg.get("done"):
                break

    summary = messages[-1]
    assert summary["done"] is True
    assert summary["series_length"] == 96
    assert summary["total_anomalies"] == 0


def test_anomaly_stream_detects_injected_spike() -> None:
    """Anomaly stream should detect a deliberately injected spike."""
    series = _load_series(hours=120)
    series[60]["load_kw"] = 9999.0  # obvious spike

    with client.websocket_connect("/ws/anomaly-stream") as ws:
        ws.send_json({"series": series, "zscore_threshold": 2.5})
        messages = []
        while True:
            msg = ws.receive_json()
            messages.append(msg)
            if msg.get("done"):
                break

    summary = messages[-1]
    assert summary["total_anomalies"] >= 1
    alert_messages = [m for m in messages if not m.get("done")]
    kinds = [m["kind"] for m in alert_messages]
    assert "spike" in kinds


def test_anomaly_stream_empty_series_returns_error() -> None:
    """Anomaly stream should return an error message for empty series."""
    with client.websocket_connect("/ws/anomaly-stream") as ws:
        ws.send_json({"series": []})
        msg = ws.receive_json()
    assert "error" in msg

def test_forecast_stream_source_field_present(lifespan_client) -> None:
    """Forecast stream messages must include a source field (live or synthetic)."""
    with lifespan_client.websocket_connect("/ws/forecast-stream") as ws:
        ws.send_json({"horizon": 4, "interval_seconds": 0, "ticks": 1})
        msg = ws.receive_json()
    assert "source" in msg
    assert msg["source"] in ("live", "synthetic")


def test_forecast_stream_uses_repo_when_seeded() -> None:
    """When the app is started with lifespan (seeds repo), stream source should be live."""
    from datetime import datetime, timedelta, timezone
    from fastapi.testclient import TestClient as TC
    from app.api.main import app as _app

    # Use lifespan=True so startup seeds the in-memory repository
    with TC(_app, raise_server_exceptions=True) as lifespan_client:
        with lifespan_client.websocket_connect("/ws/forecast-stream") as ws:
            ws.send_json({"horizon": 4, "interval_seconds": 0, "ticks": 1})
            msg = ws.receive_json()

    assert msg["source"] == "live"
    assert len(msg["forecast"]) == 4
