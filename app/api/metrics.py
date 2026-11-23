"""Prometheus metrics for the energy platform API.

Exposes a /metrics endpoint in Prometheus text format (exposition format 0.0.4).
Uses prometheus_client 0.25.x — a real, widely-deployed Python library.

Metrics exposed:
  energy_forecast_requests_total{status}    — counter
  energy_optimize_requests_total{status}    — counter
  energy_forecast_duration_seconds          — histogram
  energy_optimize_duration_seconds          — histogram
  energy_repository_demand_rows             — gauge (sampled at scrape time)

Scrape interval: configure your Prometheus instance to scrape /metrics every 15s.
"""

from __future__ import annotations

import time
import logging
from functools import wraps
from typing import Callable

from prometheus_client import (
    Counter,
    Gauge,
    Histogram,
    CONTENT_TYPE_LATEST,
    generate_latest,
    CollectorRegistry,
    REGISTRY,
)
from fastapi import Request
from fastapi.responses import Response

LOGGER = logging.getLogger(__name__)

# ── Metric definitions (module-level singletons) ──────────────────────────────

FORECAST_REQUESTS = Counter(
    "energy_forecast_requests_total",
    "Total /forecast requests",
    labelnames=["status"],  # "success" | "error" | "rate_limited"
)

OPTIMIZE_REQUESTS = Counter(
    "energy_optimize_requests_total",
    "Total /optimize requests",
    labelnames=["status"],
)

FORECAST_DURATION = Histogram(
    "energy_forecast_duration_seconds",
    "Wall-clock time for /forecast to return",
    buckets=[0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0],
)

OPTIMIZE_DURATION = Histogram(
    "energy_optimize_duration_seconds",
    "Wall-clock time for /optimize to return (CBC solve time included)",
    buckets=[0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0],
)

WS_ACTIVE_CONNECTIONS = Gauge(
    "energy_ws_active_connections",
    "Number of currently open WebSocket connections",
)

REPOSITORY_DEMAND_ROWS = Gauge(
    "energy_repository_demand_rows",
    "Current number of demand observations in the active repository",
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def record_request(counter: Counter, duration_hist: Histogram):
    """Decorator factory: records request count and duration for a route handler."""
    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args, **kwargs):
            start = time.perf_counter()
            try:
                result = fn(*args, **kwargs)
                counter.labels(status="success").inc()
                return result
            except Exception:
                counter.labels(status="error").inc()
                raise
            finally:
                duration_hist.observe(time.perf_counter() - start)
        return wrapper
    return decorator


def update_repo_gauge(repository) -> None:
    """Update the demand row gauge from the active repository.

    Called at scrape time from the /metrics endpoint — not on every request
    to avoid adding overhead to the hot path.
    """
    try:
        rows = repository.fetch_recent_demand(limit=1)
        # For in-memory repo we can get the actual count; for Postgres
        # fetch_recent_demand(limit=1) just confirms liveness.
        if hasattr(repository, '_demand_data'):
            REPOSITORY_DEMAND_ROWS.set(len(repository._demand_data))
        else:
            # Postgres: gauge is 1 if queryable, 0 if not
            REPOSITORY_DEMAND_ROWS.set(1 if rows is not None else 0)
    except Exception as exc:
        LOGGER.warning("metrics: failed to sample repository rows: %s", exc)
        REPOSITORY_DEMAND_ROWS.set(-1)


# ── Route handler ─────────────────────────────────────────────────────────────

def metrics_endpoint(request: Request) -> Response:
    """Prometheus scrape endpoint — returns metrics in text exposition format."""
    from app.api.main import repository
    update_repo_gauge(repository)
    return Response(
        content=generate_latest(REGISTRY),
        media_type=CONTENT_TYPE_LATEST,
    )
