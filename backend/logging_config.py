"""Structured logging configuration for LegalSmart.

Call configure_logging() once during application startup.
"""
from __future__ import annotations

import logging
import sys
import uuid


def configure_logging(level: str = "INFO") -> None:
    """Configure root logger with a consistent structured format."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)

    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(numeric_level)

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.setLevel(numeric_level)
    # Avoid duplicate handlers when re-initialising in tests
    root.handlers.clear()
    root.addHandler(handler)

    # Suppress noisy third-party loggers
    for noisy in ("pymongo", "apscheduler", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_request_id() -> str:
    return str(uuid.uuid4())
