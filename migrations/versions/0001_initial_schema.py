"""Initial schema: demand_observations and forecast_points.

Revision ID: 0001_initial_schema
Revises: (none — baseline migration)
Create Date: 2026-05-02

Replaces the ad-hoc CREATE TABLE IF NOT EXISTS DDL that was previously
executed inline in PostgresEnergyRepository._ensure_schema().
That method will be removed once migrations are the authoritative
source of schema truth.
"""

from alembic import op
import sqlalchemy as sa

# Revision identifiers — used by Alembic
revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create tables and indexes."""

    op.execute("""
        CREATE TABLE IF NOT EXISTS demand_observations (
            id         BIGSERIAL PRIMARY KEY,
            ts         TIMESTAMPTZ NOT NULL,
            load_kw    DOUBLE PRECISION NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)

    op.execute("""
        CREATE TABLE IF NOT EXISTS forecast_points (
            id           BIGSERIAL PRIMARY KEY,
            ts           TIMESTAMPTZ NOT NULL,
            predicted_kw DOUBLE PRECISION NOT NULL,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)

    # Descending indexes for ORDER BY ts DESC queries (fetch_recent_demand)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_demand_ts
        ON demand_observations (ts DESC)
    """)

    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_forecast_ts
        ON forecast_points (ts DESC)
    """)


def downgrade() -> None:
    """Drop tables and indexes (destructive — data loss)."""
    op.execute("DROP INDEX IF EXISTS idx_forecast_ts")
    op.execute("DROP INDEX IF EXISTS idx_demand_ts")
    op.execute("DROP TABLE IF EXISTS forecast_points")
    op.execute("DROP TABLE IF EXISTS demand_observations")
