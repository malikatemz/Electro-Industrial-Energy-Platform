"""Runtime configuration — single source of truth for all env-driven settings."""

from __future__ import annotations

import os
from functools import lru_cache

from pydantic import BaseModel, Field


class Settings(BaseModel):
    """Validated application settings. All values come from environment variables."""

    app_name: str = "Electro-Industrial Energy Platform"
    environment: str = "development"

    # Forecasting constraints
    forecast_horizon_default: int = Field(default=24, ge=1, le=168)
    max_input_rows: int = Field(default=10_000, ge=1)
    max_list_length: int = Field(default=8_760, ge=1)  # 1 year of hourly data

    # Auth
    require_api_key: bool = False
    api_key: str | None = None
    enforce_https: bool = False

    # Optimization
    milp_time_limit_seconds: int = Field(default=30, ge=5, le=300)

    # CORS
    cors_origins: list[str] = ["*"]
    cors_allow_headers: list[str] = ["x-api-key", "content-type", "accept"]

    # XGBoost
    xgb_nthread: int = Field(default=os.cpu_count() or 4, ge=1)

    # Database
    database_url: str | None = None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached, validated application settings.
    
    FIX-9: Removed duplicate config definitions (lines 15-27 in original).
    Settings are now defined once and reused.
    """
    environment = os.getenv("APP_ENV", "development")
    require_api_key = os.getenv("REQUIRE_API_KEY", "false").lower() == "true"
    enforce_https = os.getenv("ENFORCE_HTTPS", "false").lower() == "true"
    api_key = os.getenv("API_KEY")
    database_url = os.getenv("DATABASE_URL")

    if environment == "production":
        require_api_key = True
        enforce_https = True
        if not api_key:
            raise RuntimeError(
                "API_KEY must be set in production (APP_ENV=production)"
            )

    cors_origins_raw = os.getenv("CORS_ORIGINS", "*")
    cors_origins = [o.strip() for o in cors_origins_raw.split(",") if o.strip()]

    # API-06 fix: tighten CORS headers in production
    cors_headers = (
        ["x-api-key", "content-type", "accept"]
        if environment == "production"
        else ["*"]
    )

    return Settings(
        environment=environment,
        require_api_key=require_api_key,
        api_key=api_key,
        enforce_https=enforce_https,
        database_url=database_url,
        cors_origins=cors_origins,
        cors_allow_headers=cors_headers,
        milp_time_limit_seconds=int(os.getenv("MILP_TIME_LIMIT_SECONDS", "30")),
        xgb_nthread=int(os.getenv("XGB_NTHREAD", str(os.cpu_count() or 4))),
    )
