"""Centralised async MongoDB connection management.

Usage
-----
In FastAPI lifespan:
    await db.connect()
    ...
    await db.disconnect()

In route dependencies:
    from backend.database import get_db, get_reminders_db, get_attachments_bucket
"""
from __future__ import annotations

import logging
from typing import Any

from gridfs import AsyncGridFSBucket
from pymongo import ASCENDING, AsyncMongoClient
from pymongo.errors import ConnectionFailure, ServerSelectionTimeoutError

from backend import config

logger = logging.getLogger(__name__)

_client: AsyncMongoClient | None = None
_database: Any = None
_reminders_database: Any = None
_attachments_bucket: AsyncGridFSBucket | None = None


async def connect() -> None:
    """Create the MongoDB client and verify connectivity."""
    global _client, _database, _reminders_database, _attachments_bucket

    _client = AsyncMongoClient(
        config.MONGODB_URI,
        tz_aware=True,
        serverSelectionTimeoutMS=10_000,
        connectTimeoutMS=10_000,
        socketTimeoutMS=30_000,
        maxPoolSize=50,
        minPoolSize=5,
        retryWrites=True,
        retryReads=True,
    )

    try:
        await _client.admin.command("ping")
        logger.info("MongoDB connection established.")
    except (ConnectionFailure, ServerSelectionTimeoutError) as exc:
        await _client.close()
        raise RuntimeError(
            f"Could not connect to MongoDB at startup: {exc}"
        ) from exc

    _database = _client[config.MONGODB_DATABASE]
    _reminders_database = _client[config.MONGODB_REMINDERS_DATABASE]
    _attachments_bucket = AsyncGridFSBucket(
        _database, bucket_name="case_attachments"
    )

    await _create_indexes()


async def _create_indexes() -> None:
    """Idempotently create all required indexes."""
    db = _database
    rdb = _reminders_database

    # users
    await db.users.create_index(
        [("email", ASCENDING)], unique=True, name="unique_user_email"
    )

    # sessions
    await db.sessions.create_index(
        [("access_jti", ASCENDING)], unique=True, name="unique_session_access_jti"
    )
    await db.sessions.create_index(
        [("refresh_token_hash", ASCENDING)], name="session_refresh_token_hash"
    )
    await db.sessions.create_index(
        [("user_id", ASCENDING)], name="session_user_id"
    )
    await db.sessions.create_index(
        [("absolute_expires_at", ASCENDING)],
        expireAfterSeconds=0,
        name="expire_sessions_absolute",
    )

    # cases
    await db.cases.create_index(
        [("user_id", ASCENDING), ("hearing_at", ASCENDING)],
        name="user_case_hearings",
    )
    await db.cases.create_index(
        [("user_id", ASCENDING), ("created_at", ASCENDING)],
        name="user_cases_created",
    )
    await db.cases.create_index(
        [("user_id", ASCENDING), ("status", ASCENDING)],
        name="user_cases_status",
    )

    # clients
    await db.clients.create_index(
        [("user_id", ASCENDING), ("name", ASCENDING)], name="user_clients"
    )
    await db.clients.create_index(
        [("user_id", ASCENDING), ("created_at", ASCENDING)],
        name="user_clients_created",
    )
    await db.profiles.create_index(
        [("owner_id", ASCENDING), ("deleted_at", ASCENDING)],
        name="owner_profiles",
    )
    await db.profile_invitations.create_index(
        [("profile_id", ASCENDING), ("owner_id", ASCENDING)],
        name="profile_memberships",
    )
    await db.profile_invitations.create_index(
        [("token", ASCENDING)],
        unique=True,
        sparse=True,
        name="unique_profile_invitation_token",
    )

    # payments
    await db.payments.create_index(
        [("user_id", ASCENDING), ("created_at", ASCENDING)],
        name="user_payments_created",
    )
    await db.payments.create_index(
        [("user_id", ASCENDING), ("status", ASCENDING)],
        name="user_payments_status",
    )
    await db.payments.create_index(
        [("razorpay_order_id", ASCENDING)],
        sparse=True,
        name="razorpay_order_id",
    )
    await db.payments.create_index(
        [("razorpay_payment_id", ASCENDING)],
        sparse=True,
        name="razorpay_payment_id",
    )

    # reminders
    await rdb.reminders.create_index(
        [("status", ASCENDING), ("hearing_at", ASCENDING)],
        name="scheduled_reminders",
    )
    await rdb.reminders.create_index(
        [("user_id", ASCENDING), ("status", ASCENDING)],
        name="user_fired_reminders",
    )
    await rdb.reminders.create_index(
        [("case_id", ASCENDING)], name="reminder_case_id"
    )

    # webhook events (idempotency)
    await db.webhook_events.create_index(
        [("event_id", ASCENDING)], unique=True, name="unique_webhook_event_id"
    )

    # attachments metadata (Cloudinary)
    await db.attachments.create_index(
        [("user_id", ASCENDING), ("case_id", ASCENDING)],
        name="user_case_attachments",
    )
    await db.attachments.create_index(
        [("cloudinary_public_id", ASCENDING)],
        sparse=True,
        name="cloudinary_public_id",
    )

    # audit log
    await db.audit_log.create_index(
        [("user_id", ASCENDING), ("created_at", ASCENDING)],
        name="audit_user_time",
    )

    logger.info("MongoDB indexes verified.")


async def disconnect() -> None:
    """Close the MongoDB client cleanly."""
    global _client
    if _client is not None:
        await _client.close()
        logger.info("MongoDB connection closed.")
        _client = None


def get_db() -> Any:
    if _database is None:
        raise RuntimeError("Database not initialised. Call database.connect() first.")
    return _database


def get_reminders_db() -> Any:
    if _reminders_database is None:
        raise RuntimeError("Reminders database not initialised.")
    return _reminders_database


def get_attachments_bucket() -> AsyncGridFSBucket:
    if _attachments_bucket is None:
        raise RuntimeError("Attachments bucket not initialised.")
    return _attachments_bucket
