from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import firebase_admin
from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, HTTPException, Request, status
from firebase_admin import credentials, messaging
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError

from backend import config

logger = logging.getLogger(__name__)
MAX_ACTIVE_DEVICES_PER_USER = 10
MAX_NOTIFICATION_PAGE_SIZE = 100
MAX_DELIVERY_ATTEMPTS = 5
CLAIM_LEASE_SECONDS = 120


class DeviceTokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fcm_token: str = Field(min_length=20, max_length=4096)
    device_type: Literal["web", "android", "ios"] = "web"

    @field_validator("fcm_token")
    @classmethod
    def strip_token(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("FCM token must not be blank")
        return value


class FirebasePushService:
    def __init__(self, app: firebase_admin.App | None):
        self.app = app

    @property
    def is_configured(self) -> bool:
        return self.app is not None

    def send_multicast(
        self,
        tokens: list[str],
        *,
        title: str,
        body: str,
        target_path: str,
        notification_id: str,
    ) -> messaging.BatchResponse:
        if self.app is None:
            raise RuntimeError("Firebase Admin is not configured")
        message = messaging.MulticastMessage(
            tokens=tokens,
            notification=messaging.Notification(title=title, body=body),
            data={
                "target_path": target_path,
                "notification_id": notification_id,
            },
            webpush=messaging.WebpushConfig(
                notification=messaging.WebpushNotification(
                    title=title,
                    body=body,
                    icon="/favicon.svg",
                    tag=f"legalsmart-{notification_id}",
                )
            ),
        )
        return messaging.send_each_for_multicast(message, app=self.app)


_firebase_app: firebase_admin.App | None = None


def initialize_firebase() -> FirebasePushService:
    global _firebase_app

    service_account_file = config.FIREBASE_SERVICE_ACCOUNT_FILE
    if not service_account_file:
        logger.info("FCM is not configured; push delivery is disabled.")
        return FirebasePushService(None)

    path = Path(service_account_file).expanduser()
    if not path.is_file():
        logger.error("FCM service-account file is not available; push delivery is disabled.")
        return FirebasePushService(None)

    try:
        try:
            _firebase_app = firebase_admin.get_app()
        except ValueError:
            options = (
                {"projectId": config.FIREBASE_PROJECT_ID}
                if config.FIREBASE_PROJECT_ID
                else None
            )
            _firebase_app = firebase_admin.initialize_app(
                credentials.Certificate(str(path)),
                options=options,
            )
    except Exception as exc:
        logger.error(
            "Firebase Admin initialization failed (error_type=%s); push delivery is disabled.",
            type(exc).__name__,
        )
        return FirebasePushService(None)

    logger.info("Firebase Admin initialized for push delivery.")
    return FirebasePushService(_firebase_app)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _id_string(value: Any) -> str | None:
    return str(value) if isinstance(value, ObjectId) else None


def _device_response(document: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(document["_id"]),
        "device_type": document.get("device_type", "web"),
        "created_at": document.get("created_at"),
        "updated_at": document.get("updated_at"),
        "is_active": bool(document.get("is_active")),
    }


def _notification_response(document: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(document["_id"]),
        "reminder_id": _id_string(document.get("reminder_id")),
        "title": document.get("title", ""),
        "message": document.get("message", ""),
        "notification_type": document.get("notification_type", ""),
        "scheduled_at": document.get("scheduled_at"),
        "sent_at": document.get("sent_at"),
        "delivery_status": document.get("delivery_status", "pending"),
        "is_read": bool(document.get("is_read")),
        "created_at": document.get("created_at"),
        "target_path": document.get("target_path", "/dashboard"),
    }


def _invalid_fcm_token(error: Exception) -> bool:
    code = str(getattr(error, "code", "")).upper()
    name = type(error).__name__.lower()
    return (
        code in {"UNREGISTERED", "SENDER_ID_MISMATCH"}
        or "unregistered" in name
        or "sendermismatch" in name
    )


async def ensure_push_indexes(database: Any, reminders_database: Any) -> None:
    await database.device_tokens.create_index(
        [("fcm_token", ASCENDING)],
        unique=True,
        name="unique_fcm_token",
    )
    await database.device_tokens.create_index(
        [("user_id", ASCENDING), ("is_active", ASCENDING)],
        name="user_active_device_tokens",
    )
    await database.notifications.create_index(
        [("user_id", ASCENDING), ("created_at", DESCENDING)],
        name="user_notifications_created",
    )
    await database.notifications.create_index(
        [
            ("user_id", ASCENDING),
            ("reminder_id", ASCENDING),
            ("scheduled_at", ASCENDING),
            ("notification_type", ASCENDING),
        ],
        unique=True,
        partialFilterExpression={"reminder_id": {"$type": "objectId"}},
        name="unique_reminder_notification",
    )
    await reminders_database.reminders.create_index(
        [
            ("push_status", ASCENDING),
            ("push_retry_at", ASCENDING),
            ("hearing_at", ASCENDING),
        ],
        name="due_push_reminders",
    )


async def _create_notification(
    database: Any,
    *,
    user_id: ObjectId,
    reminder_id: ObjectId | None,
    title: str,
    message: str,
    notification_type: str,
    scheduled_at: datetime,
    target_path: str,
) -> dict[str, Any]:
    now = _now()
    query = {
        "user_id": user_id,
        "reminder_id": reminder_id,
        "scheduled_at": scheduled_at,
        "notification_type": notification_type,
    }
    existing = await database.notifications.find_one(query)
    if existing:
        return existing

    document = {
        **query,
        "title": title,
        "message": message,
        "target_path": target_path,
        "sent_at": None,
        "delivery_status": "pending",
        "is_read": False,
        "created_at": now,
        "updated_at": now,
        "delivered_device_ids": [],
        "failure_count": 0,
    }
    try:
        result = await database.notifications.insert_one(document)
        document["_id"] = result.inserted_id
        return document
    except DuplicateKeyError:
        existing = await database.notifications.find_one(query)
        if existing:
            return existing
        raise


async def _send_notification_to_devices(
    database: Any,
    push_service: FirebasePushService,
    notification: dict[str, Any],
    devices: list[dict[str, Any]],
) -> dict[str, Any]:
    delivered_ids = set(notification.get("delivered_device_ids", []))
    pending_devices = [
        device for device in devices if device["_id"] not in delivered_ids
    ]
    if not pending_devices:
        return {
            "delivery_status": "sent",
            "success_count": len(delivered_ids),
            "failure_count": 0,
            "retryable": False,
        }

    try:
        batch = await asyncio.to_thread(
            push_service.send_multicast,
            [device["fcm_token"] for device in pending_devices],
            title=notification["title"],
            body=notification["message"],
            target_path=notification["target_path"],
            notification_id=str(notification["_id"]),
        )
    except Exception as exc:
        logger.warning(
            "FCM send failed (notification_id=%s, error_type=%s).",
            notification["_id"],
            type(exc).__name__,
        )
        return {
            "delivery_status": "retrying",
            "success_count": len(delivered_ids),
            "failure_count": len(pending_devices),
            "retryable": True,
        }

    successful = 0
    invalid = 0
    retryable = 0
    for device, response in zip(pending_devices, batch.responses):
        if response.success:
            successful += 1
            await database.notifications.update_one(
                {"_id": notification["_id"]},
                {"$addToSet": {"delivered_device_ids": device["_id"]}},
            )
        else:
            error = response.exception or RuntimeError("FCM delivery failed")
            if _invalid_fcm_token(error):
                invalid += 1
                await database.device_tokens.update_one(
                    {"_id": device["_id"]},
                    {"$set": {"is_active": False, "updated_at": _now()}},
                )
            else:
                retryable += 1

    total_success = len(delivered_ids) + successful
    return {
        "delivery_status": (
            "retrying"
            if retryable
            else "sent"
            if total_success
            else "failed"
        ),
        "success_count": total_success,
        "failure_count": invalid + retryable,
        "retryable": bool(retryable),
    }


async def _dispatch_claimed_reminder(
    database: Any,
    reminders_database: Any,
    push_service: FirebasePushService,
    reminder: dict[str, Any],
) -> None:
    reminder_id = reminder["_id"]
    user_id = reminder["user_id"]
    preferences = await database.user_preferences.find_one({"user_id": user_id})
    notification_preferences = (preferences or {}).get("notification_preferences", {})
    if not notification_preferences.get("push_hearing_reminders", False):
        await reminders_database.reminders.update_one(
            {"_id": reminder_id, "push_status": "sending"},
            {"$set": {"push_status": "disabled", "push_lock_until": _now()}},
        )
        return

    devices = (
        await database.device_tokens.find({"user_id": user_id, "is_active": True})
        .to_list(length=MAX_ACTIVE_DEVICES_PER_USER)
    )
    preview = notification_preferences.get("push_preview", "private")
    if preview == "detailed":
        title = "LegalSmart - Hearing Reminder"
        body = f"Your hearing for {reminder.get('case_name', 'a case')} is scheduled now."
    else:
        title = "LegalSmart Reminder"
        body = "You have a scheduled case hearing. Open LegalSmart to view details."

    case_id = reminder.get("case_id")
    target_path = (
        f"/dashboard/cases?caseId={case_id}"
        if isinstance(case_id, ObjectId)
        else "/dashboard/cases"
    )
    notification = await _create_notification(
        database,
        user_id=user_id,
        reminder_id=reminder_id,
        title=title,
        message=body,
        notification_type="case_hearing",
        scheduled_at=reminder["hearing_at"],
        target_path=target_path,
    )

    if notification.get("delivery_status") == "sent":
        await reminders_database.reminders.update_one(
            {"_id": reminder_id},
            {"$set": {"push_status": "sent", "push_lock_until": _now()}},
        )
        return

    if not devices:
        await database.notifications.update_one(
            {"_id": notification["_id"]},
            {
                "$set": {
                    "delivery_status": "no_devices",
                    "updated_at": _now(),
                }
            },
        )
        await reminders_database.reminders.update_one(
            {"_id": reminder_id},
            {"$set": {"push_status": "no_devices", "push_lock_until": _now()}},
        )
        return

    delivery = await _send_notification_to_devices(
        database, push_service, notification, devices
    )
    now = _now()
    attempt = int(reminder.get("push_attempts", 1))
    retryable = delivery["retryable"] and attempt < MAX_DELIVERY_ATTEMPTS
    retry_at = now + timedelta(seconds=min(30 * (2 ** max(0, attempt - 1)), 3600))
    state = "retry" if retryable else delivery["delivery_status"]
    if delivery["retryable"] and not retryable:
        state = "failed"

    await database.notifications.update_one(
        {"_id": notification["_id"]},
        {
            "$set": {
                "delivery_status": (
                    "partially_sent"
                    if retryable and delivery["success_count"]
                    else "retrying"
                    if retryable
                    else state
                ),
                "sent_at": now if delivery["success_count"] else None,
                "failure_count": delivery["failure_count"],
                "updated_at": now,
            }
        },
    )
    await reminders_database.reminders.update_one(
        {"_id": reminder_id},
        {
            "$set": {
                "push_status": state,
                "push_retry_at": retry_at if retryable else now,
                "push_lock_until": now,
            }
        },
    )
    logger.info(
        "Reminder push processed (reminder_id=%s, status=%s, successful_devices=%s, failures=%s).",
        reminder_id,
        state,
        delivery["success_count"],
        delivery["failure_count"],
    )


async def process_due_push_notifications(
    database: Any,
    reminders_database: Any,
    push_service: FirebasePushService,
) -> None:
    if not push_service.is_configured:
        return

    now = _now()
    candidates = await reminders_database.reminders.find(
        {
            "status": {"$in": ["fired", "delivered"]},
            "push_status": {"$in": ["pending", "retry"]},
            "hearing_at": {"$lte": now},
            "push_retry_at": {"$lte": now},
            "push_lock_until": {"$lte": now},
        }
    ).to_list(length=100)

    for candidate in candidates:
        reminder_id = candidate["_id"]
        claimed = await reminders_database.reminders.find_one_and_update(
            {
                "_id": reminder_id,
                "status": {"$in": ["fired", "delivered"]},
                "push_status": {"$in": ["pending", "retry"]},
                "push_retry_at": {"$lte": now},
                "push_lock_until": {"$lte": now},
            },
            {
                "$set": {
                    "push_status": "sending",
                    "push_lock_until": now + timedelta(seconds=CLAIM_LEASE_SECONDS),
                },
                "$inc": {"push_attempts": 1},
            },
            return_document=ReturnDocument.AFTER,
        )
        if not claimed:
            continue
        try:
            await _dispatch_claimed_reminder(
                database, reminders_database, push_service, claimed
            )
        except Exception as exc:
            logger.error(
                "Reminder push processing failed (reminder_id=%s, error_type=%s).",
                reminder_id,
                type(exc).__name__,
            )
            attempt = int(claimed.get("push_attempts", 1))
            retryable = attempt < MAX_DELIVERY_ATTEMPTS
            retry_at = now + timedelta(
                seconds=min(30 * (2 ** max(0, attempt - 1)), 3600)
            )
            await reminders_database.reminders.update_one(
                {"_id": reminder_id, "push_status": "sending"},
                {
                    "$set": {
                        "push_status": "retry" if retryable else "failed",
                        "push_retry_at": retry_at if retryable else now,
                        "push_lock_until": now,
                    }
                },
            )


def create_push_router(
    get_database: Any,
    current_user: Any,
    csrf_check: Any,
) -> APIRouter:
    router = APIRouter(tags=["Push notifications"])
    database_dependency = Depends(get_database)
    user_dependency = Depends(current_user)

    @router.get("/api/notifications/status")
    async def notification_status(request: Request) -> dict[str, bool]:
        push_service = getattr(request.app.state, "push_service", None)
        return {
            "configured": bool(push_service and push_service.is_configured),
        }

    @router.get("/api/notifications/devices")
    async def list_devices(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> list[dict[str, Any]]:
        devices = await database.device_tokens.find(
            {"user_id": user["_id"]}
        ).sort("created_at", DESCENDING).to_list(length=MAX_NOTIFICATION_PAGE_SIZE)
        return [_device_response(device) for device in devices]

    @router.post("/api/notifications/devices", status_code=status.HTTP_201_CREATED)
    async def register_device(
        body: DeviceTokenCreate,
        request: Request,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        csrf_check(request)
        now = _now()
        existing = await database.device_tokens.find_one(
            {"fcm_token": body.fcm_token}
        )
        if existing and existing["user_id"] != user["_id"]:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This device token is already registered to another account.",
            )
        if existing:
            if not existing.get("is_active"):
                active_count = await database.device_tokens.count_documents(
                    {"user_id": user["_id"], "is_active": True}
                )
                if active_count >= MAX_ACTIVE_DEVICES_PER_USER:
                    raise HTTPException(
                        status.HTTP_409_CONFLICT,
                        "This account already has the maximum number of active devices.",
                    )
            await database.device_tokens.update_one(
                {"_id": existing["_id"], "user_id": user["_id"]},
                {
                    "$set": {
                        "device_type": body.device_type,
                        "is_active": True,
                        "updated_at": now,
                    }
                },
            )
            existing.update(
                {"device_type": body.device_type, "is_active": True, "updated_at": now}
            )
            return _device_response(existing)

        active_count = await database.device_tokens.count_documents(
            {"user_id": user["_id"], "is_active": True}
        )
        if active_count >= MAX_ACTIVE_DEVICES_PER_USER:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This account already has the maximum number of active devices.",
            )
        document = {
            "user_id": user["_id"],
            "fcm_token": body.fcm_token,
            "device_type": body.device_type,
            "created_at": now,
            "updated_at": now,
            "is_active": True,
        }
        try:
            result = await database.device_tokens.insert_one(document)
            document["_id"] = result.inserted_id
        except DuplicateKeyError:
            existing = await database.device_tokens.find_one(
                {"fcm_token": body.fcm_token, "user_id": user["_id"]}
            )
            if not existing:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "This device token is already registered to another account.",
                ) from None
            await database.device_tokens.update_one(
                {"_id": existing["_id"]},
                {"$set": {"is_active": True, "updated_at": now}},
            )
            existing.update({"is_active": True, "updated_at": now})
            document = existing
        return _device_response(document)

    @router.delete(
        "/api/notifications/devices/{device_id}",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    async def deactivate_device(
        device_id: str,
        request: Request,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> None:
        csrf_check(request)
        try:
            object_id = ObjectId(device_id)
        except (InvalidId, TypeError):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Device not found") from None
        result = await database.device_tokens.update_one(
            {"_id": object_id, "user_id": user["_id"]},
            {"$set": {"is_active": False, "updated_at": _now()}},
        )
        if not result.modified_count:
            existing = await database.device_tokens.find_one(
                {"_id": object_id, "user_id": user["_id"], "is_active": False}
            )
            if not existing:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Device not found")

    @router.get("/api/notifications")
    async def list_notifications(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        limit = min(max(1, limit), MAX_NOTIFICATION_PAGE_SIZE)
        items = await database.notifications.find(
            {"user_id": user["_id"]}
        ).sort("created_at", DESCENDING).to_list(length=limit)
        return [_notification_response(item) for item in items]

    @router.post(
        "/api/notifications/{notification_id}/read",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    async def mark_notification_read(
        notification_id: str,
        request: Request,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> None:
        csrf_check(request)
        try:
            object_id = ObjectId(notification_id)
        except (InvalidId, TypeError):
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, "Notification not found"
            ) from None
        result = await database.notifications.update_one(
            {"_id": object_id, "user_id": user["_id"]},
            {"$set": {"is_read": True, "updated_at": _now()}},
        )
        if not result.modified_count:
            existing = await database.notifications.find_one(
                {"_id": object_id, "user_id": user["_id"], "is_read": True}
            )
            if not existing:
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND, "Notification not found"
                )

    @router.post("/api/notifications/test")
    async def send_test_notification(
        request: Request,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        csrf_check(request)
        push_service = getattr(request.app.state, "push_service", None)
        if not push_service or not push_service.is_configured:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Push notifications are not configured on the server.",
            )
        now = _now()
        recent_tests = await database.notifications.count_documents(
            {
                "user_id": user["_id"],
                "notification_type": "test",
                "created_at": {"$gte": now - timedelta(minutes=1)},
            }
        )
        if recent_tests >= 3:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "Please wait before sending another test notification.",
            )
        devices = await database.device_tokens.find(
            {"user_id": user["_id"], "is_active": True}
        ).to_list(length=MAX_ACTIVE_DEVICES_PER_USER)
        if not devices:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Enable push notifications on a device before sending a test.",
            )

        notification = await _create_notification(
            database,
            user_id=user["_id"],
            reminder_id=None,
            title="LegalSmart test notification",
            message="Push notifications are set up on this device.",
            notification_type="test",
            scheduled_at=now,
            target_path="/dashboard/settings",
        )
        delivery = await _send_notification_to_devices(
            database, push_service, notification, devices
        )
        sent_at = now if delivery["success_count"] else None
        await database.notifications.update_one(
            {"_id": notification["_id"]},
            {
                "$set": {
                    "delivery_status": delivery["delivery_status"],
                    "sent_at": sent_at,
                    "failure_count": delivery["failure_count"],
                    "updated_at": _now(),
                }
            },
        )
        if not delivery["success_count"]:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "The test notification could not be delivered. Check the backend log and Firebase configuration.",
            )
        notification.update(
            {
                "delivery_status": delivery["delivery_status"],
                "sent_at": sent_at,
            }
        )
        return _notification_response(notification)

    return router
