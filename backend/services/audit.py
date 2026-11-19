"""Audit log service.

Writes important events to the audit_log collection.  Failures are logged but
never allowed to interrupt the primary request.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from bson import ObjectId

logger = logging.getLogger(__name__)


async def log_event(
    database: Any,
    *,
    event: str,
    user_id: ObjectId | None = None,
    details: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> None:
    """Write a single audit event.  Never raises."""
    try:
        doc = {
            "event": event,
            "user_id": user_id,
            "created_at": datetime.now(timezone.utc),
            "details": details or {},
            "ip_address": ip_address,
        }
        await database.audit_log.insert_one(doc)
    except Exception as exc:
        logger.error("audit_log write failed for event=%s: %s", event, exc)
