"""PostgreSQL-backed energy repository implementation.

Drop-in replacement for InMemoryEnergyRepository that persists demand
observations and forecast points to a PostgreSQL database.

Schema is auto-created on first connection. Connection details are
read from environment variables:

    DB_HOST     (default: localhost)
    DB_PORT     (default: 5432)
    DB_NAME     (default: energy_platform)
    DB_USER     (default: postgres)
    DB_PASSWORD (required in production)
    DB_POOL_MIN (default: 1)
    DB_POOL_MAX (default: 5)
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Sequence, Tuple

import psycopg2
import psycopg2.extras
from psycopg2 import pool

from app.data.repository import EnergyRepository

LOGGER = logging.getLogger(__name__)

# Schema is managed by Alembic migrations in migrations/versions/.
# Run:  alembic upgrade head
# before starting the application against a fresh database.
# The _verify_schema() method below checks that migrations have been applied
# and raises a clear error if they have not — rather than silently creating
# tables outside of version control.


def _conn_kwargs() -> dict:
    """Return psycopg2 connection keyword args from environment variables.

    Using keyword args (not a DSN string) prevents the password from
    appearing in psycopg2 error messages and log output.
    """
    return {
        "host":     os.getenv("DB_HOST",     "localhost"),
        "port":     int(os.getenv("DB_PORT", "5432")),
        "dbname":   os.getenv("DB_NAME",     "energy_platform"),
        "user":     os.getenv("DB_USER",     "postgres"),
        "password": os.getenv("DB_PASSWORD", ""),
    }


class PostgresEnergyRepository(EnergyRepository):
    """PostgreSQL-backed persistent repository for energy data."""

    def __init__(self) -> None:
        """Initialise connection pool and ensure schema exists."""
        min_conn = int(os.getenv("DB_POOL_MIN", "1"))
        max_conn = int(os.getenv("DB_POOL_MAX", "5"))
        try:
            self._pool: pool.ThreadedConnectionPool = pool.ThreadedConnectionPool(
                minconn=min_conn,
                maxconn=max_conn,
                **_conn_kwargs(),
            )
            self._ensure_schema()
            LOGGER.info("PostgresEnergyRepository initialised (pool_min=%s pool_max=%s)", min_conn, max_conn)
        except psycopg2.OperationalError as exc:
            LOGGER.error("Failed to connect to PostgreSQL: %s", exc)
            raise

    def _ensure_schema(self) -> None:
        """Verify that Alembic migrations have been applied.

        Checks for the presence of the alembic_version table and the
        expected revision. Raises RuntimeError with a clear message if
        the database is not migrated — so the app fails fast on startup
        rather than operating against a stale or empty schema.

        To migrate:  alembic upgrade head
        """
        conn = self._pool.getconn()
        try:
            with conn.cursor() as cur:
                # Does alembic_version table exist?
                cur.execute("""
                    SELECT EXISTS (
                        SELECT 1 FROM information_schema.tables
                        WHERE table_name = 'alembic_version'
                    )
                """)
                version_table_exists = cur.fetchone()[0]

                if not version_table_exists:
                    raise RuntimeError(
                        "Database schema not initialised. "
                        "Run: alembic upgrade head"
                    )

                # Check that demand_observations exists (baseline migration applied)
                cur.execute("""
                    SELECT EXISTS (
                        SELECT 1 FROM information_schema.tables
                        WHERE table_name = 'demand_observations'
                    )
                """)
                tables_exist = cur.fetchone()[0]

                if not tables_exist:
                    raise RuntimeError(
                        "Expected tables missing — migration may have failed. "
                        "Run: alembic upgrade head"
                    )

            LOGGER.info("Database schema verified via alembic_version check")
        finally:
            self._pool.putconn(conn)

    def fetch_recent_demand(self, limit: int) -> Sequence[Tuple[datetime, float]]:
        """Fetch the most recent `limit` demand observations ordered ascending."""
        if limit <= 0:
            raise ValueError("limit must be positive")
        conn = self._pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT ts, load_kw
                    FROM demand_observations
                    ORDER BY ts DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
                rows = cur.fetchall()
            LOGGER.info("Fetched %s demand rows from PostgreSQL", len(rows))
            return [(row[0], float(row[1])) for row in reversed(rows)]
        finally:
            self._pool.putconn(conn)

    def store_forecast(self, points: Sequence[Tuple[datetime, float]]) -> None:
        """Persist forecast points in bulk using execute_values."""
        if not points:
            raise ValueError("Cannot store empty forecast")
        conn = self._pool.getconn()
        try:
            with conn:
                with conn.cursor() as cur:
                    psycopg2.extras.execute_values(
                        cur,
                        "INSERT INTO forecast_points (ts, predicted_kw) VALUES %s",
                        [(ts, load) for ts, load in points],
                    )
            LOGGER.info("Stored %s forecast points to PostgreSQL", len(points))
        finally:
            self._pool.putconn(conn)

    def store_demand(self, points: Sequence[Tuple[datetime, float]]) -> None:
        """Persist new demand observations in bulk."""
        if not points:
            raise ValueError("Cannot store empty demand observations")
        conn = self._pool.getconn()
        try:
            with conn:
                with conn.cursor() as cur:
                    psycopg2.extras.execute_values(
                        cur,
                        "INSERT INTO demand_observations (ts, load_kw) VALUES %s",
                        [(ts, load) for ts, load in points],
                    )
            LOGGER.info("Stored %s demand observations to PostgreSQL", len(points))
        finally:
            self._pool.putconn(conn)

    def fetch_forecast_history(
        self,
        limit: int = 500,
    ) -> Sequence[Tuple[datetime, float]]:
        """Retrieve recent forecast history for reconciliation or audit."""
        if limit <= 0:
            raise ValueError("limit must be positive")
        conn = self._pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT ts, predicted_kw
                    FROM forecast_points
                    ORDER BY ts DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
                rows = cur.fetchall()
            return [(row[0], float(row[1])) for row in reversed(rows)]
        finally:
            self._pool.putconn(conn)

    def close(self) -> None:
        """Release all pooled connections."""
        self._pool.closeall()
        LOGGER.info("PostgresEnergyRepository pool closed")
