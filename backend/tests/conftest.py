"""Shared pytest fixtures for LegalSmart backend tests.

All tests run against in-memory fakes — no real MongoDB or external services
are required.
"""
from __future__ import annotations

import os
import re
from contextlib import asynccontextmanager
from types import SimpleNamespace

# Keep tests isolated from developer and production credentials in local .env files.
for name, value in {
    "PYTHON_DOTENV_DISABLED": "true",
    "APP_ENV": "development",
    "JWT_SECRET": "test-secret-that-is-at-least-32-characters-long",
    "MONGODB_URI": "mongodb://localhost/test",
    "AUTH_COOKIE_SECURE": "false",
    "FRONTEND_ORIGINS": "http://localhost:5173,http://127.0.0.1:5173",
    "CORS_ORIGINS": "http://localhost:5173,http://127.0.0.1:5173",
    "FRONTEND_URL": "http://localhost:5173",
    "BACKEND_URL": "http://127.0.0.1:8000",
    "PUBLIC_APP_URL": "http://localhost:5173",
    "CLOUDINARY_CLOUD_NAME": "",
    "CLOUDINARY_API_KEY": "",
    "CLOUDINARY_API_SECRET": "",
    "FIREBASE_SERVICE_ACCOUNT_FILE": "",
    "FIREBASE_PROJECT_ID": "",
    "GOOGLE_TRANSLATE_API_KEY": "",
    "LIBRETRANSLATE_URL": "",
    "LIBRETRANSLATE_API_KEY": "",
    "RAZORPAY_KEY_ID": "",
    "RAZORPAY_KEY_SECRET": "",
    "RAZORPAY_WEBHOOK_SECRET": "",
    "RAZORPAY_MODE": "test",
    "RAZORPAY_ENVIRONMENT": "test",
    "RAZORPAY_ACCOUNT_MODE": "multi_lawyer",
    "RAZORPAY_ROUTE_ENABLED": "false",
    "RAZORPAYX_CREDENTIAL_ENCRYPTION_KEY": "",
    "CASE_CREATION_PRICE_PAISE": "",
    "CASE_CREATION_RAZORPAY_KEY_ID": "",
    "CASE_CREATION_RAZORPAY_KEY_SECRET": "",
    "CASE_CREATION_RAZORPAY_WEBHOOK_SECRET": "",
    "CASE_CREATION_RAZORPAY_ENVIRONMENT": "test",
    "CASE_CREATION_ALLOW_LIVE": "false",
}.items():
    os.environ[name] = value

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError

from backend.main import app
from backend.storage.factory import reset_storage_service


# ---------------------------------------------------------------------------
# Fake MongoDB primitives
# ---------------------------------------------------------------------------

class FakeCollection:
    def __init__(self, unique_field: str | None = None):
        self.documents: list[dict] = []
        self.unique_field = unique_field
        self.indexes: list[dict] = [{"name": "_id_", "key": [("_id", 1)]}]
        self.created_indexes: list[dict] = []
        self.dropped_indexes: list[str] = []

    async def create_index(self, keys: Any, **options: Any) -> str:
        name = options.get("name") or "_".join(
            f"{field}_{direction}" for field, direction in keys
        )
        index = {"name": name, "key": list(keys), **options}
        self.indexes = [existing for existing in self.indexes if existing["name"] != name]
        self.indexes.append(index)
        if not any(existing["name"] == name for existing in self.created_indexes):
            self.created_indexes.append(index)
        return name

    async def index_information(self) -> dict[str, dict]:
        return {index["name"]: index for index in self.indexes}

    async def drop_index(self, name: str) -> None:
        self.indexes = [index for index in self.indexes if index.get("name") != name]
        self.dropped_indexes.append(name)

    async def find_one(self, query: dict) -> dict | None:
        for doc in self.documents:
            if all(self._match(doc, k, v) for k, v in query.items()):
                return doc
        return None

    def find(self, query: dict) -> "FakeCursor":
        docs = [d for d in self.documents if all(self._match(d, k, v) for k, v in query.items())]
        return FakeCursor(docs)

    @staticmethod
    def _match(doc: dict, key: str, expected: Any) -> bool:
        # Handle logical operators at the top level
        if key == "$or":
            return any(
                all(FakeCollection._match(doc, k, v) for k, v in branch.items())
                for branch in expected
            )
        if key == "$and":
            return all(
                all(FakeCollection._match(doc, k, v) for k, v in branch.items())
                for branch in expected
            )

        # Support nested keys and MongoDB's dot notation through array items.
        values = [doc]
        for part in key.split("."):
            next_values = []
            for value in values:
                if isinstance(value, dict) and part in value:
                    next_values.append(value[part])
                elif isinstance(value, list):
                    if part.isdigit() and int(part) < len(value):
                        next_values.append(value[int(part)])
                    else:
                        next_values.extend(
                            item[part] for item in value
                            if isinstance(item, dict) and part in item
                        )
            values = next_values
            if not values:
                break
        exists = bool(values)
        value = values[0] if len(values) == 1 else values

        if isinstance(expected, dict) and any(key.startswith("$") for key in expected):
            if "$exists" in expected:
                if exists != expected["$exists"]:
                    return False
            if "$gt" in expected and not any(item is not None and item > expected["$gt"] for item in values):
                return False
            if "$gte" in expected and not any(item is not None and item >= expected["$gte"] for item in values):
                return False
            if "$lt" in expected and not any(item is not None and item < expected["$lt"] for item in values):
                return False
            if "$lte" in expected and not any(item is not None and item <= expected["$lte"] for item in values):
                return False
            if "$ne" in expected and any(item == expected["$ne"] for item in values):
                return False
            if "$in" in expected and not any(item in expected["$in"] for item in values):
                return False
            if "$nin" in expected and any(item in expected["$nin"] for item in values):
                return False
            if "$regex" in expected:
                flags = re.IGNORECASE if "i" in expected.get("$options", "") else 0
                if not any(re.search(expected["$regex"], str(item), flags) for item in values):
                    return False
            return True
        return any(item == expected for item in values)

    async def insert_one(self, doc: dict) -> SimpleNamespace:
        if self.unique_field:
            field_val = doc.get(self.unique_field)
            if field_val is not None and any(
                d.get(self.unique_field) == field_val for d in self.documents
            ):
                raise DuplicateKeyError("duplicate key")
        doc.setdefault("_id", ObjectId())
        self.documents.append(doc)
        return SimpleNamespace(inserted_id=doc["_id"])

    @staticmethod
    def _apply_update(document: dict, update: dict, *, inserting: bool = False) -> None:
        for field, value in update.get("$set", {}).items():
            document[field] = value
        for field in update.get("$unset", {}):
            target = document
            parts = field.split(".")
            for part in parts[:-1]:
                if not isinstance(target, dict):
                    target = None
                    break
                target = target.get(part)
            if isinstance(target, dict):
                target.pop(parts[-1], None)
        if inserting:
            for field, value in update.get("$setOnInsert", {}).items():
                document.setdefault(field, value)
        for field, amount in update.get("$inc", {}).items():
            document[field] = document.get(field, 0) + amount
        for field, value in update.get("$max", {}).items():
            if field not in document or document[field] < value:
                document[field] = value
        for field, value in update.get("$addToSet", {}).items():
            values = document.setdefault(field, [])
            if value not in values:
                values.append(value)
        for field, value in update.get("$push", {}).items():
            document.setdefault(field, []).append(value)
        for field, condition in update.get("$pull", {}).items():
            values = document.setdefault(field, [])
            if isinstance(condition, dict):
                document[field] = [
                    item for item in values
                    if not all(FakeCollection._match(item, key, expected) for key, expected in condition.items())
                ]
            else:
                document[field] = [item for item in values if item != condition]

    async def update_one(
        self, query: dict, update: dict, upsert: bool = False
    ) -> SimpleNamespace:
        for doc in self.documents:
            if all(self._match(doc, k, v) for k, v in query.items()):
                self._apply_update(doc, update)
                return SimpleNamespace(modified_count=1, matched_count=1, upserted_id=None)
        if upsert:
            doc = {
                key: value
                for key, value in query.items()
                if not key.startswith("$") and not isinstance(value, dict)
            }
            self._apply_update(doc, update, inserting=True)
            result = await self.insert_one(doc)
            return SimpleNamespace(
                modified_count=0,
                matched_count=0,
                upserted_id=result.inserted_id,
            )
        return SimpleNamespace(modified_count=0, matched_count=0, upserted_id=None)

    async def find_one_and_update(
        self,
        query: dict,
        update: dict,
        return_document: Any = None,
        upsert: bool = False,
    ) -> dict | None:
        for doc in self.documents:
            if all(self._match(doc, key, value) for key, value in query.items()):
                self._apply_update(doc, update)
                return doc
        if upsert:
            doc = {
                key: value
                for key, value in query.items()
                if not key.startswith("$") and not isinstance(value, dict)
            }
            self._apply_update(doc, update, inserting=True)
            await self.insert_one(doc)
            return doc
        return None

    async def update_many(self, query: dict, update: dict) -> SimpleNamespace:
        count = 0
        for doc in self.documents:
            if all(self._match(doc, k, v) for k, v in query.items()):
                self._apply_update(doc, update)
                count += 1
        return SimpleNamespace(modified_count=count)

    async def delete_one(self, query: dict) -> SimpleNamespace:
        for i, doc in enumerate(self.documents):
            if all(self._match(doc, k, v) for k, v in query.items()):
                self.documents.pop(i)
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    async def delete_many(self, query: dict) -> SimpleNamespace:
        before = len(self.documents)
        self.documents = [
            d for d in self.documents
            if not all(self._match(d, k, v) for k, v in query.items())
        ]
        return SimpleNamespace(deleted_count=before - len(self.documents))

    async def count_documents(self, query: dict) -> int:
        return sum(
            1 for d in self.documents
            if all(self._match(d, k, v) for k, v in query.items())
        )


class FakeCursor:
    def __init__(self, docs: list[dict]):
        self._docs = list(docs)

    def sort(self, field_or_list: Any, direction: int = 1) -> "FakeCursor":
        if isinstance(field_or_list, list):
            # Multi-key sort: [(field, dir), ...]
            import functools

            def compare(a: dict, b: dict) -> int:
                for field, d in field_or_list:
                    va, vb = a.get(field), b.get(field)
                    if va == vb:
                        continue
                    if va is None:
                        return -1 * d
                    if vb is None:
                        return 1 * d
                    return (1 if va > vb else -1) * d
                return 0

            self._docs.sort(key=functools.cmp_to_key(compare))
        else:
            self._docs.sort(
                key=lambda d: (d.get(field_or_list) is None, d.get(field_or_list)),
                reverse=direction < 0,
            )
        return self

    def limit(self, length: int) -> "FakeCursor":
        self._docs = self._docs[:length]
        return self

    def skip(self, offset: int) -> "FakeCursor":
        self._docs = self._docs[offset:]
        return self

    async def to_list(self, length: int | None = None) -> list[dict]:
        return self._docs[:length] if length is not None else list(self._docs)


class FakeGridFile:
    def __init__(self, file_id: ObjectId, filename: str, metadata: dict, content: bytes):
        self._id = file_id
        self.filename = filename
        self.metadata = metadata
        self.length = len(content)
        self.content = content
        self._pos = 0

    async def readchunk(self) -> bytes:
        chunk = self.content[self._pos: self._pos + 255 * 1024]
        self._pos += len(chunk)
        return chunk


class FakeGridUpload:
    def __init__(self, bucket: "FakeGridFSBucket", filename: str, metadata: dict):
        self.bucket = bucket
        self.filename = filename
        self.metadata = metadata
        self._id = ObjectId()
        self._buf = bytearray()

    async def write(self, data: bytes) -> None:
        self._buf.extend(data)

    async def close(self) -> None:
        self.bucket.files.append(
            FakeGridFile(self._id, self.filename, self.metadata, bytes(self._buf))
        )

    async def abort(self) -> None:
        self._buf.clear()


class FakeGridFSBucket:
    def __init__(self):
        self.files: list[FakeGridFile] = []

    def open_upload_stream(self, filename: str, metadata: dict) -> FakeGridUpload:
        return FakeGridUpload(self, filename, metadata)

    def find(self, query: dict) -> FakeCursor:
        def matches(item: FakeGridFile) -> bool:
            for key, expected in query.items():
                parts = key.split(".")
                val: Any = {"_id": item._id, "filename": item.filename, "metadata": item.metadata}
                for part in parts:
                    val = val.get(part) if isinstance(val, dict) else None
                if val != expected:
                    return False
            return True

        return FakeCursor([f for f in self.files if matches(f)])  # type: ignore[arg-type]

    async def delete(self, file_id: ObjectId) -> None:
        self.files = [f for f in self.files if f._id != file_id]

    async def open_download_stream(self, file_id: ObjectId) -> FakeGridFile:
        for f in self.files:
            if f._id == file_id:
                f._pos = 0
                return f
        from gridfs.errors import NoFile
        raise NoFile("not found")


class FakeDatabase:
    def __init__(self):
        self.users           = FakeCollection(unique_field="email")
        self.sessions        = FakeCollection(unique_field="access_jti")
        self.cases           = FakeCollection()
        self.clients         = FakeCollection()
        self.payments        = FakeCollection()
        self.lawyer_payment_accounts = FakeCollection()
        self.attachments     = FakeCollection()
        self.webhook_events  = FakeCollection(unique_field="event_id")
        self.audit_log       = FakeCollection()
        self.user_preferences = FakeCollection(unique_field="user_id")
        self.organization_settings = FakeCollection(unique_field="organization_key")
        self.security_audit = FakeCollection()
        self.device_tokens = FakeCollection(unique_field="fcm_token")
        self.notifications = FakeCollection()
        self.profiles = FakeCollection()
        self.profile_invitations = FakeCollection(unique_field="token")
        for name in (
            "auth_login_limits", "case_creation_usage", "case_payment_orders",
            "case_payment_webhook_events", "case_platform_payments", "case_subscription_plans",
            "case_subscriptions", "case_usage", "dictionary_cache", "dictionary_search_cache", "expenses",
            "invoice_counters", "invoices", "knowledge_bookmarks", "knowledge_lessons",
            "knowledge_progress", "knowledge_terms", "knowledge_usage",
            "payment_audit", "payment_orders", "payment_refunds", "payment_webhook_events",
            "payment_records", "pending_case_requests", "plan_purchase_orders", "razorpayx_accounts",
            "razorpayx_payouts", "razorpayx_webhook_events",
        ):
            setattr(self, name, FakeCollection())
        self.saved_laws = FakeCollection(unique_field="save_key")
        # Alias used by legacy test_auth.py which references db.reminders_database
        self.reminders_database = None  # set by fixture after rdb is created


# ---------------------------------------------------------------------------
# Pytest fixture
# ---------------------------------------------------------------------------

@pytest.fixture
def api():
    """Yield (TestClient, database, reminders_database, attachments_bucket)."""
    db       = FakeDatabase()
    rdb      = SimpleNamespace(reminders=FakeCollection())
    bucket   = FakeGridFSBucket()

    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def _test_lifespan(application):
        application.state.database           = db
        application.state.reminders_database = rdb
        application.state.attachments_bucket = bucket
        from backend.knowledge_hub import ensure_knowledge_indexes, seed_knowledge_content
        from backend.indian_laws import ensure_indian_law_indexes

        await ensure_knowledge_indexes(db)
        await ensure_indian_law_indexes(db)
        await seed_knowledge_content(db)
        yield

    # Reset storage singleton so it doesn't carry cloudinary state between tests
    reset_storage_service(None)

    app.router.lifespan_context = _test_lifespan
    try:
        with TestClient(
            app,
            raise_server_exceptions=True,
            headers={"Origin": "http://localhost:5173"},
        ) as client:
            db.reminders_database = rdb  # allow legacy test_auth.py to access via db
            db.attachments_bucket = bucket
            # Register fakes in the database module so factory/helpers that call
            # database.get_db() / get_attachments_bucket() directly get the fakes
            import backend.database as _db_module
            _db_module._database = db
            _db_module._reminders_database = rdb
            _db_module._attachments_bucket = bucket
            yield client, db, rdb, bucket
    finally:
        app.router.lifespan_context = original_lifespan
        reset_storage_service(None)
        # Clean up module-level database state
        import backend.database as _db_module
        _db_module._attachments_bucket = None
        _db_module._database = None
        _db_module._reminders_database = None


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

def signup_and_login(client: TestClient, email: str = "avery@example.com",
                     name: str = "Avery Patel",
                     password: str = "correct-horse-battery") -> dict:
    client.post("/api/auth/signup", json={"name": name, "email": email, "password": password})
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200
    return r.json()
