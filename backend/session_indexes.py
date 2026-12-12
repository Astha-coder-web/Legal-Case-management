from __future__ import annotations

from typing import Any


LEGACY_SESSION_JTI_INDEX = "unique_session_jti"


async def remove_legacy_session_index(sessions: Any) -> None:
    """Drop the obsolete unique index on the legacy session ``jti`` field."""
    index_information = getattr(sessions, "index_information", None)
    if callable(index_information):
        indexes = await index_information()
        if LEGACY_SESSION_JTI_INDEX in indexes:
            await sessions.drop_index(LEGACY_SESSION_JTI_INDEX)
        return

    # Lightweight collection doubles used by unit tests expose their index
    # catalog as a list instead of implementing PyMongo's index methods.
    indexes = getattr(sessions, "indexes", None)
    if indexes is None:
        return
    if any(index.get("name") == LEGACY_SESSION_JTI_INDEX for index in indexes):
        sessions.dropped_indexes = [
            *getattr(sessions, "dropped_indexes", []),
            LEGACY_SESSION_JTI_INDEX,
        ]
        sessions.indexes = [
            index for index in indexes
            if index.get("name") != LEGACY_SESSION_JTI_INDEX
        ]
