from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from pymongo import AsyncMongoClient

from backend.legal_data import ensure_legal_data_indexes

load_dotenv(Path(__file__).resolve().parents[1] / ".env")


async def open_legal_database() -> tuple[AsyncMongoClient, Any]:
    uri = os.getenv("MONGODB_URI", "").strip()
    if not uri:
        raise RuntimeError("MONGODB_URI must be configured in backend/.env")
    client = AsyncMongoClient(uri, tz_aware=True, serverSelectionTimeoutMS=10_000)
    await client.admin.command("ping")
    database = client[os.getenv("MONGODB_DATABASE", "LegalCases")]
    await ensure_legal_data_indexes(database)
    return client, database
