"""Timezone-safe datetime helpers.

Rules enforced throughout the application:
- All timestamps stored in MongoDB are UTC (timezone-aware).
- The original IANA timezone name is stored alongside each datetime so it
  can be preserved when the record is edited.
- Conversion to local time happens only for display / reminder text.
- Never silently replace a stored timezone with the browser's current timezone.
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class InvalidTimezone(ValueError):
    """Raised when an IANA timezone name cannot be resolved."""


def require_utc(dt: datetime) -> datetime:
    """Return dt converted to UTC, raising if it has no timezone info."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(
            "Datetime must include timezone information. "
            "Send an ISO-8601 string with a UTC offset, e.g. '2026-07-01T10:00:00+05:30'."
        )
    return dt.astimezone(timezone.utc)


def validate_iana_timezone(name: str) -> str:
    """Return the name unchanged if valid, otherwise raise InvalidTimezone."""
    name = name.strip()
    if not name:
        raise InvalidTimezone("Timezone name must not be empty.")
    try:
        ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise InvalidTimezone(
            f"{name!r} is not a recognised IANA timezone name."
        ) from exc
    return name


def to_local(dt: datetime, timezone_name: str) -> datetime:
    """Convert a UTC datetime to the given IANA timezone."""
    tz = ZoneInfo(timezone_name)
    return dt.astimezone(tz)


def hearing_display_fields(hearing_at: datetime, timezone_name: str) -> dict[str, str]:
    """Return pre-computed display fields stored on case/reminder documents.

    These fields exist so the frontend and email templates can display hearing
    times without re-computing timezone conversions.
    """
    local = to_local(hearing_at, timezone_name)
    return {
        "hearing_date": local.date().isoformat(),
        "hearing_time": local.strftime("%H:%M"),
        "hearing_day": local.strftime("%A"),
        "hearing_timezone": timezone_name,
    }


def now_utc() -> datetime:
    """Return the current UTC time (timezone-aware)."""
    return datetime.now(timezone.utc)
