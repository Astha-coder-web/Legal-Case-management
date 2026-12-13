from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from bson import ObjectId

from backend.main import fire_due_reminders
from backend.tests.conftest import FakeCollection, signup_and_login


ORIGIN_HEADERS = {
    "Origin": "http://localhost:5173",
    "X-CSRF-Token": "test",
}


def test_device_tokens_are_private_and_scoped_to_the_owner(api):
    client, database, *_ = api
    signup_and_login(client)
    token = "test-fcm-token-" + ("a" * 40)

    registered = client.post(
        "/api/notifications/devices",
        json={"fcm_token": token, "device_type": "android"},
        headers=ORIGIN_HEADERS,
    )
    assert registered.status_code == 201
    device = registered.json()
    assert "fcm_token" not in device
    assert database.device_tokens.documents[0]["fcm_token"] == token

    listed = client.get("/api/notifications/devices")
    assert listed.status_code == 200
    assert listed.json() == [device]

    client.post(
        "/api/auth/signup",
        json={
            "name": "Second User",
            "email": "second@example.com",
            "password": "correct-horse-battery",
        },
    )
    client.post(
        "/api/auth/login",
        json={
            "email": "second@example.com",
            "password": "correct-horse-battery",
        },
    )
    assert client.get("/api/notifications/devices").json() == []
    assert client.delete(
        f"/api/notifications/devices/{device['id']}",
        headers=ORIGIN_HEADERS,
    ).status_code == 404


def test_notification_preferences_and_case_update_schedule_a_future_push(api):
    client, _database, reminders_database, *_ = api
    signup_and_login(client)
    created = client.post(
        "/api/cases",
        json={
            "case_name": "Scheduled Matter",
            "client_name": "Client",
            "case_number": "",
            "case_type": "civil",
            "court_name": "",
            "status": "active",
            "hearing_at": "2030-01-01T10:00:00+00:00",
            "hearing_timezone": "UTC",
            "notes": "",
        },
        headers=ORIGIN_HEADERS,
    )
    assert created.status_code == 201
    case_id = created.json()["id"]

    preferences = client.put(
        "/api/settings/notifications",
        json={
            "hearing_reminders_in_app": True,
            "push_hearing_reminders": True,
            "push_preview": "private",
        },
        headers=ORIGIN_HEADERS,
    )
    assert preferences.status_code == 200
    assert preferences.json()["push_hearing_reminders"] is True
    assert client.get("/api/settings").json()["notification_preferences"]["push_preview"] == "private"

    updated = client.put(
        f"/api/cases/{case_id}",
        json={
            "case_name": "Scheduled Matter",
            "client_name": "Client",
            "case_number": "",
            "case_type": "civil",
            "court_name": "",
            "status": "active",
            "hearing_at": "2030-02-01T10:00:00+00:00",
            "hearing_timezone": "Asia/Kolkata",
            "notes": "",
        },
        headers=ORIGIN_HEADERS,
    )
    assert updated.status_code == 200
    assert len(reminders_database.reminders.documents) == 1
    reminder = reminders_database.reminders.documents[0]
    assert reminder["push_status"] == "scheduled"
    assert reminder["hearing_at"] == datetime(2030, 2, 1, 10, 0, tzinfo=timezone.utc)


def test_notification_records_are_owner_scoped_and_can_be_marked_read(api):
    client, database, *_ = api
    user = signup_and_login(client)
    user_id = database.users.documents[0]["_id"]
    notification = {
        "user_id": user_id,
        "reminder_id": ObjectId(),
        "title": "LegalSmart Reminder",
        "message": "Open LegalSmart to view your reminder.",
        "notification_type": "case_hearing",
        "scheduled_at": datetime.now(timezone.utc),
        "sent_at": datetime.now(timezone.utc),
        "delivery_status": "sent",
        "is_read": False,
        "created_at": datetime.now(timezone.utc),
    }
    inserted = await_insert(database.notifications, notification)
    notification_id = str(inserted["_id"])

    listed = client.get("/api/notifications")
    assert listed.status_code == 200
    assert listed.json()[0]["id"] == notification_id
    assert listed.json()[0]["is_read"] is False

    marked = client.post(
        f"/api/notifications/{notification_id}/read",
        headers=ORIGIN_HEADERS,
    )
    assert marked.status_code == 204
    assert database.notifications.documents[0]["is_read"] is True

    client.post(
        "/api/auth/signup",
        json={
            "name": "Other User",
            "email": "other@example.com",
            "password": "correct-horse-battery",
        },
    )
    client.post(
        "/api/auth/login",
        json={
            "email": "other@example.com",
            "password": "correct-horse-battery",
        },
    )
    assert client.get("/api/notifications").json() == []
    assert client.post(
        f"/api/notifications/{notification_id}/read",
        headers=ORIGIN_HEADERS,
    ).status_code == 404


def await_insert(collection, document):
    async def insert():
        result = await collection.insert_one(document)
        document["_id"] = result.inserted_id
        return document

    return asyncio.run(insert())


class FakePushService:
    is_configured = True

    def __init__(self, responses_by_call):
        self.responses_by_call = list(responses_by_call)
        self.calls = []

    def send_multicast(self, tokens, **_kwargs):
        self.calls.append(list(tokens))
        responses = self.responses_by_call.pop(0)
        return SimpleNamespace(responses=responses)


def fcm_response(success=False, code=None):
    error = SimpleNamespace(code=code) if code else None
    return SimpleNamespace(success=success, exception=error)


def test_due_reminder_dispatch_is_persistent_idempotent_and_private():
    from backend.tests.conftest import FakeDatabase

    database = FakeDatabase()
    reminders_database = SimpleNamespace(reminders=FakeCollection())
    user_id = ObjectId()
    reminder_id = ObjectId()
    case_id = ObjectId()
    scheduled_at = datetime(2000, 1, 1, tzinfo=timezone.utc)
    database.user_preferences.documents.append({
        "user_id": user_id,
        "notification_preferences": {
            "push_hearing_reminders": True,
            "push_preview": "private",
        },
    })
    database.device_tokens.documents.append({
        "_id": ObjectId(),
        "user_id": user_id,
        "fcm_token": "device-token-" + ("b" * 40),
        "is_active": True,
    })
    reminders_database.reminders.documents.append({
        "_id": reminder_id,
        "user_id": user_id,
        "case_id": case_id,
        "case_name": "Confidential Case Name",
        "status": "scheduled",
        "push_status": "scheduled",
        "hearing_at": scheduled_at,
    })
    push_service = FakePushService([[fcm_response(success=True)]])

    asyncio.run(fire_due_reminders(reminders_database, database, push_service))
    asyncio.run(fire_due_reminders(reminders_database, database, push_service))

    reminder = reminders_database.reminders.documents[0]
    notification = database.notifications.documents[0]
    assert reminder["status"] == "fired"
    assert reminder["push_status"] == "sent"
    assert notification["delivery_status"] == "sent"
    assert notification["notification_type"] == "case_hearing"
    assert notification["reminder_id"] == reminder_id
    assert "Confidential Case Name" not in notification["message"]
    assert notification["target_path"] == f"/dashboard/cases?caseId={case_id}"
    assert push_service.calls == [[database.device_tokens.documents[0]["fcm_token"]]]


def test_retry_sends_only_to_devices_that_did_not_accept_the_first_attempt():
    from backend.tests.conftest import FakeDatabase

    database = FakeDatabase()
    reminders_database = SimpleNamespace(reminders=FakeCollection())
    user_id = ObjectId()
    reminder_id = ObjectId()
    scheduled_at = datetime(2000, 1, 1, tzinfo=timezone.utc)
    database.user_preferences.documents.append({
        "user_id": user_id,
        "notification_preferences": {"push_hearing_reminders": True},
    })
    devices = [
        {
            "_id": ObjectId(),
            "user_id": user_id,
            "fcm_token": f"device-token-{letter}" + ("c" * 40),
            "is_active": True,
        }
        for letter in ("a", "b")
    ]
    database.device_tokens.documents.extend(devices)
    reminders_database.reminders.documents.append({
        "_id": reminder_id,
        "user_id": user_id,
        "case_id": ObjectId(),
        "status": "scheduled",
        "push_status": "scheduled",
        "hearing_at": scheduled_at,
    })
    push_service = FakePushService([
        [fcm_response(success=True), fcm_response(code="INTERNAL")],
        [fcm_response(success=True)],
    ])

    asyncio.run(fire_due_reminders(reminders_database, database, push_service))
    reminder = reminders_database.reminders.documents[0]
    reminder["push_retry_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    asyncio.run(fire_due_reminders(reminders_database, database, push_service))

    assert reminders_database.reminders.documents[0]["push_status"] == "sent"
    assert push_service.calls == [
        [device["fcm_token"] for device in devices],
        [devices[1]["fcm_token"]],
    ]
    assert len(database.notifications.documents[0]["delivered_device_ids"]) == 2


def test_unregistered_fcm_token_is_deactivated():
    from backend.tests.conftest import FakeDatabase

    database = FakeDatabase()
    reminders_database = SimpleNamespace(reminders=FakeCollection())
    user_id = ObjectId()
    device = {
        "_id": ObjectId(),
        "user_id": user_id,
        "fcm_token": "expired-device-token-" + ("d" * 40),
        "is_active": True,
    }
    database.user_preferences.documents.append({
        "user_id": user_id,
        "notification_preferences": {"push_hearing_reminders": True},
    })
    database.device_tokens.documents.append(device)
    reminders_database.reminders.documents.append({
        "_id": ObjectId(),
        "user_id": user_id,
        "case_id": ObjectId(),
        "status": "scheduled",
        "push_status": "scheduled",
        "hearing_at": datetime(2000, 1, 1, tzinfo=timezone.utc),
    })
    push_service = FakePushService([[fcm_response(code="UNREGISTERED")]])

    asyncio.run(fire_due_reminders(reminders_database, database, push_service))

    assert database.device_tokens.documents[0]["is_active"] is False
    assert database.notifications.documents[0]["delivery_status"] == "failed"
