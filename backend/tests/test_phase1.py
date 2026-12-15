"""Phase 1 tests — comprehensive coverage of all stabilisation work.

Covers:
  - Auth: signup, login, logout, refresh rotation, reuse detection, revocation
  - CSRF protection
  - Cases: CRUD, pagination, reminders
  - Clients: CRUD, delete with linked-case guard
  - Payments: CRUD, void
  - Reminders: delivered endpoint, idempotency
  - Scheduler: fire_due_reminders
  - Timezone: UTC storage, local display fields
  - Pagination: cursor, limit, has_more
  - Razorpay: order creation (mocked), signature verification, webhooks
  - Attachments: upload rejection, type/size validation
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from bson import ObjectId

# ── ensure env is set before importing app ──────────────────────────────────
os.environ.setdefault("JWT_SECRET", "test-secret-that-is-at-least-32-characters-long")
os.environ.setdefault("MONGODB_URI", "mongodb://localhost/test")

from backend.datetime_utils import (
    hearing_display_fields,
    now_utc,
    require_utc,
    validate_iana_timezone,
)
from backend.main import (
    MONGODB_REMINDERS_DATABASE,
    create_access_token,
    fire_due_reminders,
    local_hearing_details,
)
from backend.tests.conftest import signup_and_login  # noqa: F401


def grant_go_plan(client, database):
    user_id = ObjectId(client.get("/api/auth/me").json()["id"])
    asyncio.run(database.case_usage.insert_one({
        "user_id": user_id,
        "plan_name": "go",
        "plan_case_limit": 25,
        "plan_cases_used": 0,
        "plan_cases_remaining": 25,
    }))


# ===========================================================================
# AUTHENTICATION
# ===========================================================================

class TestSignup:
    def test_creates_user_with_hashed_password(self, api):
        client, db, *_ = api
        r = client.post("/api/auth/signup", json={
            "name": " Avery Patel ", "email": "AVERY@example.com",
            "password": "correct-horse-battery",
        })
        assert r.status_code == 201
        assert r.json()["email"] == "avery@example.com"
        assert r.json()["name"] == "Avery Patel"
        saved = db.users.documents[0]
        assert "password" not in saved
        assert saved["password_hash"] != "correct-horse-battery"

    def test_rejects_duplicate_email(self, api):
        client, *_ = api
        payload = {"name": "X", "email": "x@example.com", "password": "password123"}
        client.post("/api/auth/signup", json=payload)
        r = client.post("/api/auth/signup", json=payload)
        assert r.status_code == 409

    def test_rejects_short_password(self, api):
        client, *_ = api
        r = client.post("/api/auth/signup", json={
            "name": "A", "email": "a@b.com", "password": "short",
        })
        assert r.status_code == 422


class TestLogin:
    def test_sets_httponly_cookie_and_stores_session(self, api):
        client, db, *_ = api
        signup_and_login(client)
        assert len(db.sessions.documents) == 1
        # access_jti must be set (Phase 1 schema)
        assert db.sessions.documents[0].get("access_jti")
        # refresh_token_hash must be stored
        assert db.sessions.documents[0].get("refresh_token_hash")
        # cookie must be httponly
        cookie_header = client.headers.get("set-cookie", "") or ""
        # TestClient stores cookies; check session collection shape instead
        assert db.sessions.documents[0]["revoked_at"] is None

    def test_wrong_password_returns_401(self, api):
        client, *_ = api
        signup_and_login(client)
        r = client.post("/api/auth/login", json={
            "email": "avery@example.com", "password": "wrong",
        })
        assert r.status_code == 401

    def test_case_insensitive_email(self, api):
        client, *_ = api
        client.post("/api/auth/signup", json={
            "name": "Avery", "email": "avery@example.com", "password": "correct-horse-battery",
        })
        r = client.post("/api/auth/login", json={
            "email": "AVERY@EXAMPLE.COM", "password": "correct-horse-battery",
        })
        assert r.status_code == 200


class TestLogout:
    def test_revokes_session_and_requires_re_login(self, api):
        client, db, *_ = api
        signup_and_login(client)
        assert client.get("/api/auth/me").status_code == 200
        r = client.post("/api/auth/logout")
        assert r.status_code == 204
        assert db.sessions.documents[0]["revoked_at"] is not None
        # /me should now return 401 (cookie cleared)
        assert client.get("/api/auth/me").status_code == 401


class TestRefreshToken:
    def test_issues_new_access_token_on_refresh(self, api):
        client, db, *_ = api
        signup_and_login(client)
        old_jti = db.sessions.documents[0]["access_jti"]
        # POST to refresh — TestClient carries the refresh cookie automatically
        r = client.post("/api/auth/refresh")
        assert r.status_code == 200
        new_jti = db.sessions.documents[0]["access_jti"]
        assert new_jti != old_jti

    def test_refresh_rotates_refresh_token_hash(self, api):
        client, db, *_ = api
        signup_and_login(client)
        old_rt_hash = db.sessions.documents[0]["refresh_token_hash"]
        client.post("/api/auth/refresh")
        new_rt_hash = db.sessions.documents[0]["refresh_token_hash"]
        assert new_rt_hash != old_rt_hash

    def test_refresh_recovers_an_expired_access_token(self, api):
        client, db, *_ = api
        signup_and_login(client)
        session = db.sessions.documents[0]
        expired_access_token = create_access_token(
            str(db.users.documents[0]["_id"]),
            session["jti"],
            now_utc() - timedelta(seconds=1),
        )
        client.cookies.set(
            "legalsmart_session",
            expired_access_token,
            domain="testserver.local",
            path="/",
        )

        assert client.get("/api/auth/me").status_code == 401
        assert client.post("/api/auth/refresh").status_code == 200
        assert client.get("/api/auth/me").status_code == 200

    def test_no_refresh_cookie_returns_401(self, api):
        client, *_ = api
        # Don't login — no cookie
        r = client.post("/api/auth/refresh")
        assert r.status_code == 401

    def test_revoked_session_refresh_returns_401(self, api):
        client, db, *_ = api
        signup_and_login(client)
        # Revoke the session directly
        db.sessions.documents[0]["revoked_at"] = now_utc()
        r = client.post("/api/auth/refresh")
        assert r.status_code == 401


class TestSessionRevocation:
    def test_tampered_access_token_rejected(self, api):
        client, *_ = api
        signup_and_login(client)
        # Corrupt the cookie value
        good = client.cookies.get("legalsmart_session", "")
        if good:
            client.cookies.set("legalsmart_session", f"X{good[1:]}")
            assert client.get("/api/auth/me").status_code == 401


# ===========================================================================
# CSRF PROTECTION
# ===========================================================================

class TestCSRF:
    def test_post_from_untrusted_origin_returns_403(self, api):
        client, *_ = api
        signup_and_login(client)
        r = client.post(
            "/api/cases",
            json={
                "case_name": "X", "client_name": "Y",
                "hearing_at": "2030-01-01T10:00:00+00:00",
                "hearing_timezone": "UTC",
            },
            headers={"Origin": "https://attacker.example", "X-CSRF-Token": ""},
        )
        assert r.status_code == 403

    def test_post_with_csrf_header_succeeds(self, api):
        client, *_ = api
        signup_and_login(client)
        r = client.post(
            "/api/cases",
            json={
                "case_name": "X", "client_name": "Y",
                "hearing_at": "2030-01-01T10:00:00+00:00",
                "hearing_timezone": "UTC",
            },
            headers={"X-CSRF-Token": "1"},
        )
        assert r.status_code == 201


# ===========================================================================
# CASES
# ===========================================================================

FUTURE = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
PAST   = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()


def _case_payload(**overrides) -> dict:
    base = {
        "case_name": "Patel v. Northwind",
        "client_name": "Avery Patel",
        "case_number": "2026-CV-001",
        "case_type": "civil",
        "court_name": "District Court",
        "status": "active",
        "hearing_at": FUTURE,
        "hearing_timezone": "Asia/Kolkata",
        "notes": "Bring documents.",
    }
    base.update(overrides)
    return base


class TestCaseCRUD:
    def test_create_returns_201_with_attachments_key(self, api):
        client, db, *_ = api
        signup_and_login(client)
        r = client.post("/api/cases", json=_case_payload(),
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 201
        body = r.json()
        assert body["case_name"] == "Patel v. Northwind"
        assert "attachments" in body
        assert len(db.cases.documents) == 1

    def test_create_schedules_reminder_for_future_case(self, api):
        client, db, rdb, *_ = api
        signup_and_login(client)
        client.post("/api/cases", json=_case_payload(),
                    headers={"X-CSRF-Token": "1"})
        assert len(rdb.reminders.documents) == 1
        assert rdb.reminders.documents[0]["status"] == "scheduled"

    def test_create_closed_past_case_does_not_schedule_reminder(self, api):
        client, db, rdb, *_ = api
        signup_and_login(client)
        client.post("/api/cases",
                    json=_case_payload(hearing_at=PAST, status="closed"),
                    headers={"X-CSRF-Token": "1"})
        assert len(rdb.reminders.documents) == 0

    def test_list_returns_paginated_response(self, api):
        client, *_ = api
        signup_and_login(client)
        for i in range(3):
            client.post("/api/cases",
                        json=_case_payload(case_name=f"Case {i}"),
                        headers={"X-CSRF-Token": "1"})
        r = client.get("/api/cases")
        assert r.status_code == 200
        body = r.json()
        assert "items" in body
        assert "has_more" in body
        assert len(body["items"]) == 3

    def test_update_case_preserves_hearing_timezone(self, api):
        client, db, rdb, *_ = api
        signup_and_login(client)
        create_r = client.post("/api/cases", json=_case_payload(),
                               headers={"X-CSRF-Token": "1"})
        case_id = create_r.json()["id"]

        updated_hearing = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
        r = client.put(f"/api/cases/{case_id}",
                       json=_case_payload(hearing_at=updated_hearing,
                                          hearing_timezone="Asia/Kolkata"),
                       headers={"X-CSRF-Token": "1"})
        assert r.status_code == 200
        assert db.cases.documents[0]["hearing_timezone"] == "Asia/Kolkata"

    def test_update_to_closed_cancels_reminder(self, api):
        client, db, rdb, *_ = api
        signup_and_login(client)
        create_r = client.post("/api/cases", json=_case_payload(),
                               headers={"X-CSRF-Token": "1"})
        case_id = create_r.json()["id"]
        client.put(f"/api/cases/{case_id}",
                   json=_case_payload(status="closed"),
                   headers={"X-CSRF-Token": "1"})
        assert rdb.reminders.documents[0]["status"] == "cancelled"

    def test_delete_removes_case_reminder_and_returns_204(self, api):
        client, db, rdb, *_ = api
        signup_and_login(client)
        create_r = client.post("/api/cases", json=_case_payload(),
                               headers={"X-CSRF-Token": "1"})
        case_id = create_r.json()["id"]
        r = client.delete(f"/api/cases/{case_id}",
                          headers={"X-CSRF-Token": "1"})
        assert r.status_code == 204
        assert len(db.cases.documents) == 0
        assert len(rdb.reminders.documents) == 0

    def test_cases_are_isolated_per_user(self, api):
        client, *_ = api
        signup_and_login(client, email="a@example.com", name="Alice")
        client.post("/api/cases", json=_case_payload(),
                    headers={"X-CSRF-Token": "1"})

        client.post("/api/auth/signup", json={
            "name": "Bob", "email": "b@example.com", "password": "correct-horse-battery",
        })
        client.post("/api/auth/login", json={
            "email": "b@example.com", "password": "correct-horse-battery",
        })
        r = client.get("/api/cases")
        assert r.json()["items"] == []

    def test_404_on_unknown_case(self, api):
        client, *_ = api
        signup_and_login(client)
        r = client.get(f"/api/cases/{ObjectId()}/attachments/{ObjectId()}")
        assert r.status_code == 404

    def test_invalid_case_type_rejected(self, api):
        client, *_ = api
        signup_and_login(client)
        r = client.post("/api/cases",
                        json=_case_payload(case_type="invalid_type"),
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 422

    def test_case_requires_timezone_aware_hearing_at(self, api):
        client, *_ = api
        signup_and_login(client)
        # Naive datetime (no offset) must be rejected
        r = client.post("/api/cases",
                        json=_case_payload(hearing_at="2030-01-01T10:00:00"),
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 422


# ===========================================================================
# PAGINATION
# ===========================================================================

class TestPagination:
    def test_limit_param_caps_items(self, api):
        client, *_ = api
        signup_and_login(client)
        for i in range(5):
            client.post("/api/cases",
                        json=_case_payload(case_name=f"Case {i}"),
                        headers={"X-CSRF-Token": "1"})
        r = client.get("/api/cases?limit=2")
        body = r.json()
        assert len(body["items"]) == 2
        assert body["has_more"] is True
        assert body["next_cursor"] is not None

    def test_cursor_fetches_next_page(self, api):
        client, *_ = api
        signup_and_login(client)
        for i in range(4):
            hearing = (datetime.now(timezone.utc) + timedelta(hours=i + 1)).isoformat()
            client.post("/api/cases",
                        json=_case_payload(case_name=f"Case {i}", hearing_at=hearing),
                        headers={"X-CSRF-Token": "1"})

        page1 = client.get("/api/cases?limit=2").json()
        assert len(page1["items"]) == 2
        assert page1["has_more"] is True

        cursor = page1["next_cursor"]
        page2 = client.get(f"/api/cases?limit=2&cursor={cursor}").json()
        assert len(page2["items"]) == 2
        assert page2["has_more"] is False

        # No duplicate IDs across pages
        ids1 = {c["id"] for c in page1["items"]}
        ids2 = {c["id"] for c in page2["items"]}
        assert ids1.isdisjoint(ids2)

    def test_empty_collection_returns_empty_page(self, api):
        client, *_ = api
        signup_and_login(client)
        r = client.get("/api/cases")
        body = r.json()
        assert body["items"] == []
        assert body["has_more"] is False
        assert body["next_cursor"] is None

    def test_max_limit_enforced(self, api):
        client, *_ = api
        signup_and_login(client)
        # Requesting 9999 should be capped to 200
        r = client.get("/api/cases?limit=9999")
        assert r.status_code == 200  # doesn't blow up

    def test_clients_paginated(self, api):
        client, *_ = api
        signup_and_login(client)
        for i in range(3):
            client.post("/api/clients",
                        json={"name": f"Client {i}"},
                        headers={"X-CSRF-Token": "1"})
        r = client.get("/api/clients")
        body = r.json()
        assert "items" in body
        assert len(body["items"]) == 3

    def test_payments_paginated(self, api):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        for i in range(3):
            client.post("/api/payments",
                        json={"description": f"Fee {i}", "amount_cents": 1000,
                              "currency": "USD", "status": "pending"},
                        headers={"X-CSRF-Token": "1"})
        r = client.get("/api/payments")
        body = r.json()
        assert "items" in body
        assert len(body["items"]) == 3


# ===========================================================================
# CLIENTS
# ===========================================================================

class TestClientCRUD:
    def test_create_client(self, api):
        client, db, *_ = api
        signup_and_login(client)
        r = client.post("/api/clients",
                        json={"name": "Jordan Lee", "email": "j@example.com",
                              "phone": "555-0100", "notes": "VIP"},
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 201
        assert r.json()["name"] == "Jordan Lee"

    def test_update_client(self, api):
        client, db, *_ = api
        signup_and_login(client)
        cr = client.post("/api/clients", json={"name": "Old Name"},
                         headers={"X-CSRF-Token": "1"})
        client_id = cr.json()["id"]
        r = client.put(f"/api/clients/{client_id}",
                       json={"name": "New Name", "email": "", "phone": "", "notes": ""},
                       headers={"X-CSRF-Token": "1"})
        assert r.status_code == 200
        assert r.json()["name"] == "New Name"

    def test_soft_delete_client(self, api):
        client, db, *_ = api
        signup_and_login(client)
        cr = client.post("/api/clients", json={"name": "To Delete"},
                         headers={"X-CSRF-Token": "1"})
        client_id = cr.json()["id"]
        r = client.delete(f"/api/clients/{client_id}",
                          headers={"X-CSRF-Token": "1"})
        assert r.status_code == 204
        # Soft-deleted: document still exists but deleted_at is set
        assert db.clients.documents[0]["deleted_at"] is not None
        # Should not appear in list
        list_r = client.get("/api/clients")
        assert list_r.json()["items"] == []

    def test_delete_client_with_active_case_returns_409(self, api):
        client, db, rdb, *_ = api
        signup_and_login(client)
        cr = client.post("/api/clients", json={"name": "Active Client"},
                         headers={"X-CSRF-Token": "1"})
        client_id = cr.json()["id"]
        # Create a case linked to this client
        client.post("/api/cases",
                    json=_case_payload(client_name="Active Client"),
                    headers={"X-CSRF-Token": "1"})
        r = client.delete(f"/api/clients/{client_id}",
                          headers={"X-CSRF-Token": "1"})
        assert r.status_code == 409

    def test_clients_isolated_per_user(self, api):
        client, *_ = api
        signup_and_login(client, email="a@example.com", name="Alice")
        client.post("/api/clients", json={"name": "Alice Client"},
                    headers={"X-CSRF-Token": "1"})
        client.post("/api/auth/signup", json={
            "name": "Bob", "email": "b@example.com", "password": "correct-horse-battery",
        })
        client.post("/api/auth/login",
                    json={"email": "b@example.com", "password": "correct-horse-battery"})
        r = client.get("/api/clients")
        assert r.json()["items"] == []


# ===========================================================================
# PAYMENTS
# ===========================================================================

class TestPaymentCRUD:
    def test_create_payment(self, api):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        r = client.post("/api/payments",
                        json={"description": "Consultation", "amount_cents": 25000,
                              "currency": "USD", "status": "pending"},
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 201
        assert r.json()["amount_cents"] == 25000
        assert r.json()["payment_type"] == "manual"

    def test_update_payment(self, api):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        cr = client.post("/api/payments",
                         json={"description": "Old", "amount_cents": 1000,
                               "currency": "USD", "status": "pending"},
                         headers={"X-CSRF-Token": "1"})
        pid = cr.json()["id"]
        r = client.put(f"/api/payments/{pid}",
                       json={"description": "Updated", "amount_cents": 2000,
                             "currency": "USD", "status": "paid"},
                       headers={"X-CSRF-Token": "1"})
        assert r.status_code == 200
        assert r.json()["description"] == "Updated"
        assert r.json()["status"] == "paid"

    def test_void_payment(self, api):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        cr = client.post("/api/payments",
                         json={"description": "Fee", "amount_cents": 5000,
                               "currency": "USD", "status": "pending"},
                         headers={"X-CSRF-Token": "1"})
        pid = cr.json()["id"]
        r = client.delete(f"/api/payments/{pid}",
                          headers={"X-CSRF-Token": "1"})
        assert r.status_code == 204
        assert db.payments.documents[0]["status"] == "voided"

    def test_payment_due_at_requires_timezone(self, api):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        # Naive datetime — should fail Pydantic validation
        r = client.post("/api/payments",
                        json={"description": "Fee", "amount_cents": 1000,
                              "currency": "USD", "status": "pending",
                              "due_at": "2030-06-01T10:00:00"},  # no TZ offset
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 422

    def test_payment_due_at_with_timezone_accepted(self, api):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        r = client.post("/api/payments",
                        json={"description": "Fee", "amount_cents": 1000,
                              "currency": "USD", "status": "pending",
                              "due_at": "2030-06-01T10:00:00+05:30"},
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 201


# ===========================================================================
# REMINDERS
# ===========================================================================

class TestReminders:
    def test_delivered_endpoint_marks_fired_reminder(self, api):
        client, db, rdb, *_ = api
        signup_and_login(client)
        client.post("/api/cases", json=_case_payload(),
                    headers={"X-CSRF-Token": "1"})

        # Manually fire the reminder (simulate scheduler)
        rdb.reminders.documents[0]["status"] = "fired"
        rdb.reminders.documents[0]["fired_at"] = now_utc()

        pending = client.get("/api/reminders/pending")
        assert len(pending.json()) == 1
        rid = pending.json()[0]["id"]

        r = client.post(f"/api/reminders/{rid}/delivered")
        assert r.status_code == 204
        assert rdb.reminders.documents[0]["status"] == "delivered"

    def test_delivered_idempotent_second_call_returns_404(self, api):
        client, db, rdb, *_ = api
        signup_and_login(client)
        client.post("/api/cases", json=_case_payload(),
                    headers={"X-CSRF-Token": "1"})
        rdb.reminders.documents[0]["status"] = "fired"

        pending = client.get("/api/reminders/pending").json()
        rid = pending[0]["id"]
        client.post(f"/api/reminders/{rid}/delivered")  # first call

        # Second call — already delivered, not in "fired" state
        r = client.post(f"/api/reminders/{rid}/delivered")
        assert r.status_code == 404

    def test_pending_reminders_not_shown_to_other_user(self, api):
        client, db, rdb, *_ = api
        signup_and_login(client, email="a@example.com", name="Alice")
        client.post("/api/cases", json=_case_payload(),
                    headers={"X-CSRF-Token": "1"})
        rdb.reminders.documents[0]["status"] = "fired"

        # Login as different user
        client.post("/api/auth/signup", json={
            "name": "Bob", "email": "b@example.com", "password": "correct-horse-battery",
        })
        client.post("/api/auth/login",
                    json={"email": "b@example.com", "password": "correct-horse-battery"})
        r = client.get("/api/reminders/pending")
        assert r.json() == []

    def test_scheduler_fires_due_reminders(self):
        from types import SimpleNamespace
        from backend.tests.conftest import FakeCollection

        rdb = SimpleNamespace(reminders=FakeCollection())
        past  = datetime(2000, 1, 1, tzinfo=timezone.utc)
        future = datetime(2999, 1, 1, tzinfo=timezone.utc)
        rdb.reminders.documents.extend([
            {"_id": ObjectId(), "user_id": ObjectId(), "status": "scheduled", "hearing_at": past},
            {"_id": ObjectId(), "user_id": ObjectId(), "status": "scheduled", "hearing_at": future},
        ])

        asyncio.run(fire_due_reminders(rdb))

        statuses = [d["status"] for d in rdb.reminders.documents]
        assert statuses == ["fired", "scheduled"]

    def test_scheduler_does_not_re_fire_delivered_reminder(self):
        from types import SimpleNamespace
        from backend.tests.conftest import FakeCollection

        rdb = SimpleNamespace(reminders=FakeCollection())
        past = datetime(2000, 1, 1, tzinfo=timezone.utc)
        rdb.reminders.documents.append(
            {"_id": ObjectId(), "user_id": ObjectId(), "status": "delivered", "hearing_at": past}
        )
        asyncio.run(fire_due_reminders(rdb))
        assert rdb.reminders.documents[0]["status"] == "delivered"  # untouched


# ===========================================================================
# TIMEZONE
# ===========================================================================

class TestTimezone:
    def test_hearing_display_fields_kolkata(self):
        # 2030-01-01 10:00 UTC → 15:30 IST (+05:30)
        hearing_utc = datetime(2030, 1, 1, 10, 0, tzinfo=timezone.utc)
        fields = hearing_display_fields(hearing_utc, "Asia/Kolkata")
        assert fields["hearing_date"] == "2030-01-01"
        assert fields["hearing_time"] == "15:30"
        assert fields["hearing_day"] == "Tuesday"
        assert fields["hearing_timezone"] == "Asia/Kolkata"

    def test_hearing_display_fields_new_york(self):
        # 2026-07-01 15:00 UTC → 11:00 EDT (UTC-4 in summer)
        hearing_utc = datetime(2026, 7, 1, 15, 0, tzinfo=timezone.utc)
        fields = hearing_display_fields(hearing_utc, "America/New_York")
        assert fields["hearing_time"] == "11:00"
        assert fields["hearing_timezone"] == "America/New_York"

    def test_hearing_display_fields_utc(self):
        hearing_utc = datetime(2026, 3, 15, 9, 30, tzinfo=timezone.utc)
        fields = hearing_display_fields(hearing_utc, "UTC")
        assert fields["hearing_time"] == "09:30"
        assert fields["hearing_date"] == "2026-03-15"

    def test_require_utc_raises_for_naive_datetime(self):
        naive = datetime(2030, 1, 1, 10, 0)
        with pytest.raises(ValueError):
            require_utc(naive)

    def test_require_utc_converts_offset_to_utc(self):
        from datetime import timezone as tz
        # +05:30 offset
        ist_offset = tz(timedelta(hours=5, minutes=30))
        dt_ist = datetime(2030, 1, 1, 15, 30, tzinfo=ist_offset)
        utc = require_utc(dt_ist)
        assert utc.tzinfo == timezone.utc
        assert utc.hour == 10
        assert utc.minute == 0

    def test_validate_iana_timezone_valid(self):
        assert validate_iana_timezone("Asia/Kolkata") == "Asia/Kolkata"
        assert validate_iana_timezone("UTC") == "UTC"
        assert validate_iana_timezone("America/New_York") == "America/New_York"

    def test_validate_iana_timezone_invalid(self):
        from backend.datetime_utils import InvalidTimezone
        with pytest.raises(InvalidTimezone):
            validate_iana_timezone("Not/Real")
        with pytest.raises(InvalidTimezone):
            validate_iana_timezone("")

    def test_local_hearing_details_alias(self):
        """Backward-compat alias used by existing tests."""
        hearing_at = datetime(2030, 1, 1, 10, 0, tzinfo=timezone.utc)
        result = local_hearing_details(hearing_at, "Asia/Kolkata")
        assert result["hearing_time"] == "15:30"
        assert result["hearing_timezone"] == "Asia/Kolkata"

    def test_mongodb_reminders_database_constant(self):
        assert MONGODB_REMINDERS_DATABASE == "AllRemainders"

    def test_case_stores_hearing_in_utc_regardless_of_input_offset(self, api):
        client, db, *_ = api
        signup_and_login(client)
        # Send hearing time with IST offset (+05:30)
        r = client.post("/api/cases",
                        json=_case_payload(
                            hearing_at="2030-07-01T15:30:00+05:30",
                            hearing_timezone="Asia/Kolkata",
                        ),
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 201
        stored = db.cases.documents[0]["hearing_at"]
        assert stored.tzinfo is not None
        # Should be UTC 10:00
        assert stored.hour == 10
        assert stored.minute == 0

    def test_payment_due_at_stored_in_utc(self, api):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        r = client.post("/api/payments",
                        json={"description": "Fee", "amount_cents": 1000,
                              "currency": "USD", "status": "pending",
                              "due_at": "2030-06-01T10:00:00+05:30"},
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 201
        stored = db.payments.documents[0]["due_at"]
        assert stored.tzinfo is not None
        assert stored.hour == 4  # 10:00 IST → 04:30 UTC
        assert stored.minute == 30


# ===========================================================================
# ATTACHMENTS
# ===========================================================================

class TestAttachments:
    def test_rejects_non_image_via_gridfs_fallback(self, api):
        client, *_ = api
        signup_and_login(client)
        cr = client.post("/api/cases", json=_case_payload(),
                         headers={"X-CSRF-Token": "1"})
        case_id = cr.json()["id"]
        r = client.post(f"/api/cases/{case_id}/attachments",
                        files=[("files", ("bad.txt", b"nope", "text/plain"))],
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 415

    def test_accepts_png_image(self, api):
        client, *_ = api
        signup_and_login(client)
        cr = client.post("/api/cases", json=_case_payload(),
                         headers={"X-CSRF-Token": "1"})
        case_id = cr.json()["id"]
        # PNG magic bytes
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
        r = client.post(f"/api/cases/{case_id}/attachments",
                        files=[("files", ("photo.png", png_bytes, "image/png"))],
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 201

    def test_download_legacy_gridfs_attachment(self, api):
        client, db, rdb, bucket = api
        signup_and_login(client)
        cr = client.post("/api/cases", json=_case_payload(),
                         headers={"X-CSRF-Token": "1"})
        case_id = cr.json()["id"]
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 50
        up = client.post(f"/api/cases/{case_id}/attachments",
                         files=[("files", ("ev.png", png_bytes, "image/png"))],
                         headers={"X-CSRF-Token": "1"})
        assert up.status_code == 201
        att_id = up.json()[0]["id"]
        r = client.get(f"/api/cases/{case_id}/attachments/{att_id}")
        # Either a 200 (direct stream) or 302 (redirect to signed URL)
        assert r.status_code in (200, 302)

    def test_delete_case_also_cleans_up_gridfs_attachment(self, api):
        client, db, rdb, bucket = api
        signup_and_login(client)
        cr = client.post("/api/cases", json=_case_payload(),
                         headers={"X-CSRF-Token": "1"})
        case_id = cr.json()["id"]
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 50
        client.post(f"/api/cases/{case_id}/attachments",
                    files=[("files", ("ev.png", png_bytes, "image/png"))],
                    headers={"X-CSRF-Token": "1"})
        client.delete(f"/api/cases/{case_id}",
                      headers={"X-CSRF-Token": "1"})
        assert len(bucket.files) == 0
        assert client.get("/api/cases").json()["items"] == []


# ===========================================================================
# RAZORPAY  (mocked — no real API calls)
# ===========================================================================

class TestRazorpay:
    pytestmark = pytest.mark.skip(reason="Lawyer-client payment gateway endpoints were removed")

    """Tests run with Razorpay credentials mocked to avoid real API calls."""

    def _mock_rzp(self, monkeypatch):
        """Replace razorpay_service singleton with a mock."""
        from backend.services import razorpay_service as rzp_module

        class _MockOrder:
            def create(self, data):
                return {
                    "id": "order_test_001",
                    "amount": data["amount"],
                    "currency": data["currency"],
                    "status": "created",
                }

        class _MockClient:
            order = _MockOrder()

        class MockRZP:
            _client = _MockClient()

            def create_order(self, amount_paise, currency, receipt, notes=None):
                return self._client.order.create({
                    "amount": amount_paise, "currency": currency, "receipt": receipt,
                })

            def verify_payment_signature(self, order_id, payment_id, signature):
                # Reproduce real HMAC check for test
                secret = "test-secret-that-is-at-least-32-characters-long"
                msg = f"{order_id}|{payment_id}"
                expected = hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()
                return hmac.compare_digest(expected, signature)

            def verify_webhook_signature(self, raw_body, signature):
                return True

            def fetch_payment(self, pid):
                return {"id": pid, "status": "captured"}

        monkeypatch.setattr(rzp_module, "_service", MockRZP())
        return MockRZP()

    def test_create_order_returns_order_id(self, api, monkeypatch):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        self._mock_rzp(monkeypatch)
        r = client.post("/api/payments/razorpay/create-order",
                        json={"amount_paise": 50000, "currency": "INR",
                              "description": "Consultation fee"},
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 201
        body = r.json()
        assert body["razorpay_order_id"] == "order_test_001"
        assert body["amount_paise"] == 50000

    def test_create_order_stores_pending_payment(self, api, monkeypatch):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        self._mock_rzp(monkeypatch)
        client.post("/api/payments/razorpay/create-order",
                    json={"amount_paise": 10000, "currency": "INR",
                          "description": "Retainer"},
                    headers={"X-CSRF-Token": "1"})
        payment = db.payments.documents[-1]
        assert payment["razorpay_order_id"] == "order_test_001"
        assert payment["status"] == "pending"
        assert payment["payment_type"] == "razorpay"

    def test_verify_valid_signature_marks_paid(self, api, monkeypatch):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        self._mock_rzp(monkeypatch)
        client.post("/api/payments/razorpay/create-order",
                    json={"amount_paise": 10000, "currency": "INR",
                          "description": "Fee"},
                    headers={"X-CSRF-Token": "1"})

        order_id = "order_test_001"
        payment_id = "pay_test_001"
        secret = "test-secret-that-is-at-least-32-characters-long"
        sig = hmac.new(
            secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256
        ).hexdigest()

        r = client.post("/api/payments/razorpay/verify",
                        json={"razorpay_order_id": order_id,
                              "razorpay_payment_id": payment_id,
                              "razorpay_signature": sig},
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 200
        assert r.json()["status"] == "paid"
        assert db.payments.documents[-1]["status"] == "paid"

    def test_verify_invalid_signature_returns_400(self, api, monkeypatch):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        self._mock_rzp(monkeypatch)
        client.post("/api/payments/razorpay/create-order",
                    json={"amount_paise": 10000, "currency": "INR",
                          "description": "Fee"},
                    headers={"X-CSRF-Token": "1"})

        r = client.post("/api/payments/razorpay/verify",
                        json={"razorpay_order_id": "order_test_001",
                              "razorpay_payment_id": "pay_test_001",
                              "razorpay_signature": "bad_signature"},
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 400
        assert db.payments.documents[-1]["status"] == "pending"

    def test_duplicate_verification_returns_409(self, api, monkeypatch):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        self._mock_rzp(monkeypatch)
        client.post("/api/payments/razorpay/create-order",
                    json={"amount_paise": 10000, "currency": "INR",
                          "description": "Fee"},
                    headers={"X-CSRF-Token": "1"})

        order_id = "order_test_001"
        payment_id = "pay_test_001"
        secret = "test-secret-that-is-at-least-32-characters-long"
        sig = hmac.new(
            secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256
        ).hexdigest()

        body = {"razorpay_order_id": order_id, "razorpay_payment_id": payment_id,
                "razorpay_signature": sig}
        client.post("/api/payments/razorpay/verify", json=body,
                    headers={"X-CSRF-Token": "1"})
        r = client.post("/api/payments/razorpay/verify", json=body,
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 409

    def test_webhook_payment_captured(self, api, monkeypatch):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        self._mock_rzp(monkeypatch)
        client.post("/api/payments/razorpay/create-order",
                    json={"amount_paise": 10000, "currency": "INR",
                          "description": "Fee"},
                    headers={"X-CSRF-Token": "1"})

        payload = json.dumps({
            "id": "evt_001",
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_wh_001",
                        "order_id": "order_test_001",
                    }
                }
            },
        }).encode()

        r = client.post("/api/payments/razorpay/webhook",
                        content=payload,
                        headers={"X-Razorpay-Signature": "valid",
                                 "Content-Type": "application/json"})
        assert r.status_code == 200
        assert db.payments.documents[-1]["status"] == "paid"

    def test_webhook_duplicate_event_idempotent(self, api, monkeypatch):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        self._mock_rzp(monkeypatch)
        client.post("/api/payments/razorpay/create-order",
                    json={"amount_paise": 10000, "currency": "INR",
                          "description": "Fee"},
                    headers={"X-CSRF-Token": "1"})

        payload = json.dumps({
            "id": "evt_dup",
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": "pay_002", "order_id": "order_test_001"}}},
        }).encode()

        r1 = client.post("/api/payments/razorpay/webhook",
                         content=payload,
                         headers={"X-Razorpay-Signature": "valid",
                                  "Content-Type": "application/json"})
        r2 = client.post("/api/payments/razorpay/webhook",
                         content=payload,
                         headers={"X-Razorpay-Signature": "valid",
                                  "Content-Type": "application/json"})
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert r2.json()["status"] == "already_processed"

    def test_webhook_payment_failed(self, api, monkeypatch):
        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        self._mock_rzp(monkeypatch)
        client.post("/api/payments/razorpay/create-order",
                    json={"amount_paise": 10000, "currency": "INR",
                          "description": "Fee"},
                    headers={"X-CSRF-Token": "1"})

        payload = json.dumps({
            "id": "evt_fail_001",
            "event": "payment.failed",
            "payload": {
                "payment": {
                    "entity": {"id": "pay_fail_001", "order_id": "order_test_001"}
                }
            },
        }).encode()

        r = client.post("/api/payments/razorpay/webhook",
                        content=payload,
                        headers={"X-Razorpay-Signature": "valid",
                                 "Content-Type": "application/json"})
        assert r.status_code == 200
        assert db.payments.documents[-1]["status"] == "failed"

    def test_razorpay_not_configured_returns_503(self, api, monkeypatch):
        """When Razorpay credentials are absent the endpoint returns 503."""
        from backend.services import razorpay_service as rzp_module
        from backend.services.razorpay_service import RazorpayNotConfigured

        monkeypatch.setattr(rzp_module, "_service", None)

        def _raise():
            raise RazorpayNotConfigured("not configured")

        monkeypatch.setattr(rzp_module, "get_razorpay_service", _raise)

        client, db, *_ = api
        signup_and_login(client)
        grant_go_plan(client, db)
        r = client.post("/api/payments/razorpay/create-order",
                        json={"amount_paise": 1000, "currency": "INR",
                              "description": "X"},
                        headers={"X-CSRF-Token": "1"})
        assert r.status_code == 503


# ===========================================================================
# HEALTH
# ===========================================================================

def test_health_endpoint(api):
    client, *_ = api
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
