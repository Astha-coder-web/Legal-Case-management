from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bson import ObjectId
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import StreamingResponse
from gridfs.errors import GridFSError
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from pymongo import ASCENDING
from pymongo.errors import PyMongoError

logger = logging.getLogger(__name__)
MAX_PROFILE_PHOTO_BYTES = 2 * 1024 * 1024


class SettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProfileUpdate(SettingsModel):
    name: str | None = Field(default=None, max_length=100)
    phone: str | None = Field(default=None, max_length=40)
    designation: str | None = Field(default=None, max_length=120)
    bar_council_enrollment: str | None = Field(default=None, max_length=120)
    office_address: str | None = Field(default=None, max_length=1000)
    professional_description: str | None = Field(default=None, max_length=2500)
    firm_name: str | None = Field(default=None, max_length=180)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return value
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Full name must not be blank")
        return cleaned

    @field_validator(
        "phone", "designation", "bar_council_enrollment", "office_address",
        "professional_description", "firm_name",
    )
    @classmethod
    def clean_profile_text(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class NotificationPreferences(SettingsModel):
    hearing_reminders_in_app: bool = True
    push_hearing_reminders: bool = False
    push_preview: Literal["private", "detailed"] = "private"


class AppearancePreferences(SettingsModel):
    theme: Literal["system", "light", "dark"] = "system"


class LanguagePreferences(SettingsModel):
    language: Literal["en", "hi"] = "en"
    time_zone: str = "Asia/Kolkata"
    date_format: Literal["DD/MM/YYYY", "DD MMM YYYY", "YYYY-MM-DD"] = "DD MMM YYYY"
    currency: Literal["INR", "USD", "GBP", "EUR"] = "INR"
    number_format: Literal["en-IN", "en-US"] = "en-IN"

    @field_validator("time_zone")
    @classmethod
    def validate_time_zone(cls, value: str) -> str:
        value = value.strip()
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("Choose a valid IANA time zone") from None
        return value


class PaymentPreferences(SettingsModel):
    default_currency: Literal["INR", "USD", "GBP", "EUR"] = "INR"
    invoice_prefix: str = Field(default="LS", max_length=20, pattern=r"^[A-Za-z0-9_-]*$")
    default_due_days: int = Field(default=30, ge=0, le=365)
    default_description: str = Field(default="", max_length=160)
    receipt_branding: Literal["firm", "plain"] = "firm"
    show_due_dates: bool = True
    show_payment_status: bool = True

    @field_validator("default_description")
    @classmethod
    def clean_description(cls, value: str) -> str:
        return value.strip()


class OrganizationUpdate(SettingsModel):
    firm_name: str = Field(default="", max_length=180)
    support_email: EmailStr | None = None
    contact_phone: str = Field(default="", max_length=40)
    office_address: str = Field(default="", max_length=1000)
    logo_url: str | None = Field(default=None, max_length=2000)

    @field_validator("firm_name", "contact_phone", "office_address")
    @classmethod
    def clean_organization_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("logo_url")
    @classmethod
    def validate_logo_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        cleaned = value.strip()
        parsed = urlparse(cleaned)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Logo links must use HTTPS and must not contain credentials")
        return cleaned


class SettingsUpdate(SettingsModel):
    profile: ProfileUpdate | None = None
    notification_preferences: NotificationPreferences | None = None
    appearance_preferences: AppearancePreferences | None = None
    language_preferences: LanguagePreferences | None = None
    payment_preferences: PaymentPreferences | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _organization_key(user: dict[str, Any]) -> str:
    organization_id = user.get("organization_id")
    return str(organization_id) if organization_id else f"user:{user['_id']}"


def _public_organization(document: dict[str, Any] | None) -> dict[str, Any]:
    if not document:
        return {
            "firm_name": "", "support_email": None, "contact_phone": "",
            "office_address": "", "logo_url": None,
        }
    return {
        key: document.get(key)
        for key in ("firm_name", "support_email", "contact_phone", "office_address", "logo_url")
    }


async def _preferences(database: Any, user: dict[str, Any]) -> dict[str, Any]:
    return await database.user_preferences.find_one({"user_id": user["_id"]}) or {}


async def _save_preferences(database: Any, user: dict[str, Any], fields: dict[str, Any]) -> None:
    await database.user_preferences.update_one(
        {"user_id": user["_id"]},
        {"$set": {**fields, "updated_at": _now()}, "$setOnInsert": {"user_id": user["_id"]}},
        upsert=True,
    )


async def _profile_document(database: Any, user: dict[str, Any]) -> dict[str, Any]:
    preferences = await _preferences(database, user)
    profile = preferences.get("profile_preferences", {})
    photo_id = profile.get("profile_photo_id")
    return {
        "name": user.get("name", ""),
        "email": user.get("email", ""),
        "email_verification_status": "verified" if user.get("email_verified_at") else "not_configured",
        "phone": profile.get("phone", ""),
        "designation": profile.get("designation", ""),
        "bar_council_enrollment": profile.get("bar_council_enrollment", ""),
        "office_address": profile.get("office_address", ""),
        "professional_description": profile.get("professional_description", ""),
        "firm_name": profile.get("firm_name", ""),
        "photo_url": "/api/settings/profile/photo" if photo_id else None,
    }


async def _settings_document(database: Any, user: dict[str, Any]) -> dict[str, Any]:
    preferences = await _preferences(database, user)
    organization = await database.organization_settings.find_one(
        {"organization_key": _organization_key(user)}
    )
    return {
        "profile": await _profile_document(database, user),
        "notification_preferences": preferences.get("notification_preferences", {
            "hearing_reminders_in_app": True,
            "push_hearing_reminders": False,
            "push_preview": "private",
        }),
        "appearance_preferences": preferences.get("appearance_preferences", {"theme": "system"}),
        "appearance_configured": bool(preferences.get("appearance_preferences")),
        "language_preferences": preferences.get("language_preferences", {
            "language": "en", "time_zone": "Asia/Kolkata", "date_format": "DD MMM YYYY",
            "currency": "INR", "number_format": "en-IN",
        }),
        "payment_preferences": preferences.get("payment_preferences", {
            "default_currency": "INR", "invoice_prefix": "LS", "default_due_days": 30,
            "default_description": "", "receipt_branding": "firm", "show_due_dates": True,
            "show_payment_status": True,
        }),
        "organization": _public_organization(organization),
        "organization_configured": bool(organization),
    }


def create_settings_router(
    get_database: Any,
    current_user: Any,
    require_admin: Any,
    get_profile_photos_bucket: Any,
) -> APIRouter:
    router = APIRouter(tags=["Settings"])
    database_dependency = Depends(get_database)
    user_dependency = Depends(current_user)
    admin_dependency = Depends(require_admin)
    photo_bucket_dependency = Depends(get_profile_photos_bucket)

    @router.get("/api/settings")
    async def get_settings(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        return await _settings_document(database, user)

    @router.put("/api/settings")
    async def put_settings(
        body: SettingsUpdate,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        updates = body.model_dump(exclude_unset=True)
        if "profile" in updates and body.profile is not None:
            await _save_profile(database, user, body.profile)
        section_fields = {
            field: updates[field]
            for field in (
                "notification_preferences", "appearance_preferences",
                "language_preferences", "payment_preferences",
            )
            if field in updates and updates[field] is not None
        }
        if section_fields:
            await _save_preferences(database, user, section_fields)
        return await _settings_document(database, user)

    @router.get("/api/settings/profile")
    async def get_profile(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        return await _profile_document(database, user)

    @router.put("/api/settings/profile")
    async def put_profile(
        body: ProfileUpdate,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        await _save_profile(database, user, body)
        return await _profile_document(database, user)

    @router.post("/api/settings/profile/photo", status_code=status.HTTP_201_CREATED)
    async def upload_profile_photo(
        file: UploadFile = File(...),
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        bucket: Any = photo_bucket_dependency,
    ) -> dict[str, Any]:
        try:
            content = await file.read(MAX_PROFILE_PHOTO_BYTES + 1)
        finally:
            await file.close()
        if len(content) > MAX_PROFILE_PHOTO_BYTES:
            raise HTTPException(status_code=413, detail="Profile photos must be 2 MB or smaller")
        media_type, extension = _image_type(content)
        if not media_type:
            raise HTTPException(status_code=415, detail="Use a PNG, JPEG, GIF, or WebP profile photo")
        existing_preferences = await _preferences(database, user)
        profile = dict(existing_preferences.get("profile_preferences", {}))
        old_photo_id = profile.get("profile_photo_id")
        stream = bucket.open_upload_stream(
            f"profile-{str(user['_id'])}.{extension}",
            metadata={"user_id": user["_id"], "kind": "profile_photo", "content_type": media_type},
        )
        try:
            await stream.write(content)
            await stream.close()
            profile["profile_photo_id"] = stream._id
            await _save_preferences(database, user, {"profile_preferences": profile})
        except (GridFSError, PyMongoError, OSError):
            try:
                await stream.abort()
            except Exception:
                logger.warning("Profile photo upload rollback failed")
            raise HTTPException(status_code=503, detail="Profile photo could not be saved") from None
        if old_photo_id:
            await _delete_profile_photo(bucket, old_photo_id, user["_id"])
        return await _profile_document(database, user)

    @router.get("/api/settings/profile/photo")
    async def get_profile_photo(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        bucket: Any = photo_bucket_dependency,
    ) -> StreamingResponse:
        preferences = await _preferences(database, user)
        photo_id = preferences.get("profile_preferences", {}).get("profile_photo_id")
        if not photo_id:
            raise HTTPException(status_code=404, detail="No profile photo is set")
        try:
            grid_file = await bucket.open_download_stream(ObjectId(str(photo_id)))
        except (GridFSError, ValueError):
            raise HTTPException(status_code=404, detail="Profile photo not found") from None
        if grid_file.metadata.get("user_id") != user["_id"] or grid_file.metadata.get("kind") != "profile_photo":
            raise HTTPException(status_code=404, detail="Profile photo not found")

        async def photo_chunks():
            while chunk := await grid_file.readchunk():
                yield chunk

        return StreamingResponse(
            photo_chunks(),
            media_type=grid_file.metadata.get("content_type", "application/octet-stream"),
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )

    @router.delete("/api/settings/profile/photo", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_profile_photo(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        bucket: Any = photo_bucket_dependency,
    ) -> None:
        preferences = await _preferences(database, user)
        profile = dict(preferences.get("profile_preferences", {}))
        photo_id = profile.pop("profile_photo_id", None)
        if not photo_id:
            return
        await _save_preferences(database, user, {"profile_preferences": profile})
        await _delete_profile_photo(bucket, photo_id, user["_id"])

    @router.put("/api/settings/notifications")
    async def put_notifications(
        body: NotificationPreferences,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        await _save_preferences(database, user, {"notification_preferences": body.model_dump()})
        return body.model_dump()

    @router.put("/api/settings/appearance")
    async def put_appearance(
        body: AppearancePreferences,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        await _save_preferences(database, user, {"appearance_preferences": body.model_dump()})
        return {**body.model_dump(), "configured": True}

    @router.get("/api/settings/appearance")
    async def get_appearance(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        preferences = await _preferences(database, user)
        return {
            **preferences.get("appearance_preferences", {"theme": "system"}),
            "configured": bool(preferences.get("appearance_preferences")),
        }

    @router.put("/api/settings/language")
    async def put_language(
        body: LanguagePreferences,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        await _save_preferences(database, user, {"language_preferences": body.model_dump()})
        return body.model_dump()

    @router.put("/api/settings/payments")
    async def put_payments(
        body: PaymentPreferences,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        await _save_preferences(database, user, {"payment_preferences": body.model_dump()})
        return body.model_dump()

    @router.put("/api/settings/organization")
    async def put_organization(
        body: OrganizationUpdate,
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        values = body.model_dump()
        if values.get("support_email"):
            values["support_email"] = str(values["support_email"])
        else:
            values["support_email"] = None
        values.update({
            "organization_key": _organization_key(user),
            "updated_at": _now(),
            "updated_by": user["_id"],
        })
        await database.organization_settings.update_one(
            {"organization_key": _organization_key(user)},
            {"$set": values},
            upsert=True,
        )
        return _public_organization(values)

    return router


async def _save_profile(database: Any, user: dict[str, Any], body: ProfileUpdate) -> None:
    values = body.model_dump(exclude_unset=True)
    name = values.pop("name", None)
    existing = await _preferences(database, user)
    profile = dict(existing.get("profile_preferences", {}))
    profile.update(values)
    fields = {"profile_preferences": profile}
    if name is not None:
        await database.users.update_one(
            {"_id": user["_id"]},
            {"$set": {"name": name, "profile_updated_at": _now()}},
        )
        user["name"] = name
    if values or name is not None:
        await _save_preferences(database, user, fields)


def _image_type(content: bytes) -> tuple[str | None, str | None]:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", "gif"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None, None


async def _delete_profile_photo(bucket: Any, photo_id: Any, user_id: ObjectId) -> None:
    try:
        object_id = ObjectId(str(photo_id))
        grid_file = await bucket.open_download_stream(object_id)
        if grid_file.metadata.get("user_id") == user_id and grid_file.metadata.get("kind") == "profile_photo":
            await bucket.delete(object_id)
    except (GridFSError, ValueError):
        logger.info("Prior profile photo was already unavailable")


async def ensure_settings_indexes(database: Any) -> None:
    await database.user_preferences.create_index(
        [("user_id", ASCENDING)], unique=True, name="unique_user_preferences"
    )
    await database.organization_settings.create_index(
        [("organization_key", ASCENDING)], unique=True, name="unique_organization_settings"
    )
    await database.security_audit.create_index(
        [("user_id", ASCENDING), ("created_at", ASCENDING)], name="user_security_audit"
    )
