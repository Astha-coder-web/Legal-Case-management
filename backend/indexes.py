from __future__ import annotations

from typing import Any

from pymongo import ASCENDING


USER_PAYMENT_INDEX_KEYS = [
    ("user_id", ASCENDING),
    ("created_at", ASCENDING),
]


async def ensure_user_payment_index(collection: Any) -> None:
    """Reuse an equivalent legacy index before creating the named index."""
    index_information = getattr(collection, "index_information", None)
    if callable(index_information):
        indexes = await index_information()
        existing_indexes = indexes.values() if isinstance(indexes, dict) else indexes
        for index in existing_indexes:
            if list(index.get("key", ())) != USER_PAYMENT_INDEX_KEYS:
                continue
            if (
                index.get("unique", False)
                or index.get("sparse", False)
                or index.get("hidden", False)
                or index.get("partialFilterExpression") is not None
                or index.get("expireAfterSeconds") is not None
            ):
                continue
            collation = index.get("collation")
            if collation and collation.get("locale") != "simple":
                continue
            return

    await collection.create_index(
        USER_PAYMENT_INDEX_KEYS,
        name="user_payments_created",
    )
