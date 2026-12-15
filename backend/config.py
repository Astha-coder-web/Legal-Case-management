"""Centralised configuration loaded from environment variables.

All application settings are defined here. No other module should read
os.getenv() directly – import from this module instead.
"""
from __future__ import annotations

import os
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import dotenv_values, load_dotenv

# ---------------------------------------------------------------------------
# Load .env file from the directory that contains this module
# ---------------------------------------------------------------------------
_backend_dir = Path(__file__).parent
_backend_env_file = _backend_dir / ".env"
_process_env_names = set(os.environ)
_backend_env_values = dotenv_values(_backend_env_file)
load_dotenv(_backend_env_file)
for _name, _value in dotenv_values(_backend_dir / "razorpay.env").items():
    if (
        _name
        and _name.startswith(("RAZORPAY_", "CASE_CREATION_RAZORPAY_", "PAYMENT_"))
        and _value
        and _name not in _process_env_names
        and not _backend_env_values.get(_name)
    ):
        os.environ[_name] = _value


def _require(name: str) -> str:
    value = os.getenv(name, "")
    if not value:
        raise RuntimeError(
            f"Required environment variable {name!r} is not set. "
            "Copy backend/.env.example to backend/.env and fill in the values."
        )
    return value


def _int(name: str, default: int) -> int:
    raw = os.getenv(name, "")
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise RuntimeError(
            f"Environment variable {name!r} must be an integer, got {raw!r}."
        ) from None


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() == "true"


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------
APP_ENV: str = os.getenv("APP_ENV", "development")
DEBUG: bool = _bool("DEBUG", APP_ENV == "development")

# ---------------------------------------------------------------------------
# MongoDB
# ---------------------------------------------------------------------------
MONGODB_URI: str = os.getenv("MONGODB_URI", "")
MONGODB_DATABASE: str = os.getenv("MONGODB_DATABASE", "LegalCases")
MONGODB_REMINDERS_DATABASE: str = os.getenv(
    "MONGODB_REMINDERS_DATABASE", "AllRemainders"
)

# ---------------------------------------------------------------------------
# Firebase Cloud Messaging
# ---------------------------------------------------------------------------
FIREBASE_SERVICE_ACCOUNT_FILE: str = os.getenv("FIREBASE_SERVICE_ACCOUNT_FILE", "")
FIREBASE_PROJECT_ID: str = os.getenv("FIREBASE_PROJECT_ID", "")

# ---------------------------------------------------------------------------
# JWT / Authentication
# ---------------------------------------------------------------------------
JWT_SECRET: str = os.getenv("JWT_SECRET", "")
JWT_ALGORITHM: str = "HS256"

ACCESS_TOKEN_EXPIRE_MINUTES: int = _int("ACCESS_TOKEN_EXPIRE_MINUTES", 30)
REFRESH_TOKEN_EXPIRE_DAYS: int = _int("REFRESH_TOKEN_EXPIRE_DAYS", 30)
SESSION_ABSOLUTE_EXPIRE_DAYS: int = _int("SESSION_ABSOLUTE_EXPIRE_DAYS", 90)

# Cookie
COOKIE_NAME_ACCESS: str = "legalsmart_session"
COOKIE_NAME_REFRESH: str = "legalsmart_refresh"
COOKIE_SECURE: bool = _bool("COOKIE_SECURE", False)
COOKIE_SAMESITE: str = os.getenv("COOKIE_SAMESITE", "lax")
COOKIE_DOMAIN: str | None = os.getenv("COOKIE_DOMAIN") or None

# CSRF
CSRF_HEADER: str = "X-CSRF-Token"

# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------
CORS_ORIGINS: list[str] = [
    origin.strip()
    for origin in os.getenv(
        "CORS_ORIGINS",
        os.getenv(
            "FRONTEND_ORIGINS",
            "http://localhost:5173,http://127.0.0.1:5173",
        ),
    ).split(",")
    if origin.strip()
]

# ---------------------------------------------------------------------------
# Cloudinary
# ---------------------------------------------------------------------------
CLOUDINARY_CLOUD_NAME: str = os.getenv("CLOUDINARY_CLOUD_NAME", "")
CLOUDINARY_API_KEY: str = os.getenv("CLOUDINARY_API_KEY", "")
CLOUDINARY_API_SECRET: str = os.getenv("CLOUDINARY_API_SECRET", "")
CLOUDINARY_SECURE: bool = _bool("CLOUDINARY_SECURE", True)
CLOUDINARY_FOLDER: str = os.getenv("CLOUDINARY_FOLDER", "legalsmart")

# File upload limits (MB, converted to bytes)
MAX_IMAGE_SIZE_MB: int = _int("MAX_IMAGE_SIZE_MB", 10)
MAX_DOCUMENT_SIZE_MB: int = _int("MAX_DOCUMENT_SIZE_MB", 25)
MAX_IMAGE_SIZE_BYTES: int = MAX_IMAGE_SIZE_MB * 1024 * 1024
MAX_DOCUMENT_SIZE_BYTES: int = MAX_DOCUMENT_SIZE_MB * 1024 * 1024

ALLOWED_IMAGE_TYPES: set[str] = {"image/jpeg", "image/png", "image/webp"}
ALLOWED_IMAGE_EXTENSIONS: set[str] = {".jpg", ".jpeg", ".png", ".webp"}

ALLOWED_DOCUMENT_TYPES: set[str] = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
ALLOWED_DOCUMENT_EXTENSIONS: set[str] = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".pdf",
    ".docx",
}

# Magic-byte signatures for server-side file validation
FILE_SIGNATURES: dict[bytes, str] = {
    b"\xff\xd8\xff": "image/jpeg",
    b"\x89PNG\r\n\x1a\n": "image/png",
    b"RIFF": "image/webp",   # RIFF....WEBP
    b"%PDF": "application/pdf",
    b"PK\x03\x04": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}

# ---------------------------------------------------------------------------
# Razorpay
# ---------------------------------------------------------------------------
RAZORPAY_KEY_ID: str = os.getenv("RAZORPAY_KEY_ID", "")
RAZORPAY_KEY_SECRET: str = os.getenv("RAZORPAY_KEY_SECRET", "")
RAZORPAY_WEBHOOK_SECRET: str = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")
RAZORPAY_MODE: str = os.getenv("RAZORPAY_MODE", "test")

PAYMENT_DEFAULT_CURRENCY: str = os.getenv("PAYMENT_DEFAULT_CURRENCY", "INR")
PAYMENT_WEBHOOK_TOLERANCE_SECONDS: int = _int(
    "PAYMENT_WEBHOOK_TOLERANCE_SECONDS", 300
)

# ---------------------------------------------------------------------------
# Reminders / Scheduler
# ---------------------------------------------------------------------------
REMINDER_POLL_INTERVAL_SECONDS: int = _int("REMINDER_POLL_INTERVAL_SECONDS", 30)
REMINDER_MAX_RETRIES: int = _int("REMINDER_MAX_RETRIES", 3)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO").upper()

# ---------------------------------------------------------------------------
# Frontend / Backend URLs
# ---------------------------------------------------------------------------
FRONTEND_URL: str = os.getenv("FRONTEND_URL", "http://localhost:5173")
PUBLIC_APP_URL: str = os.getenv("PUBLIC_APP_URL", "")
WIKIMEDIA_USER_AGENT: str = os.getenv("WIKIMEDIA_USER_AGENT", "")
BACKEND_URL: str = os.getenv("BACKEND_URL", "http://127.0.0.1:8000")

# ---------------------------------------------------------------------------
# Startup validation
# (called explicitly from lifespan so errors surface at startup, not lazily)
# ---------------------------------------------------------------------------

def validate() -> None:
    """Raise RuntimeError for any configuration that would prevent startup."""
    errors: list[str] = []

    if not MONGODB_URI:
        errors.append("MONGODB_URI must be set.")
    if not JWT_SECRET:
        errors.append("JWT_SECRET must be set.")
    if len(JWT_SECRET) < 32:
        errors.append("JWT_SECRET must be at least 32 characters long.")

    # Validate cookie SameSite value
    if COOKIE_SAMESITE not in {"lax", "strict", "none"}:
        errors.append(
            f"COOKIE_SAMESITE must be 'lax', 'strict', or 'none', got {COOKIE_SAMESITE!r}."
        )

    if errors:
        raise RuntimeError(
            "LegalSmart startup configuration errors:\n"
            + "\n".join(f"  • {e}" for e in errors)
        )
