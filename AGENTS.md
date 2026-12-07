# AGENTS.md

Energy demand forecasting and battery-dispatch optimisation platform: a FastAPI
API (XGBoost forecasting, PuLP/CBC MILP dispatch, anomaly detection, WebSocket
streams, Prometheus metrics) plus a Streamlit dashboard. Target runtime is Python
3.11; CI also runs 3.12. Dependencies are pinned in `requirements*.txt`. There is
no `pyproject.toml`, `Makefile`, pre-commit config, or pytest/ruff config file —
the commands below are the whole toolchain.

## Layout

| Path | Purpose |
|---|---|
| `app/api/main.py` | FastAPI app, routes, auth/security and request-id middleware, lifespan startup seeding |
| `app/api/websocket.py` | `/ws/forecast-stream` and `/ws/anomaly-stream` handlers |
| `app/api/metrics.py` | Prometheus counters, histograms, gauges |
| `app/core/config.py` | Env-driven `Settings` behind `get_settings()` (`lru_cache`) |
| `app/core/logging_config.py` | Structured JSON logging with secret redaction |
| `app/core/context.py` | `request_id` contextvar used by all log records |
| `app/data/repository.py` | Abstract repository + `InMemoryEnergyRepository` (bounded deque) |
| `app/data/postgres_repository.py` | psycopg2 `ThreadedConnectionPool` repository |
| `app/models/` | Pydantic schemas, `NativeXGBRegressor` (`xgb_wrapper.py`, canonical), model-level wrappers, multi-site MILP |
| `app/services/` | Forecasting, battery optimisation, anomaly detection services |
| `app/pipeline/train.py` | Offline training pipeline with time-series CV, plus CLI |
| `app/simulation/gpu_simulator.py` | Synthetic GPU workload power-demand simulator |
| `dashboard/app.py` | Streamlit dashboard; `dashboard/streamlit_app.py` and `app/main.py` are thin compatibility shims |
| `migrations/`, `alembic.ini` | Raw-SQL Alembic migrations (`target_metadata = None`) |
| `tests/` | 39 pytest tests; `tests/conftest.py` puts the repo root on `sys.path` |
| `dev_loop.py` | Dev helper script — currently broken, see Gotchas |
| `.github/workflows/` | `ci.yml` (tests, lint, Docker smoke), `security.yml` (Bandit, detect-secrets, pip-audit, Trivy), `codeql.yml` |

## Commands

Setup:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt   # runtime deps + pytest, httpx, ruff, streamlit
cp .env.example .env                  # optional: the in-memory repo needs no DB
```

Test and lint:

```bash
pytest -q                              # 39 tests, ~7 s, no external services needed
pytest -v                              # form used by CI
ruff check app/ tests/ --select E,F,W,I --ignore E501   # exact CI lint command
```

The lint command is not currently clean: main has 32 violations (8 I001,
8 F401, 7 W293, 3 E402, 3 E701, 2 F841, 1 F811). No formatter is configured.

Run:

```bash
uvicorn app.api.main:app --reload --port 8000     # API
streamlit run dashboard/app.py --server.port 8501 # dashboard
python -m app.pipeline.train --data data.csv --model-out artifacts/demand_model.joblib
```

The training CSV needs `timestamp` and `load_kw` columns; the run also writes a
`<model>.sha256` signature file used by the pipeline's integrity check.

Migrations (`upgrade`/`downgrade` need a reachable PostgreSQL configured via `DB_*`):

```bash
DB_PASSWORD=... alembic upgrade head
alembic revision -m "describe change"
alembic downgrade -1
```

Containers:

```bash
docker compose up --build     # postgres -> migrate -> api :8000 -> dashboard :8501
docker build -t energy-platform-api .
docker build -f Dockerfile.dashboard -t energy-platform-dashboard .
```

## Conventions

- Most modules open with `from __future__ import annotations` and use type
  hints, dataclasses for inputs/results, and module/function docstrings; match
  the file you are editing.
- Tests are plain pytest functions in `tests/test_*.py` with descriptive
  assertions; add tests there instead of introducing new frameworks.
- Shared settings live in `app/core/config.py` behind `get_settings()`, but
  some modules read env vars directly (`DB_*` in `postgres_repository.py`,
  `RATE_LIMIT_*`/`APP_VERSION` in `app/api/main.py`,
  `MILP_TIME_LIMIT_SECONDS` in `app/models/multi_site.py`). Because
  `get_settings()` is cached, call `get_settings.cache_clear()` after changing
  env vars in a process (the autouse fixture in `tests/conftest.py` does this).
- Schema changes go through a new Alembic revision in `migrations/versions/`;
  the API refuses to start against an unmigrated Postgres database.
- Pin exact dependency versions in `requirements.txt`, `requirements-dev.txt`,
  or `requirements-dashboard.txt` (`requirements-dev.txt` includes streamlit
  1.40.2; the dashboard image pins 1.44.1).

## Gotchas

- The readiness route is `/readyz`. `README.md`, the `docker-compose.yml` API
  healthcheck, and the Docker smoke test in `ci.yml` still use `/ready`, which
  returns 404 — expect those checks to fail until the references are fixed.
- `python dev_loop.py` fails with `SyntaxError: from __future__ imports must
  occur at the beginning of the file`: the file contains an old copy of the
  module above the current one. The `run-tests` job in `security.yml` calls it
  after pytest and therefore fails. Use `pytest` directly.
- Auth is `x-api-key`, enforced when `APP_ENV=production` or
  `REQUIRE_API_KEY=true`; production also forces HTTPS and requires `API_KEY`.
  WebSocket handlers accept the key via the `api_key` query parameter or the
  `x-api-key` header.
- Without `DB_*` settings the app uses `InMemoryEnergyRepository` seeded with
  200 demo rows at startup, lost on restart. `WEB_CONCURRENCY > 1` is only safe
  with PostgreSQL; with the in-memory repo each worker has separate data.
- Request limits: `/forecast` accepts at most 8,760 input rows and horizon
  1–168 h; `/optimize` accepts at most 168 intervals with a CBC solve limit of
  `MILP_TIME_LIMIT_SECONDS` (default 30 s).
- `README.md`, `PRODUCTION.md`, and `code_map.json` are partly stale (test
  counts, the `/ready` path, some pinned versions). Trust the code, the
  `requirements*.txt` files, and this document over those.
