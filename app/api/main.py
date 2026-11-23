"""FastAPI entrypoint — production energy optimization platform."""

import logging
import secrets
import time
import uuid
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import AsyncIterator

import pandas as pd
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from app.core.config import get_settings
from app.core.context import request_id_var
from app.core.logging_config import configure_logging
from app.data.repository import InMemoryEnergyRepository
from app.models.schemas import (
    ErrorResponse,
    ForecastPoint,
    ForecastRequest,
    HealthResponse,
    OptimizationRequest,
    OptimizationResponse,
    OptimizationStep,
    ReadinessResponse,
)
from app.services.forecasting import ForecastingService
from app.services.optimization import OptimizationInput, OptimizationService
from app.api.websocket import anomaly_stream, forecast_stream
from app.api.metrics import (
    metrics_endpoint,
    FORECAST_REQUESTS,
    OPTIMIZE_REQUESTS,
    FORECAST_DURATION,
    OPTIMIZE_DURATION,
)

configure_logging()
LOGGER = logging.getLogger(__name__)
settings = get_settings()

_START_TIME = time.monotonic()
_VERSION = os.getenv("APP_VERSION", "0.0.0")
_RATE_FORECAST = os.getenv("RATE_LIMIT_FORECAST", "30")
_RATE_OPTIMIZE = os.getenv("RATE_LIMIT_OPTIMIZE", "10")

limiter = Limiter(key_func=get_remote_address, default_limits=[])


def _build_repository():
    """Return InMemoryEnergyRepository as default."""
    LOGGER.info("Using InMemoryEnergyRepository")
    return InMemoryEnergyRepository()


repository = _build_repository()
forecasting_service = ForecastingService()
optimization_service = OptimizationService()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup: seed demo data + expose repository on app.state. Shutdown: close pool."""
    LOGGER.info("startup version=%s env=%s", _VERSION, settings.environment)

    # Expose on app.state so WebSocket handlers can access it without circular imports
    app.state.repository = repository

    if isinstance(repository, InMemoryEnergyRepository):
        now = pd.Timestamp.now("UTC").floor("h")
        rows = [
            (now - timedelta(hours=i), float(120 + (i % 8) * 3))
            for i in range(200, 0, -1)
        ]
        repository.seed_demand(rows)
        LOGGER.info("startup: seeded %s demo demand rows", len(rows))

    LOGGER.info("startup: complete")
    yield

    LOGGER.info("shutdown: releasing resources")
    if hasattr(repository, "close"):
        repository.close()
    LOGGER.info("shutdown: complete")


# ── CORS ────────────────────────────────────────────────────────────────────────
# allow_credentials=True is incompatible with allow_origins=["*"].
# In production CORS_ORIGINS must be set to explicit origins.
# In development we allow all origins but disable credentials.
_cors_origins = [
    o.strip()
    for o in os.getenv("CORS_ORIGINS", "*").split(",")
    if o.strip()
]
_cors_credentials = settings.environment != "development" or "*" not in _cors_origins

# SEC-07 fix: warn loudly if wildcard origins are used with credentials
if _cors_credentials and "*" in _cors_origins:
    LOGGER.warning(
        "CORS misconfiguration: allow_credentials=True with wildcard origins is "
        "rejected by browsers. Set CORS_ORIGINS to explicit origins in production."
    )

app = FastAPI(
    title=settings.app_name,
    version=_VERSION,
    docs_url=None if settings.environment == "production" else "/docs",
    redoc_url=None if settings.environment == "production" else "/redoc",
    lifespan=lifespan,
)

# Set repository on app.state eagerly so WebSocket handlers can access it
app.state.repository = repository
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=_cors_credentials,
    allow_methods=["GET", "POST"],
    allow_headers=["x-api-key", "content-type", "accept"],
)


# ── Security Headers Middleware (SEC-12) ──────────────────────────────────────
@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    """Attach security headers to every HTTP response."""
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if settings.environment == "production":
        response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains; preload"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; frame-ancestors 'none'"
    )
    return response


# ── Middleware: request ID + HTTPS enforcement + API key auth + audit log ─────
# CRITICAL FIX: Single unified middleware (duplicates removed)
@app.middleware("http")
async def request_middleware(request: Request, call_next):
    """Unified middleware for tracing, HTTPS, auth, and audit logging.
    
    FIX-1: Removed duplicate middleware logic
    FIX-3: Added context variable initialization
    C-1: Uses constant-time comparison for API key
    """
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    request_id_var.set(request_id)  # FIX: Initialize context var for service layer
    request.state.request_id = request_id

    try:
        # HTTPS enforcement
        if settings.enforce_https:
            forwarded_proto = request.headers.get(
                "x-forwarded-proto", request.url.scheme
            )
            if forwarded_proto != "https":
                return JSONResponse(
                    status_code=400,
                    content=ErrorResponse(
                        error="HTTPS required",
                        code="HTTPS_REQUIRED",
                        request_id=request_id,
                    ).model_dump(),
                    headers={"x-request-id": request_id},
                )

        # API key authentication (C-1 FIX: constant-time comparison only)
        if settings.require_api_key and request.url.path in {"/forecast", "/optimize"}:
            provided_key = request.headers.get("x-api-key")
            expected_key = settings.api_key or ""

            # Use constant-time comparison to prevent timing attacks
            if not provided_key or not secrets.compare_digest(
                provided_key, expected_key
            ):
                LOGGER.warning(
                    "auth_failed path=%s ip=%s rid=%s",
                    request.url.path,
                    request.client.host if request.client else "unknown",
                    request_id,
                )
                return JSONResponse(
                    status_code=401,
                    content=ErrorResponse(
                        error="Unauthorized",
                        code="UNAUTHORIZED",
                        request_id=request_id,
                    ).model_dump(),
                    headers={"x-request-id": request_id},
                )

        response = await call_next(request)
        response.headers["x-request-id"] = request_id

        # Audit logging for critical endpoints
        if request.url.path in {"/forecast", "/optimize"}:
            LOGGER.info(
                "audit path=%s method=%s status=%s ip=%s rid=%s",
                request.url.path,
                request.method,
                response.status_code,
                request.client.host if request.client else "unknown",
                request_id,
            )
        return response

    except Exception:
        LOGGER.exception("unhandled_error path=%s rid=%s", request.url.path, request_id)
        return JSONResponse(
            status_code=500,
            content=ErrorResponse(
                error="An internal error occurred. Please contact support.",
                code="INTERNAL_ERROR",
                request_id=request_id,
            ).model_dump(),
            headers={"x-request-id": request_id},
        )


# ── Health ────────────────────────────────────────────────────────────────────
@app.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """Liveness probe. Always returns 200 if the process is running.
    
    FIX-4: Connection pool safety — ensures connection is returned in all paths
    """
    db_status = "not_configured"
    if hasattr(repository, "_pool"):
        conn = None
        try:
            conn = repository._pool.getconn()
            conn.cursor().execute("SELECT 1")
            db_status = "ok"
        except Exception:
            db_status = "unavailable"
        finally:
            if conn is not None:
                repository._pool.putconn(conn)
    elif isinstance(repository, InMemoryEnergyRepository):
        db_status = "in_memory"

    return HealthResponse(
        status="ok",
        version=_VERSION,
        db=db_status,
        uptime_seconds=round(time.monotonic() - _START_TIME, 1),
    )


# ── Readiness ─────────────────────────────────────────────────────────────────
@app.get("/readyz", response_model=ReadinessResponse)
def readiness() -> ReadinessResponse:
    """Readiness probe — Kubernetes gates traffic on this. Returns 503 if not ready.
    
    FIX-5: Connection pool safety — putconn in finally block
    """
    checks = {}

    if hasattr(repository, "_pool"):
        conn = None
        try:
            conn = repository._pool.getconn()
            conn.cursor().execute("SELECT 1")
            checks["db"] = "ok"
        except Exception as exc:
            checks["db"] = f"fail: {type(exc).__name__}"
        finally:
            if conn is not None:
                repository._pool.putconn(conn)
    else:
        checks["db"] = "ok"

    if not all(v == "ok" for v in checks.values()):
        raise HTTPException(status_code=503, detail={"ready": False, "checks": checks})

    return ReadinessResponse(ready=True, checks=checks)


# ── Forecast ──────────────────────────────────────────────────────────────────
@app.post("/forecast", response_model=list[ForecastPoint])
@limiter.limit(f"{_RATE_FORECAST}/minute")
def create_forecast(
    request: Request, payload: ForecastRequest
) -> list[ForecastPoint]:
    """Generate demand forecast. Persists input observations and forecast points.
    
    FIX-7: Removed duplicate error check
    FIX-6: Added datetime validation
    """
    if len(payload.load_kw) > settings.max_input_rows:
        raise HTTPException(
            status_code=413,
            detail=f"Input exceeds max rows ({settings.max_input_rows})",
        )

    # Validate and convert timestamps (FIX-6: explicit validation)
    frame = pd.DataFrame({"timestamp": payload.timestamps, "load_kw": payload.load_kw})
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], errors="coerce")
    if frame["timestamp"].isna().any():
        raise HTTPException(
            status_code=400,
            detail="Invalid timestamp format in input",
        )

    with FORECAST_DURATION.time():
        try:
            result = forecasting_service.forecast(frame=frame, horizon=payload.horizon)
            FORECAST_REQUESTS.labels(status="success").inc()
        except Exception:
            FORECAST_REQUESTS.labels(status="error").inc()
            raise

    points = [
        ForecastPoint(
            timestamp=result.timestamps.iloc[i],
            predicted_load=float(result.predictions[i]),
        )
        for i in range(payload.horizon)
    ]

    # Convert datetime objects properly before storing
    obs = [
        (
            ts if isinstance(ts, datetime) else pd.to_datetime(ts).to_pydatetime(),
            float(load),
        )
        for ts, load in zip(payload.timestamps, payload.load_kw)
    ]
    repository.store_demand(obs)
    repository.store_forecast([(p.timestamp, p.predicted_load) for p in points])
    return points


# ── Optimize ──────────────────────────────────────────────────────────────────
@app.post("/optimize", response_model=OptimizationResponse)
@limiter.limit(f"{_RATE_OPTIMIZE}/minute")
def optimize_dispatch(
    request: Request, payload: OptimizationRequest
) -> OptimizationResponse:
    """Run MILP battery dispatch optimization.
    
    FIX-8: Fixed metric recording order
    """
    with OPTIMIZE_DURATION.time():
        try:
            result = optimization_service.optimize(
                OptimizationInput(
                    demand_kw=payload.demand_kw,
                    prices_per_kwh=payload.prices_per_kwh,
                    battery_capacity_kwh=payload.battery_capacity_kwh,
                    max_charge_kw=payload.max_charge_kw,
                    max_discharge_kw=payload.max_discharge_kw,
                    initial_soc_kwh=payload.initial_soc_kwh,
                    charge_efficiency=payload.charge_efficiency,
                    discharge_efficiency=payload.discharge_efficiency,
                )
            )
            OPTIMIZE_REQUESTS.labels(status="success").inc()
        except Exception:
            OPTIMIZE_REQUESTS.labels(status="error").inc()
            raise

    steps = [
        OptimizationStep(
            interval=s.interval,
            demand_kw=s.demand_kw,
            grid_import_kw=s.grid_import_kw,
            battery_charge_kw=s.battery_charge_kw,
            battery_discharge_kw=s.battery_discharge_kw,
            state_of_charge_kwh=s.state_of_charge_kwh,
        )
        for s in result.steps
    ]

    # Persist grid import as audit trail — only if optimization produced steps
    if result.steps:
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        audit_obs = [
            (now + timedelta(hours=s.interval), s.grid_import_kw) for s in result.steps
        ]
        repository.store_demand(audit_obs)

    return OptimizationResponse(total_cost=result.total_cost, steps=steps)


# ── Metrics ───────────────────────────────────────────────────────────────────
@app.get("/metrics")
def metrics_handler():
    """Prometheus metrics endpoint.
    
    WARNING: Restrict access to internal networks via firewall.
    Consider adding rate limiting in production.
    """
    return metrics_endpoint(repository)


# ── WebSocket routes ──────────────────────────────────────────────────────────
app.add_api_websocket_route("/ws/forecast-stream", forecast_stream)
app.add_api_websocket_route("/ws/anomaly-stream", anomaly_stream)
