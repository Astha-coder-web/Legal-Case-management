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
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.setdefault("JWT_SECRET", "test-secret-that-is-at-least-32-characters-long")
os.environ.setdefault("MONGODB_URI", "mongodb://localhost/test")

import pytest
from bson import ObjectId

from backend.main import (
    MONGODB_REMINDERS_DATABASE,
    fire_due_reminders,
    local_hearing_details,
)

# ---------------------------------------------------------------------------
# All tests use the shared `api` fixture from conftest.py.
# It yields (client, database, reminders_database, attachments_bucket).
# Legacy tests only unpack (client, database) — rdb is accessed via
# database.reminders_database (set by the fixture).
# ---------------------------------------------------------------------------

H = {"X-CSRF-Token": "1"}  # CSRF header required on mutating requests


def test_signup_persists_only_a_password_hash_and_rejects_duplicate_email(api):
    client, database, *_ = api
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

    duplicate_response = client.post(
        "/api/auth/signup",
        json={
            "name": "Another user",
            "email": "avery@example.com",
            "password": "another-secure-password",
        },
    )
    assert duplicate_response.status_code == 409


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
    # Phase 1: field renamed from token_hash → access_token_hash
    assert database.sessions.documents[0]["access_token_hash"]

    assert client.get("/api/auth/me").status_code == 200

    valid_token = client.cookies.get("legalsmart_session")
    client.cookies.set("legalsmart_session", f"x{valid_token[1:]}")
    assert client.get("/api/auth/me").status_code == 401
    client.cookies.set("legalsmart_session", valid_token)

    database.sessions.documents[0]["revoked_at"] = datetime.now(timezone.utc)
    assert client.get("/api/auth/me").status_code == 401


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

    # Phase 1: list_cases returns {"items": [...], "has_more": bool}
    items = client.get("/api/cases").json()["items"]
    assert [item["id"] for item in items] == [response.json()["id"]]

    # Fire due reminders and test delivered endpoint
    reminder["hearing_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    asyncio.run(fire_due_reminders(rdb))
    pending = client.get("/api/reminders/pending")
    assert pending.status_code == 200
    assert len(pending.json()) == 1
    delivered = client.post(
        f"/api/reminders/{pending.json()[0]['id']}/delivered"
    )
    assert delivered.status_code == 204
    assert reminder["status"] == "delivered"
    assert client.get("/api/reminders/pending").json() == []

    # Second user sees no cases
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
        },
        headers=H,
    )
    payment = client.post(
        "/api/payments",
        json={
            "description": "Consultation",
            "amount_cents": 12500,
            "currency": "USD",
            "status": "pending",
        },
        headers=H,
    )

    assert new_client.status_code == 201
    assert new_client.json()["name"] == "Jordan Client"
    assert payment.status_code == 201
    assert payment.json()["amount_cents"] == 12500
    assert len(database.clients.documents) == 1
    assert len(database.payments.documents) == 1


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
    assert rdb.reminders.documents[0]["status"] == "cancelled"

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
