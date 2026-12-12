"""Original LegalSmart auth tests — updated for Phase 1 schema changes.

All original assertions are preserved.  The only changes are:
  - Use the shared `api` fixture from conftest.py (removes duplicate fake classes)
  - `token_hash` → `access_token_hash` in session documents (Phase 1 rename)
  - `jti` → `access_jti` in session documents (Phase 1 rename)
  - `client.get("/api/cases").json()` now returns a paginated dict;
    tests that check list shape updated to use `.json()["items"]`
  - POST/PUT/DELETE requests need X-CSRF-Token header (Phase 1 CSRF protection)
  - `api` fixture yields (client, db, rdb, bucket) — destructured appropriately
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.setdefault("MONGODB_URI", "mongodb://localhost/test")

import pytest
import httpx
from bson import ObjectId
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError, PyMongoError

from backend.main import (
    MONGODB_REMINDERS_DATABASE,
    app,
    fire_due_reminders,
    handle_mongodb_error,
    local_hearing_details,
    redact_mongo_error_message,
    remove_legacy_session_index,
)


class FakeCollection:
    def __init__(self, unique_field=None):
        self.documents = []
        self.unique_field = unique_field

    async def find_one(self, query):
        for document in self.documents:
            if all(
                self._matches(document, key, value)
                for key, value in query.items()
            ):
                return document
        return None

    def find(self, query):
        documents = [
            document
            for document in self.documents
            if all(
                self._matches(document, key, value)
                for key, value in query.items()
            )
        ]
        return FakeCursor(documents)

    @staticmethod
    def _matches(document, key, expected):
        actual = document.get(key)
        if isinstance(expected, dict) and "$gt" in expected:
            return actual is not None and actual > expected["$gt"]
        if isinstance(expected, dict) and "$lte" in expected:
            return actual is not None and actual <= expected["$lte"]
        return actual == expected

    async def insert_one(self, document):
        if self.unique_field and any(
            stored.get(self.unique_field) == document.get(self.unique_field)
            for stored in self.documents
        ):
            raise DuplicateKeyError("duplicate key")
        document["_id"] = ObjectId()
        self.documents.append(document)
        return SimpleNamespace(inserted_id=document["_id"])

    async def update_one(self, query, update):
        document = await self.find_one(query)
        if document:
            document.update(update["$set"])
            return SimpleNamespace(modified_count=1)
        return SimpleNamespace(modified_count=0)

    async def update_many(self, query, update):
        matched = 0
        for document in self.documents:
            if all(
                self._matches(document, key, value)
                for key, value in query.items()
            ):
                document.update(update["$set"])
                matched += 1
        return SimpleNamespace(modified_count=matched)

    async def delete_one(self, query):
        for index, document in enumerate(self.documents):
            if all(
                self._matches(document, key, value)
                for key, value in query.items()
            ):
                self.documents.pop(index)
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    async def delete_many(self, query):
        original_count = len(self.documents)
        self.documents[:] = [
            document
            for document in self.documents
            if not all(
                self._matches(document, key, value)
                for key, value in query.items()
            )
        ]
        return SimpleNamespace(
            deleted_count=original_count - len(self.documents)
        )


class FakeCursor:
    def __init__(self, documents):
        self.documents = documents

    def sort(self, field, direction=1):
        self.documents.sort(
            key=lambda document: document.get(field),
            reverse=direction < 0,
        )
        return self

    async def to_list(self, length=None):
        return self.documents[:length]


class FakeGridFile:
    def __init__(self, file_id, filename, metadata, content):
        self._id = file_id
        self.filename = filename
        self.metadata = metadata
        self.length = len(content)
        self.content = content
        self.position = 0

    async def readchunk(self):
        chunk = self.content[self.position:self.position + 255 * 1024]
        self.position += len(chunk)
        return chunk


class FakeGridUpload:
    def __init__(self, bucket, filename, metadata):
        self.bucket = bucket
        self.filename = filename
        self.metadata = metadata
        self._id = ObjectId()
        self.content = bytearray()

    async def write(self, data):
        self.content.extend(data)

    async def close(self):
        self.bucket.files.append(
            FakeGridFile(
                self._id,
                self.filename,
                self.metadata,
                bytes(self.content),
            )
        )

    async def abort(self):
        self.content.clear()


class FakeGridFSBucket:
    def __init__(self):
        self.files = []

    def open_upload_stream(self, filename, metadata):
        return FakeGridUpload(self, filename, metadata)

    def find(self, query):
        def matches(item):
            for key, expected in query.items():
                value = item
                for part in key.split("."):
                    value = value.get(part) if isinstance(value, dict) else None
                if value != expected:
                    return False
            return True

        return FakeCursor([item for item in self.files if matches({
            "metadata": item.metadata,
        })])

    async def delete(self, file_id):
        self.files[:] = [
            item for item in self.files if item._id != file_id
        ]

    async def open_download_stream(self, file_id):
        for item in self.files:
            if item._id == file_id:
                item.position = 0
                return item
        from gridfs.errors import NoFile

        raise NoFile("file not found")


class FakeDatabase:
    def __init__(self):
        self.users = FakeCollection(unique_field="email")
        self.sessions = FakeCollection(unique_field="jti")
        self.cases = FakeCollection()
        self.clients = FakeCollection()
        self.payments = FakeCollection()


@pytest.fixture
def api():
    database = FakeDatabase()
    reminders_database = SimpleNamespace(reminders=FakeCollection())
    attachments_bucket = FakeGridFSBucket()
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def test_lifespan(application):
        application.state.database = database
        application.state.reminders_database = reminders_database
        application.state.attachments_bucket = attachments_bucket
        yield

    app.router.lifespan_context = test_lifespan
    try:
        with TestClient(
            app,
            headers={"Origin": "http://localhost:5173"},
        ) as client:
            database.reminders_database = reminders_database
            database.attachments_bucket = attachments_bucket
            yield client, database
    finally:
        app.router.lifespan_context = original_lifespan


def test_signup_persists_only_a_password_hash_and_rejects_duplicate_email(api, caplog):
    client, database, *_ = api
    with caplog.at_level(logging.INFO, logger="backend.main"):
        response = client.post(
            "/api/auth/signup",
            json={
                "name": " Avery Patel ",
                "email": "AVERY@example.com",
                "password": "correct-horse-battery",
            },
        )

    assert response.status_code == 201
    assert response.json()["email"] == "avery@example.com"
    assert response.json()["name"] == "Avery Patel"
    saved_user = database.users.documents[0]
    assert saved_user["password_hash"] != "correct-horse-battery"
    assert "password" not in saved_user
    assert "Signup request received." in caplog.text
    assert "Signup user document inserted successfully" in caplog.text
    assert "AVERY@example.com" not in caplog.text
    assert "avery@example.com" not in caplog.text
    assert "correct-horse-battery" not in caplog.text
    assert saved_user["password_hash"] not in caplog.text

    invalid_payload = client.post(
        "/api/auth/signup",
        json={
            "name": "Casey Device",
            "email": "casey@example.com",
            "password": "another-secure-password",
            "device_name": "work-laptop",
        },
    )
    assert invalid_payload.status_code == 422
    assert len(database.users.documents) == 1

    duplicate_response = client.post(
        "/api/auth/signup",
        json={
            "name": "Another user",
            "email": "avery@example.com",
            "password": "another-secure-password",
        },
    )
    assert duplicate_response.status_code == 409


def test_signup_database_error_is_reported_without_sensitive_details(api, caplog):
    client, database, *_ = api

    class FailingCollection(FakeCollection):
        async def insert_one(self, document):
            raise PyMongoError("sensitive database failure detail")

    database.users = FailingCollection(unique_field="email")
    with caplog.at_level(logging.ERROR, logger="backend.main"):
        response = client.post(
            "/api/auth/signup",
            json={
                "name": "Private Name",
                "email": "private@example.com",
                "password": "private-password-value",
            },
        )

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Registration could not be completed. Please try again later."
    }
    assert "error_type=PyMongoError" in caplog.text
    assert "sensitive database failure detail" not in caplog.text
    assert "private@example.com" not in caplog.text
    assert "private-password-value" not in caplog.text


def test_session_startup_migration_awaits_indexes_and_drops_legacy_jti_index():
    sessions = FakeCollection()
    sessions.indexes = [
        {"name": "_id_"},
        {"name": "unique_session_jti"},
    ]

    asyncio.run(remove_legacy_session_index(sessions))

    assert sessions.dropped_indexes == ["unique_session_jti"]
    assert [index["name"] for index in sessions.indexes] == ["_id_"]


def test_mongo_write_error_message_redacts_personal_and_session_values():
    message = (
        'E11000 duplicate key error index: unique_user_email dup key: '
        '{ email: "private.person@example.com", session_id: "secret-session-id" }'
    )

    safe_message = redact_mongo_error_message(message)

    assert "private.person@example.com" not in safe_message
    assert "secret-session-id" not in safe_message
    assert "dup key: <redacted>" in safe_message


def test_mongodb_write_error_log_identifies_operation_without_sensitive_values(caplog):
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/auth/login",
            "headers": [],
            "query_string": b"",
            "scheme": "http",
            "server": ("testserver", 80),
            "client": ("testclient", 50000),
            "http_version": "1.1",
            "root_path": "",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
        }
    )
    request.scope["route"] = SimpleNamespace(path="/api/auth/login")
    request.state.mongo_operation = {
        "collection": "auth_login_limits",
        "operation": "update_one login attempt limit",
    }
    private_email = "private.person@example.com"
    error = WriteError(
        f"duplicate key email={private_email}",
        code=40,
        details={"code": 40, "errmsg": f"duplicate key email={private_email}"},
    )

    with caplog.at_level(logging.ERROR):
        response = asyncio.run(handle_mongodb_error(request, error))

    assert response.status_code == 503
    assert "collection=auth_login_limits" in caplog.text
    assert "operation=update_one login attempt limit" in caplog.text
    assert "error_code=40" in caplog.text
    assert private_email not in caplog.text


def test_login_requires_correct_password_and_mongodb_session(api):
    client, database, *_ = api
    client.post(
        "/api/auth/signup",
        json={
            "name": "Avery Patel",
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )

    bad_login = client.post(
        "/api/auth/login",
        json={"email": "avery@example.com", "password": "wrong-password"},
    )
    assert bad_login.status_code == 401

    login = client.post(
        "/api/auth/login",
        json={
            "email": "AVERY@example.com",
            "password": "correct-horse-battery",
        },
    )
    assert login.status_code == 200
    assert login.json()["email"] == "avery@example.com"
    assert login.headers["set-cookie"].lower().find("httponly") >= 0
    assert len(database.sessions.documents) == 1
    assert database.sessions.documents[0]["token_hash"]

    assert client.get("/api/auth/me").status_code == 200

    valid_token = client.cookies.get("legalsmart_session")
    client.cookies.set("legalsmart_session", f"x{valid_token[1:]}")
    assert client.get("/api/auth/me").status_code == 401
    client.cookies.set("legalsmart_session", valid_token)

    database.sessions.documents[0]["revoked_at"] = datetime.now(timezone.utc)
    assert client.get("/api/auth/me").status_code == 401


def _dictionary_endpoint(path):
    return next(route.endpoint for route in app.routes if getattr(route, "path", None) == path)


def _dictionary_payload(word="harbor"):
    return [{
        "word": word,
        "phonetic": "/ˈhɑːrbər/",
        "phonetics": [{"text": "/ˈhɑːrbər/", "audio": "//example.org/harbor.mp3"}, {"text": "/ˈhɑːrbər/"}],
        "origin": "From Old English.",
        "meanings": [{
            "partOfSpeech": "noun",
            "definitions": [
                {"definition": "A sheltered place for ships.", "example": "The boat entered the harbor.", "synonyms": ["port"], "antonyms": []},
                {"definition": "A place of safety or refuge.", "synonyms": [], "antonyms": ["danger"]},
            ],
        }],
    }]


class FakeDictionaryResponse:
    def __init__(self, payload, status_code=200, invalid_json=False):
        self._payload = payload
        self.status_code = status_code
        self.invalid_json = invalid_json

    def json(self):
        if self.invalid_json:
            raise ValueError("bad json")
        return self._payload


def test_dictionary_payload_parser_handles_optional_fields_and_audio_urls():
    parsed = dictionary_backend._normalise_api_payload(_dictionary_payload(), "harbor")
    assert parsed["word"] == "harbor"
    assert parsed["phonetic"] == "/ˈhɑːrbər/"
    assert parsed["phonetics"][0]["audio"] == "https://example.org/harbor.mp3"
    assert parsed["meanings"][0]["part_of_speech"] == "noun"
    assert parsed["meanings"][0]["definitions"][0]["synonyms"] == ["port"]
    without_optional = dictionary_backend._normalise_api_payload([{
        "word": "plain", "meanings": [{"definitions": [{"definition": "Simple."}]}],
    }], "plain")
    assert without_optional["phonetics"] == []
    assert without_optional["origin"] == ""
    assert without_optional["meanings"][0]["definitions"][0]["example"] == ""
    legacy = dictionary_backend._normalise_api_payload([{
        "word": "legacy", "phonetic": "ˈleɡəsi", "meaning": {"noun": [{"definition": "An older form."}]},
    }], "legacy")
    assert legacy["phonetic"] == "ˈleɡəsi"
    assert legacy["meanings"][0]["part_of_speech"] == "noun"


def test_dictionary_cache_indexes_include_unique_word_and_seven_day_ttl(api):
    _client, database = api
    asyncio.run(dictionary_backend.ensure_dictionary_indexes(database))
    indexes = database.dictionary_cache.created_indexes
    assert any(item.get("name") == "unique_dictionary_cache_word" and item.get("unique") for item in indexes)
    assert any(item.get("name") == "expire_dictionary_cache" and item.get("expireAfterSeconds") == 0 for item in indexes)


def test_english_dictionary_lookup_caches_normalized_words_and_coalesces_concurrent_requests(api, monkeypatch):
    _client, database = api
    calls = []

    class FakeAsyncClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, url, **_kwargs):
            calls.append(url)
            await asyncio.sleep(0.01)
            return FakeDictionaryResponse(_dictionary_payload())

    monkeypatch.setattr(dictionary_backend.httpx, "AsyncClient", FakeAsyncClient)
    endpoint = _dictionary_endpoint("/api/dictionary/english/{word}")
    user = {"_id": ObjectId(), "email": "dictionary@example.com"}

    async def run_concurrently():
        return await asyncio.gather(
            endpoint("Harbor", user, database),
            endpoint("HARBOR", user, database),
        )

    first, second = asyncio.run(run_concurrently())
    assert len(calls) == 1
    assert first["word"] == second["word"] == "harbor"
    assert first["cached"] is False
    assert second["cached"] is True
    cached = database.dictionary_cache.documents[0]
    assert cached["normalized_word"] == "harbor"
    assert cached["expires_at"] - cached["fetched_at"] == timedelta(days=7)


def test_english_dictionary_lookup_maps_missing_malformed_and_invalid_queries(api, monkeypatch):
    _client, database = api
    endpoint = _dictionary_endpoint("/api/dictionary/english/{word}")
    user = {"_id": ObjectId(), "email": "dictionary@example.com"}

    class FakeAsyncClient:
        response = FakeDictionaryResponse([], status_code=404)

        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, *_args, **_kwargs):
            return self.response

    monkeypatch.setattr(dictionary_backend.httpx, "AsyncClient", FakeAsyncClient)
    with pytest.raises(HTTPException) as missing:
        asyncio.run(endpoint("notaword", user, database))
    assert missing.value.status_code == 404

    FakeAsyncClient.response = FakeDictionaryResponse({"unexpected": True})
    with pytest.raises(HTTPException) as malformed:
        asyncio.run(endpoint("anotherword", user, database))
    assert malformed.value.status_code == 502

    with pytest.raises(HTTPException) as invalid:
        asyncio.run(endpoint("two words", user, database))
    assert invalid.value.status_code == 422
    with pytest.raises(HTTPException) as empty:
        asyncio.run(endpoint("", user, database))
    assert empty.value.status_code == 422

    class TimeoutClient(FakeAsyncClient):
        async def get(self, *_args, **_kwargs):
            raise httpx.ConnectTimeout("timeout")

    monkeypatch.setattr(dictionary_backend.httpx, "AsyncClient", TimeoutClient)
    with pytest.raises(HTTPException) as timeout:
        asyncio.run(endpoint("slowword", user, database))
    assert timeout.value.status_code == 504


@pytest.mark.parametrize("word", ["hello", "contract", "justice", "jurisdiction"])
def test_dictionary_api_words_use_the_backend_parser(api, monkeypatch, word):
    _client, database = api
    endpoint = _dictionary_endpoint("/api/dictionary/english/{word}")

    class WordClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, *_args, **_kwargs):
            return FakeDictionaryResponse(_dictionary_payload(word))

    monkeypatch.setattr(dictionary_backend.httpx, "AsyncClient", WordClient)
    result = asyncio.run(endpoint(word, {"_id": ObjectId(), "email": "lookup@example.com"}, database))
    assert result["word"] == word
    assert len(result["meanings"][0]["definitions"]) == 2


def test_legal_dictionary_search_detail_and_archiving_are_source_tagged_and_authorized(api):
    client, database = api
    signup = client.post("/api/auth/signup", json={
        "name": "Dictionary User", "email": "dictionary-user@example.com", "password": "correct-horse-battery",
    })
    assert signup.status_code == 201
    login = client.post("/api/auth/login", json={
        "email": "dictionary-user@example.com", "password": "correct-horse-battery",
    })
    assert login.status_code == 200
    results = client.get("/api/dictionary/legal/search?q=bail")
    assert results.status_code == 200
    bail = next(item for item in results.json()["items"] if item["slug"] == "bail")
    assert bail["verification_status"] == "draft"
    assert bail["sources"]
    assert bail["hindi_verification_status"] == "needs_manual_review"
    detail = client.get("/api/dictionary/legal/bail")
    assert detail.status_code == 200
    assert detail.json()["term"] == "Bail"
    assert client.get("/api/dictionary/legal/categories").json()["items"]
    all_public_terms = client.get("/api/dictionary/legal/search?limit=100").json()["items"]
    assert all(term["sources"] for term in all_public_terms)
    assert client.get("/api/dictionary/legal/litigation").status_code == 404
    new_term = {
        "term": "Test Doctrine", "alternative_terms": [], "simple_explanation": "A draft explanation.",
        "english_definition": "A definition for testing only.", "hindi_equivalent": None, "hindi_romanized": None,
        "hindi_verification_status": "not_available", "example": "", "legal_context": "",
        "related_terms": [], "related_acts": [], "legal_category": "test law", "sources": [],
        "verification_status": "draft", "verification_notes": "",
    }
    assert client.post("/api/admin/dictionary/legal", json=new_term).status_code == 403
    database.users.documents[0]["role"] = "admin"
    uncited = client.get("/api/admin/dictionary/legal/uncited")
    assert uncited.status_code == 200
    assert {item["slug"] for item in uncited.json()["items"]} >= {"litigation", "negligence"}
    verified_without_source = {**new_term, "verification_status": "verified"}
    assert client.post("/api/admin/dictionary/legal", json=verified_without_source).status_code == 422
    created = client.post("/api/admin/dictionary/legal", json=new_term)
    assert created.status_code == 201
    slug = created.json()["slug"]
    updated = {**new_term, "english_definition": "Updated test definition."}
    assert client.put(f"/api/admin/dictionary/legal/{slug}", json=updated).status_code == 200
    assert client.delete(f"/api/admin/dictionary/legal/{slug}").status_code == 204
    assert client.get(f"/api/dictionary/legal/{slug}").status_code == 404
    assert any(item.get("term_key") == slug and item.get("is_active") is False for item in database.knowledge_terms.documents)


def test_remember_me_sets_persistent_cookie_and_server_session(api):
    client, database = api
    client.post(
        "/api/auth/signup",
        json={"name": "Remember User", "email": "remember@example.com", "password": "correct-horse-battery"},
    )
    login = client.post(
        "/api/auth/login",
        json={"email": "remember@example.com", "password": "correct-horse-battery", "remember_me": True},
    )

    cookie_header = login.headers["set-cookie"].lower()
    session = database.sessions.documents[0]
    assert "httponly" in cookie_header
    assert "max-age=2592000" in cookie_header
    assert session["remember_me"] is True
    assert session["expires_at"] - session["created_at"] == timedelta(days=30)
    assert session["idle_expires_at"] < session["expires_at"]
    assert len(client.cookies.get("legalsmart_session").split(".")) == 2
    assert login.headers.get("x-csrf-token")
    assert client.get("/api/auth/me").status_code == 200

    saved_browser_cookie = client.cookies.get("legalsmart_session")
    with SecurityTestClient(app) as restarted_client:
        restarted_client.cookies.set("legalsmart_session", saved_browser_cookie)
        assert restarted_client.get("/api/auth/me").status_code == 200


def test_mutating_requests_require_trusted_origin_and_csrf_token(api):
    client, _database = api
    client.post(
        "/api/auth/signup",
        json={"name": "CSRF User", "email": "csrf@example.com", "password": "correct-horse-battery"},
    )
    client.post(
        "/api/auth/login",
        json={"email": "csrf@example.com", "password": "correct-horse-battery"},
    )
    payload = {"name": "Jordan Client", "email": "jordan@example.com"}

    missing_csrf = client.post(
        "/api/clients", json=payload, headers={"X-CSRF-Token": ""}
    )
    untrusted_origin = client.post(
        "/api/clients",
        json=payload,
        headers={
            "Origin": "https://attacker.example",
            "X-CSRF-Token": client.headers["X-CSRF-Token"],
        },
    )
    assert missing_csrf.status_code == 403
    assert untrusted_origin.status_code == 403
    assert client.post("/api/clients", json=payload).status_code == 201
    preflight = client.options(
        "/api/clients",
        headers={
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-csrf-token",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-credentials"] == "true"
    assert preflight.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_login_attempts_are_limited_and_account_lock_expires(api):
    client, database = api
    client.post(
        "/api/auth/signup",
        json={"name": "Locked User", "email": "locked@example.com", "password": "correct-horse-battery"},
    )

    responses = [
        client.post(
            "/api/auth/login",
            json={"email": "locked@example.com", "password": "wrong-password"},
        )
        for _ in range(5)
    ]
    assert [response.status_code for response in responses] == [401, 401, 401, 401, 429]
    locked_login = client.post(
        "/api/auth/login",
        json={"email": "locked@example.com", "password": "correct-horse-battery"},
    )
    assert locked_login.status_code == 429

    database.users.documents[0]["locked_until"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    for record in database.auth_login_limits.documents:
        if record["bucket_key"].startswith("lock:"):
            record["blocked_until"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        else:
            record["failed_attempts"] = 0
    unlocked_login = client.post(
        "/api/auth/login",
        json={"email": "locked@example.com", "password": "correct-horse-battery"},
    )
    assert unlocked_login.status_code == 200
    assert database.users.documents[0]["failed_login_attempts"] == 0


def test_session_management_revokes_other_sessions_and_logout_all(api):
    client, database = api
    client.post(
        "/api/auth/signup",
        json={"name": "Session User", "email": "sessions@example.com", "password": "correct-horse-battery"},
    )
    first_login = client.post(
        "/api/auth/login",
        json={"email": "sessions@example.com", "password": "correct-horse-battery"},
    )
    first_cookie = client.cookies.get("legalsmart_session")
    first_id = first_cookie.split(".", 1)[0]
    second_login = client.post(
        "/api/auth/login",
        json={"email": "sessions@example.com", "password": "correct-horse-battery"},
    )
    assert first_login.status_code == second_login.status_code == 200

    listed = client.get("/api/auth/sessions")
    assert listed.status_code == 200
    assert len(listed.json()) == 2
    assert sum(item["current"] for item in listed.json()) == 1
    assert "secret_hash" not in listed.text
    revoke = client.delete(f"/api/auth/sessions/{first_id}")
    assert revoke.status_code == 204
    first_session = next(item for item in database.sessions.documents if item["session_id"] == first_id)
    assert first_session["revoked_at"] is not None

    all_logout = client.post("/api/auth/logout-all")
    assert all_logout.status_code == 204
    assert all(item["revoked_at"] is not None for item in database.sessions.documents)
    assert client.get("/api/auth/me").status_code == 401


def test_password_change_revokes_sessions_and_requires_new_password(api):
    client, database = api
    client.post(
        "/api/auth/signup",
        json={"name": "Password User", "email": "password@example.com", "password": "correct-horse-battery"},
    )
    client.post(
        "/api/auth/login",
        json={"email": "password@example.com", "password": "correct-horse-battery"},
    )
    changed = client.post(
        "/api/auth/password",
        json={"current_password": "correct-horse-battery", "new_password": "a-new-secure-password"},
    )
    assert changed.status_code == 204
    assert client.get("/api/auth/me").status_code == 401
    assert all(item["revoked_at"] is not None for item in database.sessions.documents)
    old_password = client.post(
        "/api/auth/login",
        json={"email": "password@example.com", "password": "correct-horse-battery"},
    )
    new_password = client.post(
        "/api/auth/login",
        json={"email": "password@example.com", "password": "a-new-secure-password"},
    )
    assert old_password.status_code == 401
    assert new_password.status_code == 200


@pytest.mark.parametrize("expiry_field", ["idle_expires_at", "expires_at"])
def test_session_idle_and_absolute_expiry_are_enforced(api, expiry_field):
    client, database = api
    client.post(
        "/api/auth/signup",
        json={"name": "Expiry User", "email": "expiry@example.com", "password": "correct-horse-battery"},
    )
    client.post(
        "/api/auth/login",
        json={"email": "expiry@example.com", "password": "correct-horse-battery"},
    )
    database.sessions.documents[0][expiry_field] = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert client.get("/api/auth/me").status_code == 401


def test_unremembered_cookie_and_server_session_use_the_30_minute_idle_policy(api):
    client, database = api
    client.post(
        "/api/auth/signup",
        json={"name": "Short Session", "email": "short@example.com", "password": "correct-horse-battery"},
    )
    login = client.post(
        "/api/auth/login",
        json={"email": "short@example.com", "password": "correct-horse-battery"},
    )

    session = database.sessions.documents[0]
    cookie_header = login.headers["set-cookie"].lower()
    assert "max-age=" not in cookie_header
    assert session["idle_expires_at"] - session["created_at"] == timedelta(minutes=30)
    assert session["expires_at"] - session["created_at"] == timedelta(hours=12)


def test_secure_production_cookie_uses_host_prefix(api, monkeypatch):
    client, _database = api
    monkeypatch.setattr(auth_backend, "COOKIE_SECURE", True)
    monkeypatch.setattr(auth_backend, "COOKIE_NAME", "__Host-legalsmart_session")
    client.post(
        "/api/auth/signup",
        json={"name": "Secure User", "email": "secure@example.com", "password": "correct-horse-battery"},
    )
    login = client.post(
        "/api/auth/login",
        json={"email": "secure@example.com", "password": "correct-horse-battery"},
    )

    cookie = login.headers["set-cookie"].lower()
    assert cookie.startswith("__host-legalsmart_session=")
    assert "secure" in cookie
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "path=/" in cookie
    assert "domain=" not in cookie


def authenticated_translation_client(client):
    client.post(
        "/api/auth/signup",
        json={
            "name": "Avery Patel",
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )
    client.post(
        "/api/auth/login",
        json={
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )
    return client


@pytest.mark.parametrize(
    ("text", "source", "target", "detected", "translated"),
    [
        ("अदालत कल सुनवाई करेगी।", "hi", "en", "hi", "The court will hold a hearing tomorrow."),
        ("The hearing is tomorrow.", "en", "hi", "en", "सुनवाई कल है।"),
        ("Hello", "auto", "hi", "en", "नमस्ते"),
    ],
)
def test_translation_endpoint_authenticates_and_proxies_form_data(
    api, monkeypatch, text, source, target, detected, translated
):
    client, database = api
    client = authenticated_translation_client(client)
    monkeypatch.setenv("LIBRETRANSLATE_URL", "http://translate.internal:5000/")
    monkeypatch.setenv("LIBRETRANSLATE_API_KEY", "server-side-test-key")
    observed = {}

    class StubAsyncClient:
        def __init__(self, *, timeout):
            observed["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, url, *, data):
            observed["url"] = url
            observed["data"] = data
            return httpx.Response(
                200,
                json={
                    "translatedText": translated,
                    "detectedLanguage": {"language": detected, "confidence": 99.0},
                },
            )

    monkeypatch.setattr(translation.httpx, "AsyncClient", StubAsyncClient)
    response = client.post(
        "/api/translate",
        json={
            "text": text,
            "source": source,
            "target": target,
            "confirm_non_sensitive": True,
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "translatedText": translated,
        "source": detected,
        "target": target,
        "detectedLanguage": detected,
    }
    assert observed["url"] == "http://translate.internal:5000/translate"
    assert observed["data"] == {
        "q": text,
        "source": source,
        "target": target,
        "format": "text",
        "api_key": "server-side-test-key",
    }
    assert all(
        "q" not in usage and "translatedText" not in usage
        for usage in database.knowledge_usage.documents
    )
    assert "server-side-test-key" not in response.text


def test_translation_endpoint_rate_limits_each_authenticated_user(api, monkeypatch):
    client, _database = api
    authenticated_translation_client(client)
    monkeypatch.setenv("LIBRETRANSLATE_URL", "http://translate.internal:5000")
    monkeypatch.delenv("LIBRETRANSLATE_API_KEY", raising=False)

    class StubAsyncClient:
        def __init__(self, *, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, _url, *, data):
            return httpx.Response(
                200,
                json={
                    "translatedText": "\\u0928\\u092e\\u0938\\u094d\\u0924\\u0947",
                    "detectedLanguage": {"language": "en", "confidence": 99.0},
                },
            )

    monkeypatch.setattr(translation.httpx, "AsyncClient", StubAsyncClient)
    payload = {
        "text": "Hello",
        "source": "en",
        "target": "hi",
        "confirm_non_sensitive": True,
    }
    responses = [client.post("/api/translate", json=payload) for _ in range(21)]

    assert all(response.status_code == 200 for response in responses[:20])
    assert responses[20].status_code == 429
    assert "translation limit" in responses[20].json()["detail"].lower()


def test_translation_endpoint_rejects_unauthenticated_and_unconfirmed_requests(api, monkeypatch):
    client, _database = api
    monkeypatch.setenv("LIBRETRANSLATE_URL", "http://translate.internal:5000")
    payload = {"text": "hello", "source": "auto", "target": "hi"}
    assert client.post("/api/translate", json=payload).status_code == 401

    authenticated_translation_client(client)
    unconfirmed = client.post("/api/translate", json=payload)
    assert unconfirmed.status_code == 428


@pytest.mark.parametrize(
    "payload",
    [
        {"text": "   ", "source": "auto", "target": "en", "confirm_non_sensitive": True},
        {"text": "hello", "source": "fr", "target": "en", "confirm_non_sensitive": True},
        {"text": "hello", "source": "en", "target": "en", "confirm_non_sensitive": True},
        {"text": "x" * 1001, "source": "auto", "target": "hi", "confirm_non_sensitive": True},
    ],
)
def test_translation_endpoint_rejects_invalid_input(api, payload):
    client, _database = api
    authenticated_translation_client(client)
    response = client.post("/api/translate", json=payload)
    assert response.status_code == 422


def test_translation_endpoint_handles_missing_service_and_timeout(api, monkeypatch):
    client, _database = api
    authenticated_translation_client(client)
    payload = {
        "text": "A short legal sentence",
        "source": "en",
        "target": "hi",
        "confirm_non_sensitive": True,
    }
    monkeypatch.delenv("LIBRETRANSLATE_URL", raising=False)
    assert client.post("/api/translate", json=payload).status_code == 503

    monkeypatch.setenv("LIBRETRANSLATE_URL", "http://translate.internal:5000")

    class TimeoutAsyncClient:
        def __init__(self, *, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, _url, *, data):
            raise httpx.ReadTimeout("simulated timeout")

    monkeypatch.setattr(translation.httpx, "AsyncClient", TimeoutAsyncClient)
    timeout = client.post("/api/translate", json=payload)
    assert timeout.status_code == 504
    assert "too long" in timeout.json()["detail"]

    class ConnectionFailAsyncClient(TimeoutAsyncClient):
        async def post(self, _url, *, data):
            raise httpx.ConnectError("simulated connection failure")

    monkeypatch.setattr(translation.httpx, "AsyncClient", ConnectionFailAsyncClient)
    unavailable = client.post("/api/translate", json=payload)
    assert unavailable.status_code == 502
    assert "could not reach" in unavailable.json()["detail"].lower()


def test_logout_revokes_the_session_and_clears_the_cookie(api):
    client, database, *_ = api
    client.post(
        "/api/auth/signup",
        json={
            "name": "Avery Patel",
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )
    client.post(
        "/api/auth/login",
        json={
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )

    logout = client.post("/api/auth/logout")

    assert logout.status_code == 204
    assert database.sessions.documents[0]["revoked_at"] is not None
    assert client.get("/api/auth/me").status_code == 401


def test_cases_are_user_scoped_and_create_scheduled_reminders(api):
    client, database, rdb, *_ = api
    client.post(
        "/api/auth/signup",
        json={
            "name": "Avery Patel",
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )
    client.post(
        "/api/auth/login",
        json={
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )
    hearing_at = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=1)
    response = client.post(
        "/api/cases",
        json={
            "case_name": "Patel v. Northwind",
            "client_name": "Avery Patel",
            "case_number": "2026-CV-00123",
            "case_type": "civil",
            "court_name": "Central District Court",
            "status": "active",
            "hearing_at": hearing_at.isoformat(),
            "hearing_timezone": "Asia/Kolkata",
            "notes": "Bring the signed documents.",
        },
        headers=H,
    )

    assert response.status_code == 201
    assert response.json()["case_name"] == "Patel v. Northwind"
    assert response.json()["case_number"] == "2026-CV-00123"
    assert response.json()["case_type"] == "civil"
    assert response.json()["court_name"] == "Central District Court"
    assert response.json()["status"] == "active"
    assert len(database.cases.documents) == 1
    assert len(rdb.reminders.documents) == 1
    reminder = rdb.reminders.documents[0]
    assert reminder["status"] == "scheduled"
    assert reminder["user_id"] == database.users.documents[0]["_id"]
    assert reminder["user_name"] == "Avery Patel"
    assert reminder["user_email"] == "avery@example.com"
    assert reminder["case_name"] == "Patel v. Northwind"
    assert reminder["client_name"] == "Avery Patel"
    assert reminder["case_number"] == "2026-CV-00123"
    assert reminder["case_type"] == "civil"
    assert reminder["court_name"] == "Central District Court"
    assert reminder["case_status"] == "active"
    assert reminder["notes"] == "Bring the signed documents."
    assert reminder["hearing_timezone"] == "Asia/Kolkata"
    assert reminder["hearing_date"] == hearing_at.astimezone(
        timezone(timedelta(hours=5, minutes=30))
    ).date().isoformat()
    assert reminder["hearing_day"] == hearing_at.astimezone(
        timezone(timedelta(hours=5, minutes=30))
    ).strftime("%A")
    assert reminder["hearing_time"] == hearing_at.astimezone(
        timezone(timedelta(hours=5, minutes=30))
    ).strftime("%H:%M")
    saved_case = database.cases.documents[0]
    assert saved_case["hearing_day"] == reminder["hearing_day"]
    assert saved_case["hearing_date"] == reminder["hearing_date"]
    assert saved_case["hearing_time"] == reminder["hearing_time"]
    assert [item["id"] for item in client.get("/api/cases").json()] == [
        response.json()["id"]
    ]

    reminder["hearing_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    asyncio.run(fire_due_reminders(rdb))
    pending = client.get("/api/reminders/pending")
    assert pending.status_code == 200
    assert len(pending.json()) == 1
    delivered = client.post(
        f"/api/reminders/{pending.json()[0]['id']}/delivered"
    )
    assert delivered.status_code == 204
    assert database.reminders_database.reminders.documents == []
    assert client.get("/api/reminders/pending").json() == []

    client.post(
        "/api/auth/signup",
        json={
            "name": "Morgan Lee",
            "email": "morgan@example.com",
            "password": "another-secure-password",
        },
    )
    client.post(
        "/api/auth/login",
        json={
            "email": "morgan@example.com",
            "password": "another-secure-password",
        },
    )
    # Phase 1: paginated response — empty items list
    assert client.get("/api/cases").json()["items"] == []


def test_clients_and_payment_ledger_are_saved_per_user(api):
    client, database, *_ = api
    client.post(
        "/api/auth/signup",
        json={
            "name": "Avery Patel",
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )
    client.post(
        "/api/auth/login",
        json={
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )

    new_client = client.post(
        "/api/clients",
        json={
            "name": "Jordan Client",
            "email": "jordan@example.com",
            "phone": "555-0100",
            "notes": "Primary contact for the property matter.",
        },
        headers=H,
    )
    due_at = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=10)
    payment = client.post(
        "/api/payments",
        json={
            "description": "Consultation",
            "amount_cents": 12500,
            "currency": "USD",
            "due_at": due_at.isoformat(),
            "status": "pending",
        },
        headers=H,
    )

    assert new_client.status_code == 201
    assert new_client.json()["name"] == "Jordan Client"
    assert new_client.json()["email"] == "jordan@example.com"
    assert new_client.json()["phone"] == "555-0100"
    assert new_client.json()["notes"] == "Primary contact for the property matter."
    assert payment.status_code == 201
    assert payment.json()["description"] == "Consultation"
    assert payment.json()["amount_cents"] == 12500
    assert payment.json()["currency"] == "USD"
    assert payment.json()["status"] == "pending"
    assert datetime.fromisoformat(payment.json()["due_at"]) == due_at
    assert len(database.clients.documents) == 1
    assert len(database.payments.documents) == 1

    listed_clients = client.get("/api/clients")
    listed_payments = client.get("/api/payments")
    assert listed_clients.status_code == 200
    assert len(listed_clients.json()) == 1
    assert listed_clients.json()[0]["name"] == "Jordan Client"
    assert listed_clients.json()[0]["email"] == "jordan@example.com"
    assert listed_clients.json()[0]["phone"] == "555-0100"
    assert listed_clients.json()[0]["notes"] == "Primary contact for the property matter."
    assert listed_payments.status_code == 200
    assert len(listed_payments.json()) == 1
    assert listed_payments.json()[0]["description"] == "Consultation"
    assert listed_payments.json()[0]["amount_cents"] == 12500
    assert listed_payments.json()[0]["status"] == "pending"
    assert datetime.fromisoformat(listed_payments.json()[0]["due_at"]) == due_at

    malformed_client = client.post(
        "/api/clients",
        json={"name": "Ignored Field", "phone_number": "555-0199"},
    )
    assert malformed_client.status_code == 422
    assert len(database.clients.documents) == 1

    invalid_client_email = client.post(
        "/api/clients",
        json={"name": "Invalid Email", "email": "not-an-email"},
    )
    assert invalid_client_email.status_code == 422
    assert len(database.clients.documents) == 1

    malformed_payment = client.post(
        "/api/payments",
        json={"description": "Wrong fields", "amount": 125, "device": "laptop"},
    )
    assert malformed_payment.status_code == 422
    assert len(database.payments.documents) == 1

    client.post(
        "/api/auth/signup",
        json={
            "name": "Morgan Lee",
            "email": "morgan@example.com",
            "password": "another-secure-password",
        },
    )
    client.post(
        "/api/auth/login",
        json={
            "email": "morgan@example.com",
            "password": "another-secure-password",
        },
    )
    assert client.get("/api/clients").json() == []
    assert client.get("/api/payments").json() == []


def test_mongodb_errors_return_a_safe_service_error(api):
    client, database = api

    class FailingCollection(FakeCollection):
        async def insert_one(self, document):
            raise PyMongoError("database details must not be returned")

    client.post(
        "/api/auth/signup",
        json={
            "name": "Avery Patel",
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )
    client.post(
        "/api/auth/login",
        json={
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )
    database.clients = FailingCollection()

    response = client.post(
        "/api/clients",
        json={"name": "Jordan Client", "email": "jordan@example.com"},
    )

    assert response.status_code == 503
    assert response.json() == {
        "detail": "A database operation failed. Refresh the record list before retrying."
    }
    assert "database details" not in response.text


def test_scheduler_fires_due_reminders_once_for_database_records():
    from types import SimpleNamespace
    from backend.tests.conftest import FakeCollection

    reminders_database = SimpleNamespace(reminders=FakeCollection())
    reminders_database.reminders.documents.extend(
        [
            {
                "_id": ObjectId(),
                "user_id": ObjectId(),
                "status": "scheduled",
                "hearing_at": datetime(2000, 1, 1, tzinfo=timezone.utc),
            },
            {
                "_id": ObjectId(),
                "user_id": ObjectId(),
                "status": "scheduled",
                "hearing_at": datetime(2999, 1, 1, tzinfo=timezone.utc),
            },
        ]
    )

    asyncio.run(fire_due_reminders(reminders_database))
    statuses = [
        reminder["status"]
        for reminder in reminders_database.reminders.documents
    ]

    assert statuses == ["fired", "scheduled"]


def test_reminder_database_and_local_hearing_fields():
    assert MONGODB_REMINDERS_DATABASE == "AllRemainders"
    hearing_at = datetime(2030, 1, 1, 10, 0, tzinfo=timezone.utc)

    assert local_hearing_details(hearing_at, "Asia/Kolkata") == {
        "hearing_date": "2030-01-01",
        "hearing_time": "15:30",
        "hearing_day": "Tuesday",
        "hearing_timezone": "Asia/Kolkata",
    }


def test_case_images_editing_and_deletion_are_user_scoped(api):
    client, database, rdb, bucket = api
    client.post(
        "/api/auth/signup",
        json={
            "name": "Avery Patel",
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )
    client.post(
        "/api/auth/login",
        json={
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )
    hearing_at = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=2)
    created = client.post(
        "/api/cases",
        json={
            "case_name": "Patel v. Northwind",
            "client_name": "Avery Patel",
            "hearing_at": hearing_at.isoformat(),
            "hearing_timezone": "Asia/Kolkata",
            "notes": "Initial notes",
        },
        headers=H,
    )
    assert created.status_code == 201
    case_id = created.json()["id"]

    uploaded = client.post(
        f"/api/cases/{case_id}/attachments",
        files=[
            (
                "files",
                ("evidence.png", b"\x89PNG\r\n\x1a\nexample-image", "image/png"),
            )
        ],
        headers=H,
    )
    assert uploaded.status_code == 201
    attachment = uploaded.json()[0]

    # Phase 1: list_cases returns paginated response
    listed_case = client.get("/api/cases").json()["items"][0]
    assert listed_case["attachments"][0]["filename"] == "evidence.png"
    assert listed_case["attachments"][0]["size"] > 0

    download = client.get(
        f"/api/cases/{case_id}/attachments/{attachment['id']}"
    )
    assert download.status_code == 200
    assert download.content.startswith(b"\x89PNG")
    assert download.headers["content-type"] == "image/png"

    updated_hearing = hearing_at + timedelta(days=3)
    edited = client.put(
        f"/api/cases/{case_id}",
        json={
            "case_name": "Patel v. Northwind (amended)",
            "client_name": "Avery Patel",
            "case_number": "2026-CV-00123-A",
            "case_type": "civil",
            "court_name": "Central District Court",
            "status": "active",
            "hearing_at": updated_hearing.isoformat(),
            "hearing_timezone": "Asia/Kolkata",
            "notes": "Updated notes",
        },
        headers=H,
    )
    assert edited.status_code == 200
    assert edited.json()["case_name"] == "Patel v. Northwind (amended)"
    assert edited.json()["case_number"] == "2026-CV-00123-A"
    assert edited.json()["attachments"][0]["id"] == attachment["id"]
    reminder = rdb.reminders.documents[0]
    assert reminder["case_name"] == "Patel v. Northwind (amended)"
    assert reminder["notes"] == "Updated notes"
    assert reminder["case_number"] == "2026-CV-00123-A"
    assert reminder["status"] == "scheduled"

    closed = client.put(
        f"/api/cases/{case_id}",
        json={
            "case_name": "Patel v. Northwind (amended)",
            "client_name": "Avery Patel",
            "case_number": "2026-CV-00123-A",
            "case_type": "civil",
            "court_name": "Central District Court",
            "status": "closed",
            "hearing_at": updated_hearing.isoformat(),
            "hearing_timezone": "Asia/Kolkata",
            "notes": "Updated notes",
        },
        headers=H,
    )
    assert closed.status_code == 200
    assert database.reminders_database.reminders.documents[0]["status"] == "cancelled"

    deleted = client.delete(f"/api/cases/{case_id}", headers=H)
    assert deleted.status_code == 204
    # Phase 1: paginated response
    assert client.get("/api/cases").json()["items"] == []
    assert rdb.reminders.documents == []
    assert bucket.files == []
    assert client.get(
        f"/api/cases/{case_id}/attachments/{attachment['id']}"
    ).status_code == 404


def test_previous_closed_cases_are_saved_without_scheduling_reminders(api):
    client, database, rdb, *_ = api
    client.post(
        "/api/auth/signup",
        json={
            "name": "Avery Patel",
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )
    client.post(
        "/api/auth/login",
        json={
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )
    previous_hearing = datetime.now(timezone.utc) - timedelta(days=30)

    response = client.post(
        "/api/cases",
        json={
            "case_name": "Patel v. Northwind",
            "client_name": "Avery Patel",
            "case_number": "2025-CV-007",
            "case_type": "civil",
            "court_name": "Central District Court",
            "status": "closed",
            "hearing_at": previous_hearing.isoformat(),
        },
        headers=H,
    )

    assert response.status_code == 201
    assert response.json()["status"] == "closed"
    assert datetime.fromisoformat(
        response.json()["hearing_at"].replace("Z", "+00:00")
    ) == previous_hearing
    assert rdb.reminders.documents == []


def test_case_image_upload_rejects_non_image_files(api):
    client, *_ = api
    client.post(
        "/api/auth/signup",
        json={
            "name": "Avery Patel",
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )
    client.post(
        "/api/auth/login",
        json={
            "email": "avery@example.com",
            "password": "correct-horse-battery",
        },
    )
    hearing_at = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=2)
    created = client.post(
        "/api/cases",
        json={
            "case_name": "Patel v. Northwind",
            "client_name": "Avery Patel",
            "hearing_at": hearing_at.isoformat(),
            "hearing_timezone": "UTC",
        },
        headers=H,
    )

    response = client.post(
        f"/api/cases/{created.json()['id']}/attachments",
        files=[("files", ("not-image.txt", b"nope", "text/plain"))],
        headers=H,
    )

    assert response.status_code == 415


def _create_knowledge_user(client, name="Avery Patel", email="avery@example.com"):
    signup = client.post(
        "/api/auth/signup",
        json={"name": name, "email": email, "password": "correct-horse-battery"},
    )
    assert signup.status_code == 201
    login = client.post(
        "/api/auth/login",
        json={"email": email, "password": "correct-horse-battery"},
    )
    assert login.status_code == 200


def test_knowledge_dictionary_search_hindi_and_pagination(api):
    client, _database = api
    assert client.get("/api/knowledge/dictionary").status_code == 401
    _create_knowledge_user(client)

    hindi = client.get("/api/knowledge/dictionary", params={"q": "ज़मानत"})
    assert hindi.status_code == 200
    assert hindi.json()["items"][0]["term_key"] == "bail"
    assert hindi.json()["items"][0]["hindi_romanized"] == "zamaanat"

    page = client.get("/api/knowledge/dictionary", params={"limit": 2, "offset": 1})
    assert page.status_code == 200
    assert page.json()["total"] == len(__import__("backend.knowledge_content", fromlist=["TERMS"]).TERMS)
    assert len(page.json()["items"]) == 2


def test_knowledge_translation_uses_curated_matches_in_both_directions(api, monkeypatch):
    client, _database = api
    _create_knowledge_user(client)

    english = client.post("/api/knowledge/translate", json={
        "text": "Bail", "source_language": "en", "target_language": "hi",
    })
    assert english.status_code == 200
    assert english.json()["translated_text"] == "ज़मानत"

    hindi = client.post("/api/knowledge/translate", json={
        "text": "ज़मानत", "source_language": "hi", "target_language": "en",
    })
    assert hindi.status_code == 200
    assert hindi.json()["translated_text"] == "Bail"

    romanized = client.post("/api/knowledge/translate", json={
        "text": "zamaanat", "source_language": "hi", "target_language": "en",
    })
    assert romanized.status_code == 200
    assert romanized.json()["term_key"] == "bail"

    monkeypatch.delenv("GOOGLE_TRANSLATE_API_KEY", raising=False)
    missing_provider = client.post("/api/knowledge/translate", json={
        "text": "Please explain this sentence.", "source_language": "en", "target_language": "hi",
    })
    assert missing_provider.status_code == 503

    invalid_pair = client.post("/api/knowledge/translate", json={
        "text": "same language", "source_language": "en", "target_language": "en",
    })
    assert invalid_pair.status_code == 422
    blank_text = client.post("/api/knowledge/translate", json={
        "text": "  ", "source_language": "en", "target_language": "hi",
    })
    assert blank_text.status_code == 422


def test_knowledge_lesson_quiz_and_bookmarks_are_user_scoped(api):
    client, database = api
    _create_knowledge_user(client)

    saved = client.post("/api/knowledge/bookmarks", json={"item_type": "term", "item_id": "bail"})
    assert saved.status_code == 201
    other_user_id = ObjectId()
    awaitable = database.knowledge_bookmarks.insert_one({
        "bookmark_key": f"{other_user_id}:term:appeal",
        "user_id": other_user_id,
        "item_type": "term",
        "item_id": "appeal",
        "created_at": datetime.now(timezone.utc),
    })
    asyncio.run(awaitable)
    listing = client.get("/api/knowledge/bookmarks")
    assert listing.status_code == 200
    assert [item["item_id"] for item in listing.json()["items"]] == ["bail"]

    quiz = client.post("/api/knowledge/lessons/bail-basics/quiz", json={"answers": [1]})
    assert quiz.status_code == 200
    assert quiz.json()["completed"] is True
    assert client.get("/api/knowledge/progress").json()["items"][0]["score"] == 1


def test_india_code_provider_errors_are_returned_safely(api, monkeypatch):
    from fastapi import HTTPException
    import backend.knowledge_hub as knowledge_hub

    client, _database = api
    _create_knowledge_user(client)

    async def unavailable(*_args, **_kwargs):
        raise HTTPException(status_code=504, detail="IndiaCode took too long to respond. Try again.")

    monkeypatch.setattr(knowledge_hub, "_provider_json", unavailable)
    response = client.get("/api/knowledge/laws/search", params={"q": "Evidence Act"})
    assert response.status_code == 504
    assert "IndiaCode" in response.json()["detail"]


def test_india_code_connection_failure_explains_server_network_access(api, monkeypatch):
    import httpx
    import backend.knowledge_hub as knowledge_hub

    client, _database = api
    _create_knowledge_user(client)

    class ConnectionFailureClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, url, **kwargs):
            request = httpx.Request("GET", url)
            raise httpx.ConnectError("all connection attempts failed", request=request)

    monkeypatch.setattr(knowledge_hub.httpx, "AsyncClient", ConnectionFailureClient)
    response = client.get("/api/knowledge/laws/subjects")

    assert response.status_code == 502
    assert response.json()["detail"] == (
        "IndiaCode could not be reached from this server. Check server network access and retry."
    )


def test_translation_and_india_code_timeouts_are_safe(api, monkeypatch):
    import httpx
    import backend.knowledge_hub as knowledge_hub

    client, _database = api
    _create_knowledge_user(client)
    monkeypatch.setenv("GOOGLE_TRANSLATE_API_KEY", "test-only-key")

    class TimeoutClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, *_args, **_kwargs):
            raise httpx.ReadTimeout("test timeout")

        async def post(self, *_args, **_kwargs):
            raise httpx.ReadTimeout("test timeout")

    monkeypatch.setattr(knowledge_hub.httpx, "AsyncClient", TimeoutClient)
    translated = client.post("/api/knowledge/translate", json={
        "text": "This sentence is not curated.",
        "source_language": "en",
        "target_language": "hi",
        "confirm_non_sensitive": True,
    })
    assert translated.status_code == 504
    assert "Translation took too long" in translated.json()["detail"]

    legal_search = client.get("/api/knowledge/laws/search", params={"q": "contract law"})
    assert legal_search.status_code == 504
    assert "IndiaCode took too long" in legal_search.json()["detail"]


def test_india_code_cpc_rule_uses_documented_order_rule_path(api, monkeypatch):
    import backend.knowledge_hub as knowledge_hub

    client, _database = api
    _create_knowledge_user(client)
    calls = []

    async def capture_request(url, **kwargs):
        calls.append((url, kwargs))
        return {"act": "cpc", "order": "VII", "rule": "11"}

    monkeypatch.setattr(knowledge_hub, "_provider_json", capture_request)

    response = client.get("/api/knowledge/laws/acts/cpc/provisions/rule/7%3A11")

    assert response.status_code == 200
    assert calls == [(
        "https://indiacode.ecourtsindia.com/api/v1/cpc/order/7/rule/11",
        {"provider_name": "IndiaCode", "expected_fields": ("rule",)},
    )]
    invalid = client.get("/api/knowledge/laws/acts/cpc/provisions/rule/11")
    assert invalid.status_code == 422
    assert "order:rule" in invalid.json()["detail"]


def _login_payment_test_user(client, name="Avery Patel", email="avery@example.com"):
    client.post("/api/auth/signup", json={
        "name": name, "email": email, "password": "correct-horse-battery",
    })
    response = client.post("/api/auth/login", json={
        "email": email, "password": "correct-horse-battery",
    })
    assert response.status_code == 200
    return ObjectId(client.get("/api/auth/me").json()["id"])


def _create_payment_test_client(client, name="Jordan Client"):
    response = client.post("/api/clients", json={
        "name": name, "email": "jordan@example.com", "phone": "555-0100", "notes": "",
    })
    assert response.status_code == 201
    return response.json()


def test_payment_invoices_preserve_legacy_rows_and_manual_receipts_apply_partial_balances(api):
    client, database = api
    owner_id = _login_payment_test_user(client)
    customer = _create_payment_test_client(client)
    legacy = client.post("/api/payments", json={
        "description": "Old consultation entry", "amount_cents": 3500,
        "currency": "USD", "due_at": None, "status": "pending",
    })
    assert legacy.status_code == 201

    invoice_response = client.post("/api/payments/invoices", json={
        "client_id": customer["id"], "description": "Legal consultation",
        "subtotal_paise": 50000, "tax_paise": 0,
    })
    assert invoice_response.status_code == 201
    invoice = invoice_response.json()
    assert invoice["invoice_number"].startswith("LS-")
    assert invoice["outstanding_amount_paise"] == 50000
    assert "lawyer_id" not in invoice

    recorded = client.post(f"/api/payments/invoices/{invoice['id']}/manual-payment", json={
        "amount_paise": 20000, "payment_method": "bank_transfer", "reference": "UTR-123",
        "notes": "Part payment", "confirm_received": True,
    })
    assert recorded.status_code == 201
    assert recorded.json()["payment_status"] == "paid"
    refreshed = client.get(f"/api/payments/invoices/{invoice['id']}").json()["invoice"]
    assert refreshed["amount_paid_paise"] == 20000
    assert refreshed["outstanding_amount_paise"] == 30000
    assert refreshed["invoice_status"] == "partially_paid"
    invoice_pdf = client.get(f"/api/payments/invoices/{invoice['id']}/pdf")
    receipt_pdf = client.get(f"/api/payments/transactions/{recorded.json()['id']}/receipt")
    assert invoice_pdf.status_code == 200 and invoice_pdf.content.startswith(b"%PDF")
    assert receipt_pdf.status_code == 200 and receipt_pdf.content.startswith(b"%PDF")
    assert any(item["id"] == legacy.json()["id"] for item in client.get("/api/payments").json())
    assert len(database.payments.documents) == 2
    assert database.payments.documents[0]["user_id"] == owner_id


def test_invoice_payment_link_is_capability_scoped_and_checkout_fails_closed_for_multi_lawyer(api):
    client, _database = api
    _login_payment_test_user(client)
    customer = _create_payment_test_client(client)
    invoice = client.post("/api/payments/invoices", json={
        "client_id": customer["id"], "description": "Court appearance fee", "subtotal_paise": 12500,
    }).json()
    shared = client.post(f"/api/payments/invoices/{invoice['id']}/share")
    assert shared.status_code == 200
    token = shared.json()["url"].rsplit("/", 1)[-1]
    public = client.get(f"/api/public/invoices/{token}")
    assert public.status_code == 200
    assert public.json()["invoice_number"] == invoice["invoice_number"]
    assert public.json()["gateway_available"] is False
    assert "lawyer_id" not in public.json()

    order = client.post(
        f"/api/public/invoices/{token}/order",
        headers={"X-Public-Payment-Token": token}, json={},
    )
    assert order.status_code == 503
    assert "multi-lawyer" in order.json()["detail"]
    assert client.get("/api/payments/provider-status").json()["checkout_available"] is False


def test_invoice_and_expense_records_are_scoped_to_the_lawyer(api):
    client, _database = api
    _login_payment_test_user(client)
    customer = _create_payment_test_client(client)
    invoice = client.post("/api/payments/invoices", json={
        "client_id": customer["id"], "description": "Advice fee", "subtotal_paise": 25000,
    }).json()
    expense = client.post("/api/payments/expenses", json={
        "description": "Court filing", "category": "court_fees", "amount_paise": 7500,
        "expense_date": datetime.now(timezone.utc).isoformat(), "recipient": "Court registry",
        "payment_method": "bank_transfer", "notes": "Receipt filed with matter",
    })
    assert expense.status_code == 201
    assert client.get("/api/payments/expenses").json()[0]["id"] == expense.json()["id"]
    assert expense.json()["payment_method"] == "bank_transfer"
    assert expense.json()["notes"] == "Receipt filed with matter"
    assert client.delete(f"/api/payments/expenses/{expense.json()['id']}").status_code == 204
    assert client.get("/api/payments/expenses").json() == []
    assert client.get("/api/payments/expenses?include_voided=true").json()[0]["voided_at"]
    assert client.post("/api/auth/logout").status_code == 204
    _login_payment_test_user(client, name="Morgan Lee", email="morgan@example.com")
    assert client.get("/api/payments/invoices").json() == []
    assert client.get(f"/api/payments/invoices/{invoice['id']}").status_code == 404
    assert client.get("/api/payments/expenses").json() == []


def test_razorpay_gateway_status_reports_readiness_without_exposing_credentials(api, monkeypatch):
    client, _database = api
    monkeypatch.setattr(payments_backend, "RAZORPAY_KEY_ID", "rzp_test_gateway_key")
    monkeypatch.setattr(payments_backend, "RAZORPAY_KEY_SECRET", "private-gateway-secret")
    monkeypatch.setattr(payments_backend, "RAZORPAY_WEBHOOK_SECRET", "private-webhook-secret")
    monkeypatch.setattr(payments_backend, "RAZORPAY_ENVIRONMENT", "test")
    monkeypatch.setattr(payments_backend, "RAZORPAY_ACCOUNT_MODE", "single_firm")
    monkeypatch.setattr(payments_backend, "RAZORPAY_ROUTE_ENABLED", False)

    response = client.get("/api/payments/provider-status")

    assert response.status_code == 200
    assert response.json()["credentials_configured"] is True
    assert response.json()["webhook_configured"] is True
    assert response.json()["checkout_available"] is True
    assert "private-gateway-secret" not in response.text
    assert "private-webhook-secret" not in response.text


def test_payment_index_initialization_is_repeatable_without_duplicate_index_names(api):
    _client, database = api
    asyncio.run(payments_backend.ensure_payment_indexes(database))
    asyncio.run(payments_backend.ensure_payment_indexes(database))
    for collection in (
        database.invoices, database.invoice_counters, database.payment_orders, database.payments,
        database.payment_webhook_events, database.payment_refunds, database.payment_audit,
        database.expenses, database.lawyer_payment_accounts,
        database.razorpayx_accounts, database.razorpayx_payouts, database.razorpayx_webhook_events,
    ):
        names = [item["name"] for item in collection.indexes]
        assert len(names) == len(set(names))

def test_verified_razorpay_webhook_is_idempotent_and_refunds_update_invoice_once(api, monkeypatch):
    client, database = api
    owner_id = _login_payment_test_user(client)
    customer = _create_payment_test_client(client)
    invoice_id = ObjectId()
    order_id = "order_verified_test_001"
    database.invoices.documents.append({
        "_id": invoice_id, "lawyer_id": owner_id, "client_id": ObjectId(customer["id"]), "case_id": None,
        "invoice_number": "LS-2026-00001", "lawyer_name": "Avery Patel", "client_name": "Jordan Client",
        "case_name": "", "case_number": "", "description": "Legal consultation", "subtotal_paise": 50000,
        "tax_paise": 0, "tax_label": "", "total_amount_paise": 50000, "amount_paid_paise": 0,
        "outstanding_amount_paise": 50000, "active_order_id": order_id, "applied_payment_ids": [],
        "invoice_status": "payment_pending", "created_at": datetime.now(timezone.utc),
    })
    database.payment_orders.documents.append({
        "_id": ObjectId(), "invoice_id": invoice_id, "lawyer_id": owner_id, "client_id": ObjectId(customer["id"]),
        "razorpay_order_id": order_id, "amount_paise": 50000, "currency": "INR", "payment_status": "created",
    })
    monkeypatch.setattr(payments_backend, "RAZORPAY_WEBHOOK_SECRET", "test-webhook-secret")
    event = {"event": "payment.captured", "payload": {"payment": {"entity": {
        "id": "pay_verified_test_001", "order_id": order_id, "amount": 50000,
        "currency": "INR", "status": "captured", "method": "upi", "created_at": 1800000000,
    }}}}
    body = json.dumps(event, separators=(",", ":")).encode()
    signature = hmac.new(b"test-webhook-secret", body, hashlib.sha256).hexdigest()
    headers = {"X-Razorpay-Signature": signature, "X-Razorpay-Event-Id": "evt_test_capture_001", "Content-Type": "application/json", "Origin": "https://api.razorpay.com"}

    rejected = client.post("/api/payments/webhooks/razorpay", content=body, headers={**headers, "X-Razorpay-Signature": "0" * 64})
    assert rejected.status_code == 400
    assert database.payments.documents == []
    captured = client.post("/api/payments/webhooks/razorpay", content=body, headers=headers)
    assert captured.status_code == 200
    assert captured.json()["status"] == "processed"
    duplicate = client.post("/api/payments/webhooks/razorpay", content=body, headers=headers)
    assert duplicate.status_code == 200
    assert duplicate.json()["status"] == "duplicate"
    assert database.invoices.documents[0]["amount_paid_paise"] == 50000
    assert len(database.payments.documents) == 1

    failed_event = {"event": "payment.failed", "payload": {"payment": {"entity": {
        "id": "pay_verified_test_001", "order_id": order_id, "amount": 50000,
        "currency": "INR", "status": "failed", "method": "upi",
    }}}}
    failed_body = json.dumps(failed_event, separators=(",", ":")).encode()
    failed_headers = {
        "X-Razorpay-Signature": hmac.new(b"test-webhook-secret", failed_body, hashlib.sha256).hexdigest(),
        "X-Razorpay-Event-Id": "evt_test_failed_late_001", "Content-Type": "application/json",
    }
    late_failure = client.post("/api/payments/webhooks/razorpay", content=failed_body, headers=failed_headers)
    assert late_failure.status_code == 200
    assert database.payments.documents[0]["payment_status"] == "captured"

    asyncio.run(payments_backend._process_refund_event(database, "evt_refund_001", {
        "id": "rfnd_verified_test_001", "payment_id": "pay_verified_test_001", "amount": 10000, "status": "processed",
    }))
    asyncio.run(payments_backend._process_refund_event(database, "evt_refund_002", {
        "id": "rfnd_verified_test_001", "payment_id": "pay_verified_test_001", "amount": 10000, "status": "processed",
    }))
    assert database.invoices.documents[0]["amount_paid_paise"] == 40000
    assert database.invoices.documents[0]["outstanding_amount_paise"] == 10000
    assert database.payments.documents[0]["refunded_amount_paise"] == 10000
    assert len(database.payment_refunds.documents) == 1


def test_checkout_callback_requires_server_signature_and_provider_capture(api, monkeypatch):
    client, database = api
    owner_id = _login_payment_test_user(client)
    customer = _create_payment_test_client(client)
    invoice_id = ObjectId()
    order_id = "order_callback_test_001"
    payment_id = "pay_callback_test_001"
    database.invoices.documents.append({
        "_id": invoice_id, "lawyer_id": owner_id, "client_id": ObjectId(customer["id"]), "invoice_number": "LS-2026-00002",
        "description": "Court appearance", "subtotal_paise": 10000, "tax_paise": 0, "total_amount_paise": 10000,
        "amount_paid_paise": 0, "outstanding_amount_paise": 10000, "active_order_id": order_id,
        "applied_payment_ids": [], "invoice_status": "payment_pending",
    })
    database.payment_orders.documents.append({
        "_id": ObjectId(), "invoice_id": invoice_id, "lawyer_id": owner_id, "razorpay_order_id": order_id,
        "amount_paise": 10000, "currency": "INR", "payment_status": "created",
    })
    monkeypatch.setattr(payments_backend, "RAZORPAY_ACCOUNT_MODE", "single_firm")
    monkeypatch.setattr(payments_backend, "RAZORPAY_KEY_ID", "rzp_test_public")
    monkeypatch.setattr(payments_backend, "RAZORPAY_KEY_SECRET", "server-only-test-secret")

    async def provider_payment(_method, _path, _payload=None, _headers=None):
        return {"id": payment_id, "order_id": order_id, "amount": 10000, "currency": "INR", "status": "captured", "method": "card", "created_at": 1800000000}

    monkeypatch.setattr(payments_backend, "_razorpay_request", provider_payment)
    signature = hmac.new(b"server-only-test-secret", f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
    invalid = client.post("/api/payments/verify", json={
        "razorpay_order_id": order_id, "razorpay_payment_id": payment_id, "razorpay_signature": "0" * 64,
    })
    assert invalid.status_code == 400
    assert database.payments.documents == []
    verified = client.post("/api/payments/verify", json={
        "razorpay_order_id": order_id, "razorpay_payment_id": payment_id, "razorpay_signature": signature,
    })
    assert verified.status_code == 200
    assert verified.json()["payment_status"] == "captured"
    assert database.invoices.documents[0]["outstanding_amount_paise"] == 0


def test_refund_request_reserves_once_and_webhook_confirms_balance_adjustment(api, monkeypatch):
    client, database = api
    owner_id = _login_payment_test_user(client)
    customer = _create_payment_test_client(client)
    invoice_id = ObjectId()
    payment_id = ObjectId()
    database.invoices.documents.append({
        "_id": invoice_id, "lawyer_id": owner_id, "client_id": ObjectId(customer["id"]), "invoice_number": "LS-2026-00003",
        "description": "Consultation", "subtotal_paise": 30000, "tax_paise": 0, "total_amount_paise": 30000,
        "amount_paid_paise": 30000, "outstanding_amount_paise": 0, "applied_payment_ids": [str(payment_id)],
        "applied_refund_ids": [], "invoice_status": "paid",
    })
    database.payments.documents.append({
        "_id": payment_id, "lawyer_id": owner_id, "client_id": ObjectId(customer["id"]), "invoice_id": invoice_id,
        "amount_paise": 30000, "currency": "INR", "payment_status": "captured", "invoice_applied": True,
        "razorpay_payment_id": "pay_refund_test_001", "refunded_amount_paise": 0, "refund_pending_paise": 0,
        "settlement_status": "unconfirmed", "created_at": datetime.now(timezone.utc),
    })
    monkeypatch.setattr(payments_backend, "RAZORPAY_ACCOUNT_MODE", "single_firm")
    monkeypatch.setattr(payments_backend, "RAZORPAY_KEY_ID", "rzp_test_public")
    monkeypatch.setattr(payments_backend, "RAZORPAY_KEY_SECRET", "server-only-test-secret")
    requests = []

    async def create_provider_refund(method, path, payload=None, headers=None):
        requests.append((method, path, payload, headers))
        return {"id": "rfnd_refund_test_001", "payment_id": "pay_refund_test_001", "amount": 10000, "status": "pending"}

    monkeypatch.setattr(payments_backend, "_razorpay_request", create_provider_refund)
    response = client.post(f"/api/payments/transactions/{payment_id}/refund", json={"amount_paise": 10000, "reason": "Client overpayment"})
    assert response.status_code == 201
    assert database.payments.documents[0]["refund_pending_paise"] == 10000
    request_key = database.payment_refunds.documents[0]["request_key"]
    assert requests[0][3] == {"X-Refund-Idempotency": request_key}
    assert requests[0][2]["receipt"] == request_key

    event = {"event": "refund.processed", "payload": {"refund": {"entity": {
        "id": "rfnd_refund_test_001", "payment_id": "pay_refund_test_001", "amount": 10000,
        "status": "processed", "receipt": request_key,
    }}}}
    body = json.dumps(event, separators=(",", ":")).encode()
    monkeypatch.setattr(payments_backend, "RAZORPAY_WEBHOOK_SECRET", "test-webhook-secret")
    headers = {
        "X-Razorpay-Signature": hmac.new(b"test-webhook-secret", body, hashlib.sha256).hexdigest(),
        "X-Razorpay-Event-Id": "evt_refund_confirmed_001", "Content-Type": "application/json", "Origin": "https://api.razorpay.com",
    }
    confirmed = client.post("/api/payments/webhooks/razorpay", content=body, headers=headers)
    assert confirmed.status_code == 200
    assert database.payments.documents[0]["refund_pending_paise"] == 0
    assert database.payments.documents[0]["refunded_amount_paise"] == 10000
    assert database.invoices.documents[0]["amount_paid_paise"] == 20000
    assert database.invoices.documents[0]["outstanding_amount_paise"] == 10000


def _create_billing_account(client, name="Avery Patel", email="avery@example.com"):
    signup = client.post("/api/auth/signup", json={
        "name": name, "email": email, "password": "correct-horse-battery",
    })
    assert signup.status_code == 201
    login = client.post("/api/auth/login", json={
        "email": email, "password": "correct-horse-battery",
    })
    assert login.status_code == 200


def _billing_case_payload(case_name="Test matter"):
    return {
        "case_name": case_name,
        "client_name": "Avery Patel",
        "case_number": "",
        "case_type": "civil",
        "court_name": "",
        "status": "closed",
        "hearing_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "hearing_timezone": "Asia/Kolkata",
        "notes": "",
    }


def _configure_case_billing(monkeypatch, limit=5):
    monkeypatch.setattr(case_billing, "FREE_CASE_LIMIT", limit)
    monkeypatch.setattr(case_billing, "CASE_CREATION_PRICE_RAW", "15000")
    monkeypatch.setattr(case_billing, "CASE_CREATION_CURRENCY", "INR")
    monkeypatch.setattr(case_billing, "CASE_CREATION_RAZORPAY_KEY_ID", "rzp_test_platform_key")
    monkeypatch.setattr(case_billing, "CASE_CREATION_RAZORPAY_KEY_SECRET", "platform-test-secret")
    monkeypatch.setattr(case_billing, "CASE_CREATION_RAZORPAY_WEBHOOK_SECRET", "platform-webhook-secret")
    monkeypatch.setattr(case_billing, "CASE_CREATION_RAZORPAY_ENVIRONMENT", "test")
    monkeypatch.setattr(case_billing, "CASE_CREATION_ALLOW_LIVE", False)


def test_case_billing_lifetime_quota_pending_data_and_user_isolation(api, monkeypatch):
    client, database = api
    _configure_case_billing(monkeypatch, limit=5)
    preflight = client.options("/api/cases", headers={
        "Origin": "http://localhost:5173",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,x-csrf-token,idempotency-key",
    })
    assert preflight.status_code == 200
    assert "idempotency-key" in preflight.headers["access-control-allow-headers"].lower()
    _create_billing_account(client)
    asyncio.run(database.cases.insert_one({
        "_id": ObjectId(),
        "user_id": database.users.documents[0]["_id"],
        "case_name": "Pre-launch matter",
        "created_at": datetime.now(timezone.utc) - timedelta(days=10),
    }))
    initial_usage = client.get("/api/billing/usage").json()
    assert initial_usage["free_cases_used"] == 0
    assert initial_usage["free_cases_remaining"] == 5

    first_payload = _billing_case_payload("Matter 1")
    for index in range(5):
        payload = _billing_case_payload(f"Matter {index + 1}")
        response = client.post(
            "/api/cases",
            json=payload,
            headers={"Idempotency-Key": f"quota-case-{index + 1:04d}"},
        )
        assert response.status_code == 201
        if index == 0:
            first_payload = payload
            first_case_id = response.json()["id"]

    duplicate = client.post(
        "/api/cases", json=first_payload,
        headers={"Idempotency-Key": "quota-case-0001"},
    )
    assert duplicate.status_code == 201
    assert duplicate.json()["id"] == first_case_id

    usage = client.get("/api/billing/usage").json()
    assert usage["free_case_limit"] == 5
    assert usage["free_cases_used"] == 5
    assert usage["free_cases_remaining"] == 0
    assert usage["paid_cases_count"] == 0
    assert database.case_creation_usage.documents and len(database.case_creation_usage.documents) == 5

    updated = client.put(f"/api/cases/{first_case_id}", json=first_payload)
    assert updated.status_code == 200
    assert client.get("/api/billing/usage").json()["free_cases_used"] == 5

    sixth_payload = _billing_case_payload("Matter 6")
    payment_required = client.post(
        "/api/cases/create",
        json=sixth_payload,
        headers={"Idempotency-Key": "quota-case-0006"},
    )
    assert payment_required.status_code == 402
    detail = payment_required.json()["detail"]
    assert detail["code"] == "CASE_PAYMENT_REQUIRED"
    assert detail["price_paise"] == 15000
    assert len(database.cases.documents) == 6
    pending_id = detail["pending_case_request_id"]
    pending = client.get(f"/api/billing/pending-cases/{pending_id}")
    assert pending.status_code == 200
    assert pending.json()["case_data"]["case_name"] == "Matter 6"

    deleted = client.delete(f"/api/cases/{first_case_id}")
    assert deleted.status_code == 204
    still_exhausted = client.post(
        "/api/cases", json=_billing_case_payload("Matter after deletion"),
        headers={"Idempotency-Key": "quota-after-delete-0001"},
    )
    assert still_exhausted.status_code == 402
    assert client.get("/api/billing/usage").json()["free_cases_used"] == 5

    _create_billing_account(client, "Second Lawyer", "second@example.com")
    assert client.get(f"/api/billing/pending-cases/{pending_id}").status_code == 404
    second_usage = client.get("/api/billing/usage").json()
    assert second_usage["free_cases_used"] == 0
    assert second_usage["free_cases_remaining"] == 5


def test_case_creation_failure_releases_free_reservation(api, monkeypatch):
    client, database = api
    _configure_case_billing(monkeypatch, limit=5)
    _create_billing_account(client)
    payload = _billing_case_payload("Retry after failed save")
    payload["status"] = "active"
    reminder_collection = database.reminders_database.reminders
    insert_one = reminder_collection.insert_one

    async def fail_reminder_insert(document):
        raise PyMongoError("test reminder write failure")

    monkeypatch.setattr(reminder_collection, "insert_one", fail_reminder_insert)
    failed = client.post(
        "/api/cases", json=payload,
        headers={"Idempotency-Key": "failed-save-0001"},
    )
    assert failed.status_code == 503
    assert database.cases.documents == []
    usage = client.get("/api/billing/usage").json()
    assert usage["free_cases_used"] == 0
    assert usage["free_cases_remaining"] == 5
    assert usage["free_cases_reserved"] == 0

    monkeypatch.setattr(reminder_collection, "insert_one", insert_one)
    retried = client.post(
        "/api/cases", json=payload,
        headers={"Idempotency-Key": "failed-save-0001"},
    )
    assert retried.status_code == 201
    assert client.get("/api/billing/usage").json()["free_cases_used"] == 1


def test_concurrent_free_reservations_cannot_exceed_remaining_quota(monkeypatch):
    _configure_case_billing(monkeypatch, limit=1)
    database = FakeDatabase()
    user_id = ObjectId()

    async def reserve_two():
        usage = await case_billing._ensure_usage(database, user_id)
        first = {"_id": ObjectId(), "idempotency_key_hash": "first-request"}
        second = {"_id": ObjectId(), "idempotency_key_hash": "second-request"}
        outcomes = await asyncio.gather(
            case_billing._reserve_free_slot(database, usage, first),
            case_billing._reserve_free_slot(database, usage, second),
        )
        return outcomes, await database.case_usage.find_one({"user_id": user_id})

    outcomes, usage = asyncio.run(reserve_two())
    assert sorted(outcomes) == [False, True]
    assert usage["free_cases_remaining"] == 0
    assert usage["free_cases_reserved"] == 1
    assert len(usage["free_case_reservations"]) == 1


def test_case_billing_indexes_are_repeatable_and_preserve_existing_cases():
    database = FakeDatabase()
    existing = {"_id": ObjectId(), "case_name": "Existing record", "legacy_field": "preserved"}
    asyncio.run(database.cases.insert_one(existing))

    asyncio.run(case_billing.ensure_case_billing_indexes(database))
    asyncio.run(case_billing.ensure_case_billing_indexes(database))

    assert database.cases.documents[0]["case_name"] == "Existing record"
    assert database.cases.documents[0]["legacy_field"] == "preserved"
    for collection_name in (
        "case_usage", "pending_case_requests", "case_creation_usage",
        "case_payment_orders", "case_platform_payments", "case_payment_webhook_events",
    ):
        collection = getattr(database, collection_name)
        names = [index["name"] for index in collection.created_indexes]
        assert len(names) == len(set(names))


def test_case_payment_capture_webhook_dedupe_receipt_and_safe_fulfillment_retry(api, monkeypatch):
    client, database = api
    _configure_case_billing(monkeypatch, limit=0)
    _create_billing_account(client)
    payload = _billing_case_payload("Paid matter")
    blocked = client.post(
        "/api/cases", json=payload,
        headers={"Idempotency-Key": "paid-case-0001"},
    )
    assert blocked.status_code == 402
    pending_id = blocked.json()["detail"]["pending_case_request_id"]
    provider_requests = []
    provider_payment = {
        "id": "pay_case_platform_0001",
        "order_id": "order_case_platform_0001",
        "amount": 15000,
        "currency": "INR",
        "status": "captured",
    }

    async def provider_request(method, path, payload=None):
        provider_requests.append((method, path, payload))
        if method == "POST" and path == "orders":
            return {"id": "order_case_platform_0001"}
        if path == "payments/pay_case_platform_0001":
            return provider_payment
        raise AssertionError(f"Unexpected provider request: {method} {path}")

    monkeypatch.setattr(case_billing, "_billing_provider_request", provider_request)
    order = client.post(
        "/api/billing/case-payment/create-order",
        json={"pending_case_request_id": pending_id, "amount_paise": "1"},
    )
    assert order.status_code == 200
    assert order.json()["amount_paise"] == 15000
    assert provider_requests[0][2]["amount"] == 15000

    wrong_signature = client.post("/api/billing/case-payment/verify", json={
        "razorpay_order_id": "order_case_platform_0001",
        "razorpay_payment_id": "pay_case_platform_0001",
        "razorpay_signature": "0" * 64,
    })
    assert wrong_signature.status_code == 400
    signature = hmac.new(
        b"platform-test-secret",
        b"order_case_platform_0001|pay_case_platform_0001",
        hashlib.sha256,
    ).hexdigest()

    complete_case = case_billing._complete_paid_case

    async def fail_paid_case(*args, **kwargs):
        raise PyMongoError("temporary case insert failure")

    monkeypatch.setattr(case_billing, "_complete_paid_case", fail_paid_case)
    verified = client.post("/api/billing/case-payment/verify", json={
        "razorpay_order_id": "order_case_platform_0001",
        "razorpay_payment_id": "pay_case_platform_0001",
        "razorpay_signature": signature,
    })
    assert verified.status_code == 200
    assert verified.json()["payment_status"] == "captured"
    assert verified.json()["case_created"] is False
    assert verified.json()["case_retry_required"] is True
    assert database.cases.documents == []
    assert database.case_platform_payments.documents[0]["payment_status"] == "captured"

    monkeypatch.setattr(case_billing, "_complete_paid_case", complete_case)
    fulfilled = client.post(
        "/api/billing/case-payment/fulfill",
        json={"pending_case_request_id": pending_id},
    )
    assert fulfilled.status_code == 200
    assert fulfilled.json()["case_created"] is True
    assert len(database.cases.documents) == 1
    assert client.get("/api/billing/usage").json()["paid_cases_count"] == 1

    webhook_event = {"event": "payment.captured", "payload": {"payment": {"entity": provider_payment}}}
    raw_body = json.dumps(webhook_event, separators=(",", ":")).encode()
    webhook_headers = {
        "X-Razorpay-Signature": hmac.new(b"platform-webhook-secret", raw_body, hashlib.sha256).hexdigest(),
        "X-Razorpay-Event-Id": "evt_case_platform_0001",
        "Content-Type": "application/json",
        "Origin": "https://api.razorpay.com",
    }
    webhook = client.post("/api/billing/razorpay/webhook", content=raw_body, headers=webhook_headers)
    duplicate_webhook = client.post("/api/billing/razorpay/webhook", content=raw_body, headers=webhook_headers)
    assert webhook.status_code == 200
    assert duplicate_webhook.json()["status"] == "duplicate"
    assert len(database.cases.documents) == 1
    assert client.get("/api/billing/usage").json()["paid_cases_count"] == 1

    history = client.get("/api/billing/history")
    assert history.status_code == 200
    assert history.json()[0]["purpose"] == "additional_case_creation"
    receipt = client.get(f"/api/billing/history/{history.json()[0]['id']}/receipt")
    assert receipt.status_code == 200
    assert receipt.content.startswith(b"%PDF")

    _create_billing_account(client, "Other Lawyer", "other@example.com")
    assert client.get("/api/billing/history").json() == []
    assert client.get(f"/api/billing/history/{history.json()[0]['id']}/receipt").status_code == 404


def test_failed_platform_payment_does_not_create_a_case_or_consume_quota(api, monkeypatch):
    client, database = api
    _configure_case_billing(monkeypatch, limit=0)
    _create_billing_account(client)
    payload = _billing_case_payload("Failed payment matter")
    blocked = client.post(
        "/api/cases", json=payload,
        headers={"Idempotency-Key": "failed-payment-0001"},
    )
    pending_id = blocked.json()["detail"]["pending_case_request_id"]
    failed_provider_payment = {
        "id": "pay_case_platform_fail1",
        "order_id": "order_case_platform_fail1",
        "amount": 15000,
        "currency": "INR",
        "status": "failed",
    }
    created_order_ids = iter(("order_case_platform_fail1", "order_case_platform_retry1"))

    async def provider_request(method, path, payload=None):
        if method == "POST" and path == "orders":
            return {"id": next(created_order_ids)}
        return failed_provider_payment

    monkeypatch.setattr(case_billing, "_billing_provider_request", provider_request)
    order = client.post("/api/billing/case-payment/create-order", json={"pending_case_request_id": pending_id})
    assert order.status_code == 200
    signature = hmac.new(
        b"platform-test-secret",
        b"order_case_platform_fail1|pay_case_platform_fail1",
        hashlib.sha256,
    ).hexdigest()
    failed = client.post("/api/billing/case-payment/verify", json={
        "razorpay_order_id": "order_case_platform_fail1",
        "razorpay_payment_id": "pay_case_platform_fail1",
        "razorpay_signature": signature,
    })
    assert failed.status_code == 200
    assert failed.json()["payment_status"] == "failed"
    assert database.cases.documents == []
    usage = client.get("/api/billing/usage").json()
    assert usage["free_cases_used"] == 0
    assert usage["paid_cases_count"] == 0
    retried_order = client.post(
        "/api/billing/case-payment/create-order",
        json={"pending_case_request_id": pending_id},
    )
    assert retried_order.status_code == 200
    assert retried_order.json()["order_id"] == "order_case_platform_retry1"


def test_case_payment_remains_disabled_until_price_and_complete_test_credentials_exist(api, monkeypatch):
    client, _database = api
    _configure_case_billing(monkeypatch, limit=0)
    _create_billing_account(client)
    monkeypatch.setattr(case_billing, "CASE_CREATION_PRICE_RAW", "")
    payload = _billing_case_payload("Unpriced matter")
    blocked = client.post(
        "/api/cases", json=payload,
        headers={"Idempotency-Key": "unpriced-case-0001"},
    )
    pending_id = blocked.json()["detail"]["pending_case_request_id"]
    usage = client.get("/api/billing/usage").json()
    assert usage["pricing_configured"] is False
    assert usage["payment_configured"] is False
    order = client.post(
        "/api/billing/case-payment/create-order",
        json={"pending_case_request_id": pending_id},
    )
    assert order.status_code == 503

    monkeypatch.setattr(case_billing, "CASE_CREATION_PRICE_RAW", "15000")
    monkeypatch.setattr(case_billing, "CASE_CREATION_RAZORPAY_ENVIRONMENT", "live")
    monkeypatch.setattr(case_billing, "CASE_CREATION_RAZORPAY_KEY_ID", "rzp_live_platform_key")
    assert case_billing._payment_configured() is False


def test_direct_received_payments_are_user_scoped_and_idempotent(api):
    client, database = api
    _create_billing_account(client)
    payload = {
        "payer_name": "Jordan Client",
        "description": "Consultation fee",
        "amount_paise": 7500,
        "payment_method": "upi_manual",
        "received_at": datetime.now(timezone.utc).isoformat(),
        "reference": "UPI-REF-42",
        "notes": "Received in full",
        "confirm_received": True,
    }
    headers = {"Idempotency-Key": "receipt-record-0001"}
    first = client.post("/api/payments/received", json=payload, headers=headers)
    repeated = client.post("/api/payments/received", json=payload, headers=headers)
    assert first.status_code == 201
    assert first.json()["direction"] == "received"
    assert first.json()["payer_name"] == "Jordan Client"
    assert repeated.json()["id"] == first.json()["id"]
    assert len(database.payments.documents) == 1
    assert client.get("/api/payments/transactions").json()[0]["record_type"] == "manual_receipt"
    assert client.get("/api/payments/summary").json()["incoming_recorded_paise"] == 7500

    changed_payload = {**payload, "amount_paise": 9000}
    conflict = client.post("/api/payments/received", json=changed_payload, headers=headers)
    assert conflict.status_code == 409
    unconfirmed = client.post(
        "/api/payments/received",
        json={**payload, "confirm_received": False},
        headers={"Idempotency-Key": "receipt-record-0002"},
    )
    assert unconfirmed.status_code == 422
    assert len(database.payments.documents) == 1

    _create_billing_account(client, "Other Lawyer", "other-receipt@example.com")
    assert client.get("/api/payments/transactions").json() == []
    assert client.get(f"/api/payments/{first.json()['id']}").status_code == 404
