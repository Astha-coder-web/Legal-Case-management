from __future__ import annotations

import logging
from typing import Any

from bson import BSON
from pymongo.errors import PyMongoError

logger = logging.getLogger(__name__)
MAX_CACHE_ENTRIES = 200
MAX_CACHE_DOCUMENT_BYTES = 32 * 1024


async def store_bounded_cache(
    collection: Any,
    key: dict[str, Any],
    document: dict[str, Any],
) -> bool:
    if len(BSON.encode(document)) > MAX_CACHE_DOCUMENT_BYTES:
        return False
    await collection.update_one(key, {"$set": document}, upsert=True)
    try:
        overflow = await collection.count_documents({}) - MAX_CACHE_ENTRIES
        if overflow > 0:
            oldest = await collection.find({}).sort("expires_at", 1).limit(overflow).to_list(length=overflow)
            ids = [item["_id"] for item in oldest if "_id" in item]
            if ids:
                await collection.delete_many({"_id": {"$in": ids}})
    except PyMongoError as error:
        logger.info("Dictionary cache trim deferred error_type=%s", type(error).__name__)
    return True
