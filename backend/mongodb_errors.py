from __future__ import annotations

import logging
import re
from typing import Any

from fastapi import Request, status
from fastapi.responses import JSONResponse
from pymongo.errors import PyMongoError

logger = logging.getLogger("backend.main")

_STORAGE_QUOTA_MESSAGE = (
    "MongoDB storage is over its limit. Sign-in and database changes are "
    "temporarily unavailable until the storage quota is increased."
)

_DUPLICATE_KEY_RE = re.compile(r"(?i)(dup key:\s*)(?:\{[^}]*\}|[^\r\n]+)")
_SENSITIVE_VALUE_RE = re.compile(
    r"(?i)\b(email|session(?:_id|_token)?|password|token)\s*[:=]\s*"
    r"(?:\"[^\"]*\"|'[^']*'|[^,\s}]+)"
)


def redact_mongo_error_message(message: str) -> str:
    """Remove duplicate-key documents and common credential fields from Mongo errors."""
    redacted = _DUPLICATE_KEY_RE.sub(r"\1<redacted>", str(message))
    return _SENSITIVE_VALUE_RE.sub(lambda match: f"{match.group(1)}=<redacted>", redacted)


async def handle_mongodb_error(request: Request, error: PyMongoError) -> JSONResponse:
    """Log safe operation context and return a generic database service error."""
    operation_context: Any = getattr(request.state, "mongo_operation", {})
    if not isinstance(operation_context, dict):
        operation_context = {}

    error_code = getattr(error, "code", None)
    if error_code is None:
        details = getattr(error, "details", None)
        if isinstance(details, dict):
            error_code = details.get("code")

    logger.error(
        "MongoDB operation failed collection=%s operation=%s error_code=%s error_type=%s",
        operation_context.get("collection", "unknown"),
        operation_context.get("operation", "unknown"),
        error_code if error_code is not None else "unknown",
        type(error).__name__,
    )
    detail = "A database operation failed. Refresh the record list before retrying."
    error_message = str(error).casefold()
    if error_code == 8000 and ("space quota" in error_message or "writes are blocked" in error_message):
        detail = _STORAGE_QUOTA_MESSAGE

    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": detail},
    )
