# Dockerfile — API image only (runtime deps, no dashboard, no test deps)
#
# Build:   docker build -t energy-platform-api .
# Run:     docker run --env-file .env -p 8000:8000 energy-platform-api
#
# IMPORTANT — multi-worker + in-memory repo:
#   WEB_CONCURRENCY > 1 requires a real PostgreSQL backend (DB_HOST + DB_PASSWORD).
#   With only in-memory repo, set WEB_CONCURRENCY=1.
#   The app logs a startup warning if >1 worker is used without a DB config.

# ── Build stage ───────────────────────────────────────────────────────────────
FROM python:3.11-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /build

# Install only runtime deps (not dev, not streamlit)
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
 && pip install --no-cache-dir -r requirements.txt

# ── Runtime stage ─────────────────────────────────────────────────────────────
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

# Non-root user
RUN groupadd -r energyapp && useradd -r -g energyapp -d /app energyapp

WORKDIR /app

# Copy installed packages from builder
COPY --from=builder /usr/local/lib/python3.11 /usr/local/lib/python3.11
COPY --from=builder /usr/local/bin /usr/local/bin

# Copy only API application code — NOT dashboard, tests, or dev tools
COPY --chown=energyapp:energyapp app ./app
COPY --chown=energyapp:energyapp migrations ./migrations
COPY --chown=energyapp:energyapp alembic.ini ./alembic.ini

USER energyapp

EXPOSE 8000

# Liveness: always returns 200 if process is alive
# Readiness: /ready checks repository connectivity
HEALTHCHECK --interval=30s --timeout=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"

# C7 fix: default to 1 worker. Set WEB_CONCURRENCY > 1 only with PostgreSQL backend.
CMD ["sh", "-c", "uvicorn app.api.main:app --host 0.0.0.0 --port 8000 --workers ${WEB_CONCURRENCY:-1}"]
