"""Tests for FastAPI endpoints."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.api.main import app, settings

client = TestClient(app)


def test_health_endpoint() -> None:
    """Health endpoint should return service-ok signal."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_forecast_endpoint_happy_path() -> None:
    """Forecast endpoint should return requested horizon length."""
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    timestamps = [(now - timedelta(hours=i)).isoformat() for i in range(120, 0, -1)]
    payload = {
        "timestamps": timestamps,
        "load_kw": [120 + (i % 12) for i in range(120)],
        "horizon": 12,
    }
    response = client.post("/forecast", json=payload)
    assert response.status_code == 200
    assert len(response.json()) == 12


def test_optimize_endpoint_happy_path() -> None:
    """Optimization endpoint should return dispatch steps and total cost."""
    payload = {
        "demand_kw": [100] * 24,
        "prices_per_kwh": [0.12] * 24,
        "battery_capacity_kwh": 200,
        "max_charge_kw": 50,
        "max_discharge_kw": 50,
        "initial_soc_kwh": 80,
        "charge_efficiency": 0.95,
        "discharge_efficiency": 0.95,
    }
    response = client.post("/optimize", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert "total_cost" in body
    assert len(body["steps"]) == 24


def test_forecast_validation_error() -> None:
    """Forecast endpoint should reject negative loads."""
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    payload = {
        "timestamps": [(now - timedelta(hours=i)).isoformat() for i in range(60, 0, -1)],
        "load_kw": [100] * 59 + [-1],
        "horizon": 12,
    }
    response = client.post("/forecast", json=payload)
    assert response.status_code == 422


def test_forecast_requires_api_key_when_enabled() -> None:
    """Forecast endpoint should reject requests without API key when enabled."""
    original_require = settings.require_api_key
    original_key = settings.api_key
    settings.require_api_key = True
    settings.api_key = "test-key"
    try:
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        payload = {
            "timestamps": [(now - timedelta(hours=i)).isoformat() for i in range(80, 0, -1)],
            "load_kw": [110 + (i % 8) for i in range(80)],
            "horizon": 6,
        }
        response = client.post("/forecast", json=payload)
        assert response.status_code == 401
    finally:
        settings.require_api_key = original_require
        settings.api_key = original_key


def test_forecast_requires_https_when_enforced() -> None:
    """Forecast endpoint should reject plaintext scheme when HTTPS is enforced."""
    original_enforce = settings.enforce_https
    settings.enforce_https = True
    try:
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        payload = {
            "timestamps": [(now - timedelta(hours=i)).isoformat() for i in range(80, 0, -1)],
            "load_kw": [115 + (i % 6) for i in range(80)],
            "horizon": 6,
        }
        response = client.post("/forecast", json=payload)
        assert response.status_code == 400
    finally:
        settings.enforce_https = original_enforce
