"""Structlog configuration. Call `setup_logging()` once at process start.

Without this, structlog uses its unconfigured defaults (plain print-style
output, no level filtering). Here we get level filtering via `CT_LOG_LEVEL`
and a renderer chosen by `CT_LOG_FORMAT`: `console` (colored, human-readable)
for local dev, `json` (one object per line) for containers/prod so logs are
machine-parseable by whatever ships them.
"""

from __future__ import annotations

import logging
import os

import structlog

_CONFIGURED = False


def setup_logging() -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return

    level_name = os.getenv("CT_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    fmt = os.getenv("CT_LOG_FORMAT", "console").lower()

    # Route stdlib logging (asyncpg, aiogram, uvicorn) through structlog too.
    logging.basicConfig(format="%(message)s", level=level)

    shared = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    renderer = (
        structlog.processors.JSONRenderer()
        if fmt == "json"
        else structlog.dev.ConsoleRenderer()
    )

    structlog.configure(
        processors=[*shared, renderer],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
    _CONFIGURED = True
