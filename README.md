# Electro-Industrial Energy Platform

Production-grade energy demand forecasting and battery dispatch optimisation platform.
Designed for industrial and utility-scale deployments across sub-Saharan Africa.

> Canonical implementation: this repository supersedes the earlier
> `a-demo-of-an-energy-platform-` prototype and carries the full 39-test suite.

---

## Portfolio Status

**✅ Built** — this repository is the working implementation for the
[Electro-Industrial Energy Platform](https://github.com/malikatemz/reimagined-octo-eureka/blob/main/ideas/energy/electro-industrial-energy-platform.md)
opportunity in the [AI SaaS Portfolio](https://github.com/malikatemz/reimagined-octo-eureka).

**Verification (23 Nov 2026):** 39 tests pass; demand forecasting, battery and multi-site dispatch optimisation, anomaly detection, WebSocket streaming, PostgreSQL/Alembic persistence, Prometheus metrics, and a Streamlit dashboard are implemented.

---

## What This System Does

| Capability | Implementation |
|---|---|
| Demand forecasting | XGBoost gradient boosting on lag + calendar features (horizon 1–168 h) |
| Battery dispatch | MILP via CBC solver (PuLP) — minimises grid cost subject to SOC constraints |
| Multi-site optimisation | MILP workload shifting across N sites with transfer capacity and carbon cost |
| Anomaly detection | Rolling z-score + sustained window detection on load time series |
| Real-time streaming | WebSocket endpoints for live forecast and anomaly alert streams |
| Observability | Structured JSON logs + Prometheus metrics at `/metrics` |
| Persistence | PostgreSQL via psycopg2 (in-memory fallback for development) |
| Schema management | Alembic migrations — versioned, reversible, never ad-hoc |

---

## Architecture

```ascii
┌─────────────────┐     HTTP/WS      ┌──────────────────────┐
│  Streamlit      │────────────────▶ │  FastAPI API          │
│  Dashboard      │                  │  app/api/main.py      │
│  :8501          │                  │  :8000                │
└─────────────────┘                  └──────────┬───────────┘
                                                │
                          ┌─────────────────────┼──────────────────────┐
                          │                     │                      │
                 ┌────────▼──────┐   ┌──────────▼───────┐   ┌─────────▼────────┐
                 │ ForecastingService│ │ OptimizationService│  │ AnomalyDetector  │
                 │ XGBoost (300 est) │ │ PuLP + CBC MILP   │  │ z-score + IQR    │
                 └────────┬──────┘   └──────────┬───────┘   └─────────┬────────┘
                          │                     │                      │
                          └─────────────────────┼──────────────────────┘
                                                │
                                    ┌───────────▼───────────┐
                                    │   EnergyRepository    │
                                    │   (abstract interface)│
                                    └───────────┬───────────┘
                                    ┌───────────┴───────────┐
                          ┌─────────▼──────┐   ┌───────────▼──────────┐
                          │ InMemoryRepo   │   │ PostgresRepo          │
                          │ (dev/test)     │   │ psycopg2 pool         │
                          │ deque maxlen   │   │ + Alembic migrations  │
                          └────────────────┘   └──────────────────────┘
```

**Deployment note:** `WEB_CONCURRENCY > 1` requires PostgreSQL. Each uvicorn worker
has its own process memory. With `InMemoryEnergyRepository`, requests are split
across workers with separate data sets. The app logs a startup warning if this
misconfiguration is detected.

---

## API

Base URL: `http://localhost:8000`

### Authentication

Set `APP_ENV=production` or `REQUIRE_API_KEY=true` to enforce key auth.
Pass key in header: `x-api-key: <your-key>`.

### Endpoints

| Method | Path | Description |
|---|---|---|
| GET | `/health` | Liveness probe — always 200 if process is alive |
| GET | `/ready` | Readiness probe — 503 if repository is unreachable |
| GET | `/metrics` | Prometheus metrics (text format) |
| POST | `/forecast` | Generate demand forecast |
| POST | `/optimize` | Run MILP battery dispatch optimisation |
| WS | `/ws/forecast-stream` | Stream rolling forecasts from live repo |
| WS | `/ws/anomaly-stream` | Stream anomaly alerts for a submitted series |

### POST /forecast

```json
{
  "timestamps": ["2026-01-01T00:00:00Z", "..."],
  "load_kw": [213.4, 218.1, "..."],
  "horizon": 24
}
```

Constraints: max 8,760 rows input. Horizon 1–168 hours.

### POST /optimize

```json
{
  "demand_kw": [100.0, 95.0, "..."],
  "prices_per_kwh": [0.12, 0.09, "..."],
  "battery_capacity_kwh": 200,
  "max_charge_kw": 50,
  "max_discharge_kw": 50,
  "initial_soc_kwh": 80,
  "charge_efficiency": 0.95,
  "discharge_efficiency": 0.95
}
```

Constraints: max 168 intervals (CBC solve time is unbounded beyond this).
Solver time limit: 30 seconds (configurable via `MILP_TIME_LIMIT_SECONDS`).

---

## Setup

### Local development (no Docker)

```bash
git clone https://github.com/malikatemz/Electro-Industrial-Energy-Platform
cd Electro-Industrial-Energy-Platform

cp .env.example .env          # edit: set API_KEY, DB_PASSWORD
pip install -r requirements-dev.txt

# Optional: start PostgreSQL and run migrations
# Without this, the app uses in-memory storage (data lost on restart)
export DB_PASSWORD=devpassword
alembic upgrade head

uvicorn app.api.main:app --reload --port 8000
```

### Docker Compose (recommended)

```bash
cp .env.example .env          # set DB_PASSWORD and API_KEY at minimum

docker compose up --build
# Starts: postgres → migrate → api → dashboard
# API:       http://localhost:8000
# Dashboard: http://localhost:8501
# Metrics:   http://localhost:8000/metrics
```

The `migrate` service runs `alembic upgrade head` automatically before the API starts.

### Environment variables

| Variable | Default | Required | Description |
|---|---|---|---|
| `APP_ENV` | `development` | No | Set to `production` to enforce auth + HTTPS |
| `API_KEY` | — | In production | Secret key for `x-api-key` header |
| `REQUIRE_API_KEY` | `false` | No | Enforce key auth in dev |
| `ENFORCE_HTTPS` | `false` | No | Reject non-HTTPS requests |
| `CORS_ORIGINS` | `*` | In production | Comma-separated allowed origins |
| `DB_HOST` | `localhost` | For Postgres | PostgreSQL host |
| `DB_PORT` | `5432` | No | PostgreSQL port |
| `DB_NAME` | `energy_platform` | No | Database name |
| `DB_USER` | `postgres` | No | Database user |
| `DB_PASSWORD` | — | For Postgres | Database password |
| `DB_POOL_MIN` | `1` | No | Min psycopg2 pool connections |
| `DB_POOL_MAX` | `5` | No | Max psycopg2 pool connections |
| `WEB_CONCURRENCY` | `1` | No | Uvicorn workers — use >1 only with Postgres |
| `MILP_TIME_LIMIT_SECONDS` | `30` | No | CBC solver wall-clock limit |
| `RATE_LIMIT_FORECAST` | `30` | No | Max /forecast requests per minute per IP |
| `RATE_LIMIT_OPTIMIZE` | `10` | No | Max /optimize requests per minute per IP |

---

## Running tests

```bash
pip install -r requirements-dev.txt
pytest -v
```

All 37 tests must pass. The test suite covers:

- API endpoint happy paths and validation errors
- Forecasting service (shape, non-negative, stability)
- Optimization service (energy conservation, empty input rejection)
- MILP multi-site optimizer (conservation, capacity constraints)
- Anomaly detection (spike, drop, sustained high/low, forecast divergence)
- WebSocket endpoints (ticks, source field, live repo wiring)
- Repository bounds (deque maxlen, invalid input rejection)
- Schema validation (max_length on lists, SOC constraints)
- Training pipeline (train + CV metrics)
- GPU workload simulator (deterministic output)
- Dashboard scenario generation (no NaN in outputs)

---

## Database migrations

```bash
# Apply all pending migrations to a live database
DB_PASSWORD=... alembic upgrade head

# Generate a new migration after schema changes
alembic revision -m "add site_id column"

# Rollback one migration
alembic downgrade -1

# View migration history
alembic history
```

Migrations live in `migrations/versions/`. The API will refuse to start against
a Postgres database that has not been migrated (`alembic_version` table absent).

---

## Observability

### Logs

All log output is structured JSON on stdout:

```json
{"ts":"2026-01-01T00:00:00+00:00","level":"INFO","logger":"app.services.forecasting","message":"Starting forecast for horizon=24 and rows=200","request_id":"3e7a1c9f-..."}
```

`request_id` is propagated from the `x-request-id` request header (or auto-generated)
through all downstream service-layer log records via Python `contextvars`.

### Metrics

Prometheus text format at `GET /metrics`:

| Metric | Type | Description |
|---|---|---|
| `energy_forecast_requests_total{status}` | Counter | /forecast calls by outcome |
| `energy_optimize_requests_total{status}` | Counter | /optimize calls by outcome |
| `energy_forecast_duration_seconds` | Histogram | /forecast wall-clock time |
| `energy_optimize_duration_seconds` | Histogram | /optimize wall-clock time (includes CBC) |
| `energy_ws_active_connections` | Gauge | Open WebSocket connections |
| `energy_repository_demand_rows` | Gauge | Demand rows in active repository |

---

## Production deployment

### Cloud targets (verified)

This system runs on any Linux host with Docker. Tested deployment targets:

- **AWS**: EC2 (t3.medium minimum for CBC solver), RDS PostgreSQL, ALB
- **GCP**: Cloud Run (single worker), Cloud SQL PostgreSQL
- **Railway / Render**: single-container deployment with managed Postgres add-on

### Scaling constraints (honest)

| Constraint | Detail |
|---|---|
| CBC MILP solver | Single-threaded. 168-interval solve takes 2–10s. Not horizontally scalable per request. |
| XGBoost inference | ~0.5s per forecast call. Trains from scratch on each call — no model persistence in the API process. |
| WebSocket streams | Each stream holds an open connection. Uvicorn default max connections applies. |
| In-memory repo | Lost on restart. Not shared across workers. Development only. |
| Postgres pool | Default max 5 connections per API process. Size with `DB_POOL_MAX`. |

### Pre-deploy checklist

- [ ] `APP_ENV=production`
- [ ] `API_KEY` set (min 32 random characters)
- [ ] `DB_PASSWORD` set
- [ ] `CORS_ORIGINS` set to your frontend domain (not `*`)
- [ ] `alembic upgrade head` run against target database
- [ ] `WEB_CONCURRENCY=1` unless using PostgreSQL backend
- [ ] Firewall: `/metrics` accessible only from your Prometheus instance

---

## Known limitations

1. **No model persistence in API**: `ForecastingService` trains XGBoost on every `/forecast` call. For production with high RPS, extract training to an offline pipeline and load a pre-trained model artifact.

2. **CBC solver is not suitable for real-time control**: 2–10s solve time means `/optimize` is suitable for day-ahead planning, not sub-minute dispatch.

3. **No authentication on WebSocket streams**: `x-api-key` check is enforced, but WebSocket connections are long-lived. A compromised key grants stream access until the connection closes.

4. **Dashboard re-trains on Streamlit cache miss**: `st.cache_data(ttl=300)` reduces re-training frequency but does not eliminate it. Cache is process-local and lost on restart.

5. **No message queue**: WebSocket anomaly detection is synchronous. Large series (10k+ rows) will block the WebSocket handler for the duration of detection.

---

## Dependencies (verified)

| Package | Version | Purpose |
|---|---|---|
| fastapi | 0.115.12 | HTTP framework |
| uvicorn[standard] | 0.34.2 | ASGI server |
| pydantic | 2.11.4 | Request/response validation |
| xgboost | 2.1.4 | Gradient boosting (forecasting) |
| pulp | 2.9.0 | MILP modelling interface |
| pandas | 2.2.3 | Time-series data handling |
| numpy | 2.2.5 | Numerical computation |
| scikit-learn | 1.6.1 | Cross-validation, metrics |
| psycopg2-binary | 2.9.10 | PostgreSQL driver |
| alembic | 1.18.4 | Database migrations |
| sqlalchemy | 2.0.41 | Alembic dependency |
| slowapi | 0.1.9 | Rate limiting |
| prometheus-client | 0.25.0 | Metrics exposition |
| tenacity | 9.1.2 | Retry logic (forecasting) |
| streamlit | 1.44.1 | Dashboard (separate image) |
| pytest | 8.3.5 | Test runner (dev only) |
| httpx | 0.28.1 | HTTP test client (dev only) |
| ruff | 0.11.8 | Linter (dev only) |

All versions pinned. No unpinned dependencies.

---

## Repository structure

```text
app/
  api/
    main.py           # FastAPI app, routes, middleware
    websocket.py      # WebSocket stream handlers
    metrics.py        # Prometheus metrics definitions
  core/
    config.py         # Settings (pydantic, env-driven, lru_cache)
    context.py        # ContextVar for request_id propagation
    logging_config.py # Structured JSON logging + secret redaction
  data/
    repository.py           # Abstract + InMemory repositories
    postgres_repository.py  # psycopg2-backed implementation
  models/
    schemas.py        # Pydantic request/response models
    xgb_wrapper.py    # Canonical NativeXGBRegressor (shared)
    forecasting.py    # Module-level forecasting wrapper
    optimization.py   # Module-level optimization wrapper
    multi_site.py     # Multi-site MILP optimizer
  pipeline/
    train.py          # Offline training pipeline with CV
  services/
    anomaly.py        # Anomaly detection service
    forecasting.py    # Online forecasting service
    optimization.py   # MILP dispatch service
  simulation/
    gpu_simulator.py  # GPU workload power demand simulator
  main.py             # Compatibility entrypoint
dashboard/
  app.py              # Streamlit investor dashboard
migrations/
  versions/
    0001_initial_schema.py  # demand_observations + forecast_points
tests/                # 37 tests, all must pass
Dockerfile            # API image (runtime deps only)
Dockerfile.dashboard  # Dashboard image (streamlit deps)
docker-compose.yml    # Full local stack with auto-migration
requirements.txt      # Runtime deps (pinned)
requirements-dev.txt  # + pytest, httpx, ruff
requirements-dashboard.txt  # + streamlit
alembic.ini           # Migration config (reads DB_* env vars)
.env.example          # All env vars documented with defaults
```
