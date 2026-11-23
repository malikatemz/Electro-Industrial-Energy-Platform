"""Structured JSON logging with secret redaction and request ID correlation."""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone


# LOG-01 fix: patterns to scrub from log output before writing
_REDACT_PATTERNS = [
    (re.compile(r'("x-api-key"\s*:\s*")([^"]+)(")', re.IGNORECASE), r'\1[REDACTED]\3'),
    (re.compile(r'(api[_-]?key[":\s=]+)([A-Za-z0-9+/=_\-]{8,})', re.IGNORECASE), r'\1[REDACTED]'),
    (re.compile(r'(password[":\s=]+)([^\s,"}{]+)', re.IGNORECASE), r'\1[REDACTED]'),
    (re.compile(r'(Authorization:\s*Bearer\s+)([A-Za-z0-9._\-]+)', re.IGNORECASE), r'\1[REDACTED]'),
]


def _redact(text: str) -> str:
    """Scrub known secret patterns from a log string."""
    for pattern, replacement in _REDACT_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class RequestIdFilter(logging.Filter):
    """M7 fix: inject request_id from context variable into every log record.

    This means all log lines emitted by service-layer code (ForecastingService,
    OptimizationService, etc.) automatically carry the request_id set by the
    HTTP middleware, enabling full request correlation without changing service
    function signatures.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        from app.core.context import request_id_var
        record.request_id = request_id_var.get("-")
        return True


class JsonFormatter(logging.Formatter):
    """Structured JSON formatter with secret redaction and request ID support."""

    def format(self, record: logging.LogRecord) -> str:
        message = _redact(record.getMessage())
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": message,
            "request_id": getattr(record, "request_id", "-"),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, separators=(",", ":"))


def configure_logging(level: int = logging.INFO) -> None:
    """Configure application-wide structured logging with redaction and request ID.

    Args:
        level: Logging level to apply to the root logger.
    """
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RequestIdFilter())
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level)
    root.addHandler(handler)
    # Silence noisy third-party loggers
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("pulp").setLevel(logging.WARNING)
