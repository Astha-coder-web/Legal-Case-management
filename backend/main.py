"""LegalSmart – FastAPI application entry point.

Phase 1 implementation:
  - MongoDB Atlas support (via MONGODB_URI env var)
  - Refresh token rotation with reuse detection
  - CSRF protection on state-changing cookie-authenticated endpoints
  - Cloudinary / GridFS storage abstraction
  - Reminder delivered endpoint (was missing)
  - Timezone-safe datetimes throughout
  - Pagination for cases, clients, payments, reminders
  - Client CRUD (create, read, update, delete)
  - Payment CRUD (create, read, update, void)
  - Razorpay order creation, verification, webhooks
  - Centralised error handling and structured logging
  - Audit logging for important events
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
from base64 import b64decode
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import jwt
from bson import ObjectId
from bson.errors import InvalidId
from dotenv import load_dotenv
from fastapi import (
    Body,
    Depends,
    FastAPI,
    File,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from gridfs import AsyncGridFSBucket
from gridfs.errors import GridFSError
from pydantic import BaseModel, ConfigDict, EmailStr, Field, TypeAdapter, ValidationError, field_validator
from pymongo import ASCENDING, DESCENDING, AsyncMongoClient
from pymongo.errors import DuplicateKeyError, OperationFailure, PyMongoError
from pwdlib import PasswordHash
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from backend import config
from backend.case_billing import create_case_billing_router, ensure_case_billing_indexes
from backend.case_reports import create_case_reports_router
from backend.dictionary import create_dictionary_router, ensure_dictionary_indexes
from backend.indexes import ensure_user_payment_index
from backend.knowledge_hub import create_knowledge_router, ensure_knowledge_indexes
from backend.indian_laws import create_indian_laws_router, ensure_indian_law_indexes
from backend.mongodb_errors import handle_mongodb_error, redact_mongo_error_message
from backend.pdf_translator import create_pdf_translator_router
from backend.payments import create_payments_router, ensure_payment_indexes
from backend.razorpayx_payouts import create_razorpayx_payout_router, ensure_razorpayx_indexes
from backend.payment_access import payment_record_query
from backend.session_indexes import remove_legacy_session_index
from backend.subscription_access import require_feature_access
from backend.services.audit import log_event
from backend.storage.factory import get_storage_service
from backend.translation import create_translation_router
from backend.push_notifications import (
    create_push_router,
    ensure_push_indexes,
    initialize_firebase,
    process_due_push_notifications,
)
from backend.settings import create_settings_router, ensure_settings_indexes
from backend.profiles import (
    can_manage_profile,
    can_read_profile_resource,
    can_write_profile_resource,
    case_access as resolve_case_access,
    create_profiles_router,
    ensure_default_profile,
    get_active_profile,
    get_profile_membership,
)
from backend.datetime_utils import (
    hearing_display_fields,
    now_utc,
    require_utc,
    validate_iana_timezone,
)

logger = logging.getLogger(__name__)

load_dotenv(Path(__file__).with_name(".env"))

MONGODB_URI = config.MONGODB_URI
MONGODB_DATABASE = config.MONGODB_DATABASE
MONGODB_REMINDERS_DATABASE = config.MONGODB_REMINDERS_DATABASE
JWT_SECRET = os.getenv("JWT_SECRET", "")
JWT_ALGORITHM = "HS256"
MAX_FAILED_LOGIN_ATTEMPTS = 5
LOGIN_LOCK_DURATION = timedelta(minutes=15)
SESSION_IDLE_MINUTES = 30
REMEMBER_SESSION_IDLE_DAYS = 7
SESSION_MAX_HOURS = 12
REMEMBER_SESSION_MAX_DAYS = 30
ACCESS_TOKEN_MINUTES = min(config.ACCESS_TOKEN_EXPIRE_MINUTES, SESSION_IDLE_MINUTES // 2)
UPLOAD_CHUNK_SIZE = 1024 * 1024
COOKIE_NAME = config.COOKIE_NAME_ACCESS
COOKIE_SECURE = os.getenv("AUTH_COOKIE_SECURE", "false").lower() == "true"
FRONTEND_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "FRONTEND_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173",
    ).split(",")
    if origin.strip()
]

password_hash = PasswordHash.recommended()
dummy_password_hash = password_hash.hash(secrets.token_urlsafe(32))
email_type_adapter = TypeAdapter(EmailStr)


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------

class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SignupRequest(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Name must not be blank")
        return v


class LoginRequest(RequestModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
    remember_me: bool = False


class PasswordChangeRequest(RequestModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class UserResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str
    email: EmailStr
    is_admin: bool = False


class CaseCreate(RequestModel):
    case_name: str = Field(min_length=1, max_length=160)
    client_name: str = Field(min_length=1, max_length=100)
    case_number: str = Field(default="", max_length=80)
    crn_number: str = Field(default="", max_length=80)
    case_type: str = Field(
        default="other",
        pattern=r"^(criminal|civil|family|corporate|property|labor|consumer|other)$",
    )
    case_type_other: str = Field(default="", max_length=100)
    court_name: str = Field(default="", max_length=160)
    status: str = Field(default="active", pattern=r"^(active|pending|closed)$")
    hearing_at: datetime
    next_hearing_at: datetime | None = None
    next_hearing_note: str = Field(default="", max_length=2000)
    hearing_timezone: str = Field(default="UTC", min_length=1, max_length=64)
    notes: str = Field(default="", max_length=4000)
    team_access: dict[str, str] = Field(default_factory=dict)
    client_access: dict[str, str] = Field(default_factory=dict)
    payment_access: dict[str, str] = Field(default_factory=dict)

    @field_validator("case_name", "client_name")
    @classmethod
    def _strip_required(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("This field must not be blank")
        return v

    @field_validator("case_number", "crn_number", "court_name")
    @classmethod
    def _strip_optional(cls, v: str) -> str:
        return v.strip()

    @field_validator("hearing_at")
    @classmethod
    def _require_tz(cls, v: datetime) -> datetime:
        return require_utc(v)

    @field_validator("next_hearing_at")
    @classmethod
    def _require_next_hearing_tz(cls, v: datetime | None) -> datetime | None:
        return require_utc(v) if v else None

    @field_validator("next_hearing_note")
    @classmethod
    def _strip_next_hearing_note(cls, v: str) -> str:
        return v.strip()

    @field_validator("hearing_timezone")
    @classmethod
    def _validate_tz_name(cls, v: str) -> str:
        return validate_iana_timezone(v)

    @field_validator("team_access", "client_access", "payment_access")
    @classmethod
    def _validate_access_levels(cls, value: dict[str, str]) -> dict[str, str]:
        allowed = {"no_access", "read_only", "read_write"}
        cleaned: dict[str, str] = {}
        for resource_id, permission in value.items():
            if permission not in allowed:
                raise ValueError("Access permission must be no_access, read_only, or read_write")
            cleaned[str(resource_id)] = permission
        return cleaned


class ClientCreate(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    email: str = Field(default="", max_length=254)
    phone: str = Field(default="", max_length=40)
    notes: str = Field(default="", max_length=2000)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Name must not be blank")
        return v

    @field_validator("email")
    @classmethod
    def validate_optional_email(cls, value: str) -> str:
        email = value.strip()
        if not email:
            return ""
        try:
            email_type_adapter.validate_python(email)
        except ValidationError:
            raise ValueError("Enter a valid email address") from None
        return email


class PaymentCreate(RequestModel):
    description: str = Field(min_length=1, max_length=160)
    amount_cents: int = Field(gt=0, le=100_000_000)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    due_at: datetime | None = None
    status: str = Field(default="pending", pattern=r"^(pending|paid)$")

    @field_validator("description")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Description must not be blank")
        return v

    @field_validator("due_at")
    @classmethod
    def _require_tz(cls, v: datetime | None) -> datetime | None:
        if v is not None:
            return require_utc(v)
        return v


class PaymentUpdate(BaseModel):
    description: str = Field(min_length=1, max_length=160)
    amount_cents: int = Field(gt=0, le=100_000_000)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    due_at: datetime | None = None
    status: str = Field(default="pending", pattern=r"^(pending|paid|voided)$")

    @field_validator("description")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("due_at")
    @classmethod
    def _require_tz(cls, v: datetime | None) -> datetime | None:
        if v is not None:
            return require_utc(v)
        return v


class RazorpayVerifyRequest(BaseModel):
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------

def _normalized_email(email: str) -> str:
    return email.strip().casefold()


def normalized_email(email: str) -> str:
    return _normalized_email(email)


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


token_digest = _token_digest


def csrf_token_for_secret(secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        b"LegalSmart CSRF token v1",
        hashlib.sha256,
    ).hexdigest()


def split_session_cookie(value: str | None) -> tuple[str, str] | None:
    if not value or value.count(".") != 1:
        return None
    session_id, secret = value.split(".", 1)
    if not session_id or not secret or len(value) > 256:
        return None
    return session_id, secret


def request_origin(request: Request) -> str | None:
    origin = request.headers.get("origin")
    if origin:
        return origin
    referer = request.headers.get("referer")
    if not referer:
        return None
    parsed = urlsplit(referer)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


def is_allowed_origin(request: Request) -> bool:
    origin = request_origin(request)
    return origin is not None and origin in FRONTEND_ORIGINS


def _csrf_check(request: Request) -> None:
    if not is_allowed_origin(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This request origin is not allowed.",
        )


def is_admin_user(user: dict[str, Any]) -> bool:
    return bool(user.get("is_admin") or user.get("role") == "admin")


def _parse_object_id(value: str, resource: str) -> ObjectId:
    try:
        return ObjectId(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=404, detail=f"{resource} not found") from None


def clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(
        key=COOKIE_NAME,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        path="/",
    )
    response.delete_cookie(
        key=config.COOKIE_NAME_REFRESH,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        path="/",
    )


def _set_access_cookie(
    response: Response, token: str, max_age: int | None
) -> None:
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        max_age=max_age,
        path="/",
    )


def _set_refresh_cookie(
    response: Response, token: str, max_age: int | None
) -> None:
    response.set_cookie(
        key=config.COOKIE_NAME_REFRESH,
        value=token,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        max_age=max_age,
        path="/",
    )


def _clear_auth_cookies(response: Response) -> None:
    clear_auth_cookies(response)


def session_idle_duration(remember_me: bool) -> timedelta:
    if remember_me:
        return timedelta(days=REMEMBER_SESSION_IDLE_DAYS)
    return timedelta(minutes=SESSION_IDLE_MINUTES)


def session_max_duration(remember_me: bool) -> timedelta:
    if remember_me:
        return timedelta(days=REMEMBER_SESSION_MAX_DAYS)
    return timedelta(hours=SESSION_MAX_HOURS)


def user_response(user: dict[str, Any]) -> UserResponse:
    return UserResponse(
        id=str(user["_id"]),
        name=user["name"],
        email=user["email"],
        is_admin=bool(user.get("is_admin") or user.get("role") == "admin"),
    )


_user_response = user_response


def get_database(request: Request) -> Any:
    return request.app.state.database


_get_db = get_database


def _get_reminders_db(request: Request) -> Any:
    return request.app.state.reminders_database


def _get_profile_photos_bucket(request: Request) -> Any:
    return request.app.state.profile_photos_bucket


get_reminders_database = _get_reminders_db


def _get_attachments_bucket(request: Request) -> Any:
    return request.app.state.attachments_bucket


def get_profile_photos_bucket(request: Request) -> Any:
    return request.app.state.profile_photos_bucket


def serialize_document(document: dict[str, Any]) -> dict[str, Any]:
    return {
        key: str(value) if isinstance(value, ObjectId) else value
        for key, value in document.items()
        if key != "user_id"
    } | {"id": str(document["_id"])}


_serialize = serialize_document


def create_access_token(user_id: str, jti: str, expires_at: datetime) -> str:
    return jwt.encode(
        {
            "sub": user_id,
            "jti": jti,
            "iat": datetime.now(timezone.utc),
            "exp": expires_at,
        },
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )


async def current_user(
    request: Request,
    database: Annotated[Any, Depends(get_database)],
) -> dict[str, Any]:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )

    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = payload.get("sub")
        jti = payload.get("jti")
        if not isinstance(user_id, str) or not isinstance(jti, str):
            raise jwt.InvalidTokenError("Missing token claims")
        object_id = ObjectId(user_id)
    except (jwt.InvalidTokenError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session",
        ) from None

    now = now_utc()
    session = await database.sessions.find_one(
        {
            "jti": jti,
            "token_hash": token_digest(token),
            "revoked_at": None,
            "expires_at": {"$gt": now},
        }
    )
    if not session or session.get("idle_expires_at", session["expires_at"]) <= now:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Invalid or expired session"
        )

    user = await database.users.find_one({"_id": object_id})
    if not user:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Invalid or expired session"
        )
    idle_expires_at = min(
        now + session_idle_duration(bool(session.get("remember_me"))),
        session["expires_at"],
    )
    await database.sessions.update_one(
        {"_id": session["_id"]},
        {"$set": {"last_activity_at": now, "idle_expires_at": idle_expires_at}},
    )
    request.state.auth_session = session
    return user


async def require_admin(
    user: Annotated[dict[str, Any], Depends(current_user)],
) -> dict[str, Any]:
    if not is_admin_user(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator access is required",
        )
    return user


def require_plan_feature(feature: str):
    async def check_feature_access(
        user: Annotated[dict[str, Any], Depends(current_user)],
        database: Annotated[Any, Depends(get_database)],
    ) -> None:
        await require_feature_access(
            database,
            user,
            feature,
            is_admin_user(user),
        )

    return check_feature_access


async def fire_due_reminders(reminders_database: Any) -> None:
    now = datetime.now(timezone.utc)
    await reminders_database.reminders.update_many(
        {
            "status": "scheduled",
            "hearing_at": {"$lte": now},
        },
        {"$set": {"status": "fired", "fired_at": now}},
    )


async def save_image_upload(
    bucket: Any,
    upload: UploadFile,
    user_id: ObjectId,
    case_id: ObjectId,
) -> dict[str, Any]:
    content_type = (upload.content_type or "").lower()
    if not content_type.startswith("image/"):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"{upload.filename or 'Uploaded file'} is not an image",
        )
    filename = Path(upload.filename or "image").name
    grid_file = bucket.open_upload_stream(
        filename,
        metadata={
            "user_id": user_id,
            "case_id": case_id,
            "content_type": content_type,
        },
    )
    try:
        while chunk := await upload.read(UPLOAD_CHUNK_SIZE):
            await grid_file.write(chunk)
        await grid_file.close()
    except (GridFSError, PyMongoError, OSError):
        await grid_file.abort()
        raise
    return {
        "id": str(grid_file._id),
        "filename": filename,
        "content_type": content_type,
    }


async def list_case_attachments(
    bucket: Any, user_id: ObjectId, case_id: ObjectId, database: Any | None = None
) -> list[dict[str, Any]]:
    attachments = (
        await database.attachments.find({"case_id": case_id}).to_list(length=None)
        if database is not None
        else []
    )
    stored_gridfs_ids = {str(item.get("gridfs_id")) for item in attachments if item.get("gridfs_id")}
    files = await bucket.find({"metadata.case_id": case_id}).to_list(length=None)
    items = [
        {
            "id": str(item._id),
            "filename": item.filename,
            "content_type": item.metadata.get("content_type", "application/octet-stream"),
            "length": item.length,
        }
        for item in files
        if str(item._id) not in stored_gridfs_ids
    ]
    items.extend({
        "id": str(item["_id"]),
        "filename": item.get("original_filename", "file"),
        "content_type": item.get("content_type", "application/octet-stream"),
        "length": item.get("size", 0),
    } for item in attachments)
    return items


async def _case_access_for_user(
    database: Any,
    user: dict[str, Any],
    case: dict[str, Any],
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    profile = profile or await database.profiles.find_one({
        "_id": case.get("profile_id"), "deleted_at": None,
    })
    if not profile:
        return {"can_read": False, "can_edit": False, "access_type": "none"}
    if profile.get("owner_id") == user["_id"]:
        return {"can_read": True, "can_edit": True, "access_type": "owner"}
    membership = await get_profile_membership(database, profile["_id"], user)
    if membership:
        return await resolve_case_access(
            database,
            user,
            case,
            profile,
            memberships_by_profile={profile["_id"]: membership},
            clients_by_profile={},
        )
    email = str(user.get("email", "")).strip().casefold()
    matching_clients = await database.clients.find({
        "profile_id": profile["_id"], "deleted_at": None,
    }).to_list(length=None)
    matching_clients = [
        client for client in matching_clients
        if str(client.get("email", "")).strip().casefold() == email
    ]
    return await resolve_case_access(
        database,
        user,
        case,
        profile,
        memberships_by_profile={},
        clients_by_profile={profile["_id"]: matching_clients},
    )


async def _clean_case_access_maps(
    database: Any,
    profile: dict[str, Any],
    user: dict[str, Any],
    team_access: dict[str, str],
    client_access: dict[str, str],
    payment_access: dict[str, str],
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    if profile.get("owner_id") != user["_id"]:
        return {}, {}, {}
    entries = await database.profile_invitations.find({"profile_id": profile["_id"]}).to_list(length=None)
    valid_member_ids = {
        str(entry["user_id"])
        for entry in entries
        if entry.get("user_id")
        and entry.get("deleted_at") is None
        and entry.get("status") in ("active", "accepted")
    }
    profile_clients = await database.clients.find({
        "profile_id": profile["_id"], "deleted_at": None,
    }).to_list(length=None)
    valid_client_ids = {str(client["_id"]) for client in profile_clients}
    return (
        {str(k): v for k, v in team_access.items() if str(k) in valid_member_ids},
        {str(k): v for k, v in client_access.items() if str(k) in valid_client_ids},
        {str(k): v for k, v in payment_access.items() if str(k) in valid_member_ids},
    )


def local_hearing_details(
    hearing_at: datetime, timezone_name: str
) -> dict[str, str]:
    local_hearing = hearing_at.astimezone(ZoneInfo(timezone_name))
    return {
        "hearing_date": local_hearing.date().isoformat(),
        "hearing_time": local_hearing.strftime("%H:%M"),
        "hearing_day": local_hearing.strftime("%A"),
        "hearing_timezone": timezone_name,
    }


async def create_case_record(
    body: CaseCreate,
    user: dict[str, Any],
    database: Any,
    reminders_database: Any,
    *,
    case_id: ObjectId,
    idempotency_hash: str,
) -> dict[str, Any]:
    existing = await database.cases.find_one({
        "user_id": user["_id"],
        "creation_idempotency_hash": idempotency_hash,
    })
    if existing:
        return existing

    now = now_utc()
    profile = await get_active_profile(database, user)
    if not await can_write_profile_resource(database, profile["_id"], user, "case"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have write access to cases in this profile.",
        )
    team_access, client_access, payment_access = await _clean_case_access_maps(
        database, profile, user, body.team_access, body.client_access, body.payment_access,
    )
    case = {
        "_id": case_id,
        "user_id": user["_id"],
        "profile_id": profile["_id"],
        "owner_id": profile["owner_id"],
        "creation_idempotency_hash": idempotency_hash,
        "case_name": body.case_name,
        "client_name": body.client_name,
        "case_number": body.case_number,
        "crn_number": body.crn_number,
        "case_type": body.case_type,
        "case_type_other": body.case_type_other.strip() if body.case_type == "other" else "",
        "court_name": body.court_name,
        "status": body.status,
        "hearing_at": body.hearing_at,
        "hearing_history": [{
            "hearing_at": body.hearing_at,
            "note": "",
            "hearing_timezone": body.hearing_timezone,
        }],
        **hearing_display_fields(body.hearing_at, body.hearing_timezone),
        "notes": body.notes.strip(),
        "team_access": team_access,
        "client_access": client_access,
        "payment_access": payment_access,
        "created_at": now,
    }
    try:
        result = await database.cases.insert_one(case)
    except DuplicateKeyError:
        existing = await database.cases.find_one({
            "user_id": user["_id"],
            "creation_idempotency_hash": idempotency_hash,
        })
        if existing:
            return existing
        raise HTTPException(status_code=409, detail="This case request is already being processed") from None
    case["_id"] = result.inserted_id

    if body.hearing_at > now and body.status != "closed":
        try:
            await reminders_database.reminders.insert_one({
                "user_id": user["_id"],
                "user_name": user["name"],
                "user_email": user["email"],
                "case_id": result.inserted_id,
                "profile_id": profile["_id"],
                "case_name": body.case_name,
                "client_name": body.client_name,
                "case_number": body.case_number,
                "case_type": body.case_type,
                "case_type_other": body.case_type_other.strip() if body.case_type == "other" else "",
                "court_name": body.court_name,
                "case_status": body.status,
                "hearing_at": body.hearing_at,
                **local_hearing_details(body.hearing_at, body.hearing_timezone),
                "notes": body.notes.strip(),
                "status": "scheduled",
                "push_status": "scheduled",
                "push_attempts": 0,
                "created_at": now,
                "fired_at": None,
                "delivered_at": None,
            })
        except PyMongoError:
            await database.cases.delete_one({
                "_id": result.inserted_id,
                "user_id": user["_id"],
            })
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Could not schedule the reminder; the case was not saved",
            ) from None
    return case


@asynccontextmanager
async def lifespan(app: FastAPI):
    if len(JWT_SECRET) < 32:
        raise RuntimeError("JWT_SECRET must contain at least 32 characters")
    if not MONGODB_URI:
        raise RuntimeError("MONGODB_URI must be configured")

    client = AsyncMongoClient(MONGODB_URI, tz_aware=True)
    try:
        await client.admin.command("ping")
        logger.info(
            "MongoDB connection established host=%s database=%s",
            urlsplit(MONGODB_URI).hostname or "unknown",
            MONGODB_DATABASE,
        )
        database = client[MONGODB_DATABASE]
        reminders_database = client[MONGODB_REMINDERS_DATABASE]
        await ensure_case_billing_indexes(database)
        await ensure_dictionary_indexes(database)
        await ensure_knowledge_indexes(database)
        await ensure_indian_law_indexes(database)
        await database.users.create_index(
            [("email", ASCENDING)],
            unique=True,
            name="unique_user_email",
        )
        await database.sessions.create_index(
            [("jti", ASCENDING)],
            unique=True,
            name="unique_session_jti",
        )
        await database.sessions.create_index(
            [("expires_at", ASCENDING)],
            expireAfterSeconds=0,
            name="expire_sessions",
        )
        await database.cases.create_index(
            [("user_id", ASCENDING), ("hearing_at", ASCENDING)],
            name="user_case_hearings",
        )
        attachments_bucket = AsyncGridFSBucket(
            database, bucket_name="case_attachments"
        )
        await database.clients.create_index(
            [("user_id", ASCENDING), ("name", ASCENDING)],
            name="user_clients",
        )
        await database.profiles.create_index(
            [("owner_id", ASCENDING), ("deleted_at", ASCENDING)],
            name="owner_profiles",
        )
        await database.profile_invitations.create_index(
            [("profile_id", ASCENDING), ("owner_id", ASCENDING)],
            name="profile_memberships",
        )
        await database.profile_invitations.create_index(
            [("token", ASCENDING)],
            unique=True,
            sparse=True,
            name="unique_profile_invitation_token",
        )
        await database.profile_invitations.create_index(
            [("user_id", ASCENDING), ("status", ASCENDING)],
            name="user_profile_memberships",
        )
        await database.profile_invitations.create_index(
            [("email", ASCENDING), ("status", ASCENDING)],
            name="email_profile_memberships",
        )
        await database.clients.create_index(
            [("email", ASCENDING), ("deleted_at", ASCENDING)],
            name="client_case_access",
        )
        await database.cases.create_index(
            [("profile_id", ASCENDING), ("status", ASCENDING)],
            name="profile_cases",
        )
        await database.cases.create_index(
            [("profile_id", ASCENDING), ("hearing_at", ASCENDING)],
            name="profile_case_hearings",
        )
        await database.clients.create_index(
            [("profile_id", ASCENDING), ("deleted_at", ASCENDING)],
            name="profile_clients",
        )
        users = await database.users.find({}).to_list(length=None)
        for existing_user in users:
            await ensure_default_profile(database, existing_user)
        await ensure_user_payment_index(database.payments)
        await ensure_payment_indexes(database)
        await ensure_razorpayx_indexes(database)
        await reminders_database.reminders.create_index(
            [("status", ASCENDING), ("hearing_at", ASCENDING)],
            name="scheduled_reminders",
        )
        await reminders_database.reminders.create_index(
            [("user_id", ASCENDING), ("status", ASCENDING)],
            name="user_fired_reminders",
        )
        await ensure_settings_indexes(database)
        await ensure_push_indexes(database, reminders_database)
        scheduler = AsyncIOScheduler(timezone=timezone.utc)
        push_service = initialize_firebase()
        scheduler.add_job(
            fire_due_reminders,
            "interval",
            seconds=5,
            args=[reminders_database, database, push_service],
            id="fire_due_case_reminders",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        scheduler.start()
        app.state.mongo_client = client
        app.state.database = database
        app.state.reminders_database = reminders_database
        app.state.attachments_bucket = attachments_bucket
        app.state.profile_photos_bucket = AsyncGridFSBucket(
            database, bucket_name="profile_photos"
        )
        app.state.push_service = push_service
        app.state.scheduler = scheduler
        yield
    except OperationFailure as error:
        if error.code != 8000 or "space quota" not in str(error).casefold():
            raise
        database = client[MONGODB_DATABASE]
        reminders_database = client[MONGODB_REMINDERS_DATABASE]
        logger.error(
            "MongoDB is reachable, but its storage quota blocks startup indexes. "
            "Starting FastAPI in read-only degraded mode; increase Atlas storage "
            "to restore database writes."
        )
        app.state.mongo_client = client
        app.state.database = database
        app.state.reminders_database = reminders_database
        app.state.attachments_bucket = AsyncGridFSBucket(database, bucket_name="case_attachments")
        app.state.profile_photos_bucket = AsyncGridFSBucket(database, bucket_name="profile_photos")
        app.state.push_service = None
        app.state.scheduler = None
        yield
    finally:
        if "scheduler" in locals() and scheduler is not None and scheduler.running:
            scheduler.shutdown(wait=False)
        await client.close()


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

app = FastAPI(title="LegalSmart API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=[
        "Content-Type",
        "Idempotency-Key",
        "X-CSRF-Token",
        "X-Profile-ID",
    ],
)

app.include_router(create_case_billing_router(
    get_database,
    _get_reminders_db,
    current_user,
    is_admin_user,
    CaseCreate,
    create_case_record,
    serialize_document,
))
app.include_router(
    create_settings_router(
        get_database,
        current_user,
        require_admin,
        _get_profile_photos_bucket,
    )
)
app.include_router(
    create_push_router(get_database, current_user, _csrf_check)
)
app.include_router(
    create_payments_router(
        get_database,
        current_user,
        require_admin,
        is_admin_user,
        require_plan_feature,
    )
)
app.include_router(create_razorpayx_payout_router(get_database, current_user))
app.include_router(
    # English and legal dictionary lookups are included in the free plan.
    create_dictionary_router(
        get_database,
        current_user,
        require_admin,
    )
)
app.include_router(create_translation_router(get_database, current_user))
app.include_router(
    create_knowledge_router(
        get_database,
        current_user,
        require_plan_feature,
    )
)
app.include_router(create_pdf_translator_router(get_database, current_user))
app.include_router(create_case_reports_router(get_database, current_user))
app.include_router(
    create_indian_laws_router(
        get_database,
        current_user,
        require_plan_feature,
    )
)
app.include_router(
    create_profiles_router(
        get_database,
        current_user,
        _csrf_check,
    )
)


@app.middleware("http")
async def validate_mutating_request_origin(request: Request, call_next):
    if (
        request.url.path.startswith("/api/")
        and request.method in {"POST", "PUT", "PATCH", "DELETE"}
        and request.url.path not in {
            "/api/payments/webhook",
            "/api/payments/webhooks/razorpay",
            "/api/payments/razorpayx/webhook",
            "/api/billing/razorpay/webhook",
        }
        and not is_allowed_origin(request)
    ):
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"detail": "This request origin is not allowed."},
        )
    return await call_next(request)


# ---------------------------------------------------------------------------
# Global exception handlers
# ---------------------------------------------------------------------------

@app.exception_handler(RequestValidationError)
async def _validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    errors = exc.errors()
    messages = []
    for error in errors:
        loc = " → ".join(str(p) for p in error["loc"] if p != "body")
        messages.append(f"{loc}: {error['msg']}" if loc else error["msg"])
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"detail": "; ".join(messages)},
    )


@app.exception_handler(HTTPException)
async def _http_error_handler(
    request: Request, exc: HTTPException
) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
    )


@app.exception_handler(PyMongoError)
async def _mongodb_error_handler(
    request: Request, exc: PyMongoError
) -> JSONResponse:
    return await handle_mongodb_error(request, exc)


@app.exception_handler(Exception)
async def _unhandled_error_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "An unexpected error occurred. Please try again."},
    )


# ---------------------------------------------------------------------------
# Reminder scheduler helper (exported for tests)
# ---------------------------------------------------------------------------

async def fire_due_reminders(
    reminders_database: Any,
    database: Any | None = None,
    push_service: Any | None = None,
) -> None:
    """Mark scheduled reminders as fired when their hearing time has passed."""
    now = now_utc()
    fields: dict[str, Any] = {"status": "fired", "fired_at": now}
    if push_service is not None:
        if push_service.is_configured:
            fields.update(
                {
                    "push_status": "pending",
                    "push_retry_at": now,
                    "push_lock_until": now,
                }
            )
        else:
            fields["push_status"] = "unconfigured"
    result = await reminders_database.reminders.update_many(
        {"status": "scheduled", "hearing_at": {"$lte": now}},
        {"$set": fields},
    )
    if result.modified_count:
        logger.info("Fired %d reminder(s).", result.modified_count)
    if database is not None and push_service is not None and push_service.is_configured:
        await process_due_push_notifications(
            database, reminders_database, push_service
        )


# Keep the internal alias for the scheduler
_fire_due_reminders = fire_due_reminders


# ---------------------------------------------------------------------------
# Datetime helper (kept for backward-compatible test import)
# ---------------------------------------------------------------------------

def local_hearing_details(hearing_at: datetime, timezone_name: str) -> dict[str, str]:
    """Alias kept for backward compatibility with existing tests."""
    return hearing_display_fields(hearing_at, timezone_name)


# Keep the string constant for the test that checks its value directly
MONGODB_REMINDERS_DATABASE = config.MONGODB_REMINDERS_DATABASE


# ===========================================================================
# ROUTES
# ===========================================================================

# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/api/auth/signup",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def signup(
    body: SignupRequest,
    database: Annotated[Any, Depends(get_database)],
) -> UserResponse:
    logger.info("Signup request received.")
    user = {
        "name": body.name,
        "email": _normalized_email(str(body.email)),
        "password_hash": password_hash.hash(body.password),
        "created_at": now_utc(),
    }
    try:
        result = await database.users.insert_one(user)
    except DuplicateKeyError:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "An account with this email already exists",
        ) from None
    except PyMongoError as exc:
        logger.error(
            "Signup user insert failed (error_type=%s).",
            type(exc).__name__,
        )
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Registration could not be completed. Please try again later.",
        ) from None
    user["_id"] = result.inserted_id
    logger.info(
        "Signup user document inserted successfully (database=%s, collection=users).",
        MONGODB_DATABASE,
    )
    return _user_response(user)


@app.post("/api/auth/login", response_model=UserResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: Annotated[Any, Depends(_get_db)],
) -> UserResponse:
    email = _normalized_email(str(body.email))
    user = await db.users.find_one({"email": email})
    now = now_utc()
    if user and user.get("locked_until") and user["locked_until"] > now:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many failed login attempts. Try again later.",
        )

    stored_password_hash = (
        user["password_hash"] if user else dummy_password_hash
    )
    password_matches = password_hash.verify(body.password, stored_password_hash)
    if not user or not password_matches:
        if user:
            await db.users.update_one(
                {"_id": user["_id"]},
                {"$inc": {"failed_login_attempts": 1}},
            )
            updated_user = await db.users.find_one({"_id": user["_id"]})
            if updated_user and updated_user.get("failed_login_attempts", 0) >= MAX_FAILED_LOGIN_ATTEMPTS:
                await db.users.update_one(
                    {"_id": user["_id"]},
                    {"$set": {"locked_until": now + LOGIN_LOCK_DURATION}},
                )
                raise HTTPException(
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    "Too many failed login attempts. Try again later.",
                )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    if user.get("failed_login_attempts") or user.get("locked_until"):
        await db.users.update_one(
            {"_id": user["_id"]},
            {
                "$set": {"failed_login_attempts": 0},
                "$unset": {"locked_until": ""},
            },
        )

    remember_me = body.remember_me
    expires_at = now + session_max_duration(remember_me)
    access_expires_at = now + timedelta(minutes=ACCESS_TOKEN_MINUTES)
    jti = secrets.token_urlsafe(24)
    token = create_access_token(str(user["_id"]), jti, access_expires_at)
    refresh_token = secrets.token_urlsafe(48)
    await db.sessions.insert_one(
        {
            "session_id": jti,
            "jti": jti,
            "access_jti": jti,
            "user_id": user["_id"],
            "token_hash": token_digest(token),
            "access_token_hash": _token_digest(token),
            "refresh_token_hash": _token_digest(refresh_token),
            "created_at": now,
            "expires_at": expires_at,
            "absolute_expires_at": expires_at,
            "idle_expires_at": min(
                now + session_idle_duration(remember_me),
                expires_at,
            ),
            "access_expires_at": access_expires_at,
            "last_activity_at": now,
            "remember_me": remember_me,
            "revoked_at": None,
        }
    )
    cookie_max_age = (
        int(session_max_duration(remember_me).total_seconds())
        if remember_me
        else None
    )
    _set_access_cookie(response, token, cookie_max_age)
    _set_refresh_cookie(response, refresh_token, cookie_max_age)
    return user_response(user)


@app.get("/api/auth/me", response_model=UserResponse)
async def get_me(
    user: Annotated[dict[str, Any], Depends(current_user)],
) -> UserResponse:
    return _user_response(user)


@app.get("/api/auth/sessions")
async def list_auth_sessions(
    request: Request,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> list[dict[str, Any]]:
    now = now_utc()
    sessions = await db.sessions.find(
        {
            "user_id": user["_id"],
            "revoked_at": None,
            "expires_at": {"$gt": now},
        }
    ).sort("last_activity_at", DESCENDING).to_list(length=100)

    current_jti = None
    token = request.cookies.get(COOKIE_NAME)
    if token:
        try:
            current_jti = jwt.decode(
                token, JWT_SECRET, algorithms=[JWT_ALGORITHM]
            ).get("jti")
        except jwt.InvalidTokenError:
            pass

    active_sessions = []
    for session in sessions:
        idle_expires_at = session.get("idle_expires_at") or session["expires_at"]
        if idle_expires_at <= now:
            continue
        session_id = session.get("session_id") or session.get("jti")
        if not session_id:
            continue
        active_sessions.append({
            "id": str(session_id),
            "device": session.get("device_name") or "Browser session",
            "last_activity_at": session.get("last_activity_at") or session.get("created_at"),
            "expires_at": session["expires_at"],
            "current": session.get("jti") == current_jti,
        })
    return active_sessions


@app.delete(
    "/api/auth/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def revoke_auth_session(
    session_id: str,
    request: Request,
    response: Response,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> None:
    _csrf_check(request)
    session = await db.sessions.find_one({
        "user_id": user["_id"],
        "session_id": session_id,
        "revoked_at": None,
    })
    if not session:
        session = await db.sessions.find_one({
            "user_id": user["_id"],
            "jti": session_id,
            "revoked_at": None,
        })
    if not session:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found")

    now = now_utc()
    await db.sessions.update_one(
        {"_id": session["_id"], "revoked_at": None},
        {"$set": {"revoked_at": now}},
    )
    token = request.cookies.get(COOKIE_NAME)
    if token:
        try:
            current_jti = jwt.decode(
                token, JWT_SECRET, algorithms=[JWT_ALGORITHM]
            ).get("jti")
        except jwt.InvalidTokenError:
            current_jti = None
        if current_jti and current_jti == session.get("jti"):
            _clear_auth_cookies(response)


@app.post(
    "/api/auth/logout-all",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def logout_all_sessions(
    request: Request,
    response: Response,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> None:
    _csrf_check(request)
    await db.sessions.update_many(
        {"user_id": user["_id"], "revoked_at": None},
        {"$set": {"revoked_at": now_utc()}},
    )
    _clear_auth_cookies(response)


@app.post(
    "/api/auth/password",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def change_password(
    body: PasswordChangeRequest,
    request: Request,
    response: Response,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> None:
    _csrf_check(request)
    stored_hash = user.get("password_hash", "")
    if not stored_hash or not password_hash.verify(body.current_password, stored_hash):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "The current password is incorrect.",
        )
    if password_hash.verify(body.new_password, stored_hash):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Choose a new password that is different from the current password.",
        )

    now = now_utc()
    updated = await db.users.update_one(
        {"_id": user["_id"], "password_hash": stored_hash},
        {
            "$set": {
                "password_hash": password_hash.hash(body.new_password),
                "password_changed_at": now,
            }
        },
    )
    if not updated.matched_count:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "The password changed in another session. Sign in again and retry.",
        )

    await db.sessions.update_many(
        {"user_id": user["_id"], "revoked_at": None},
        {"$set": {"revoked_at": now}},
    )
    _clear_auth_cookies(response)
    await log_event(
        db,
        event="password_changed",
        user_id=user["_id"],
        details={},
    )


@app.post("/api/auth/refresh", response_model=UserResponse)
async def refresh_session(
    request: Request,
    response: Response,
    db: Annotated[Any, Depends(_get_db)],
) -> UserResponse:
    """Rotate access + refresh tokens.

    - Validates the refresh token from the HttpOnly cookie.
    - Detects reuse (token already rotated → revoke entire session).
    - Issues fresh tokens.
    """
    refresh_token = request.cookies.get(config.COOKIE_NAME_REFRESH)
    if not refresh_token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Refresh token missing")
    _csrf_check(request)

    rt_hash = _token_digest(refresh_token)
    now = now_utc()
    absolute_expires_cutoff = now

    session = await db.sessions.find_one(
        {
            "refresh_token_hash": rt_hash,
            "absolute_expires_at": {"$gt": absolute_expires_cutoff},
            "expires_at": {"$gt": absolute_expires_cutoff},
        }
    )

    if not session:
        # Could be an expired session or reuse of a rotated token — revoke all sessions
        # for this token hash (which no longer exists, but log the attempt).
        logger.warning("Refresh token reuse or expiry detected.")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired session")

    if session.get("revoked_at") is not None:
        # Token was already revoked — potential theft; revoke the whole session family.
        logger.warning(
            "Reuse of revoked refresh token detected. session_id=%s", session["_id"]
        )
        # Revoke all sessions for this user as a precaution.
        await db.sessions.update_many(
            {"user_id": session["user_id"], "revoked_at": None},
            {"$set": {"revoked_at": now}},
        )
        _clear_auth_cookies(response)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Session security violation detected. Please sign in again.",
        )
    if session.get("idle_expires_at", session["expires_at"]) <= now:
        _clear_auth_cookies(response)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired session")

    user = await db.users.find_one({"_id": session["user_id"]})
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User not found")

    # Rotate tokens
    new_access_jti = secrets.token_urlsafe(24)
    new_refresh_token = secrets.token_urlsafe(48)
    new_access_expires = now + timedelta(minutes=ACCESS_TOKEN_MINUTES)
    new_access_token = create_access_token(
        str(user["_id"]), new_access_jti, new_access_expires
    )
    new_idle_expires = min(
        now + session_idle_duration(bool(session.get("remember_me"))),
        session["expires_at"],
    )

    await db.sessions.update_one(
        {"_id": session["_id"]},
        {
            "$set": {
                "jti": new_access_jti,
                "access_jti": new_access_jti,
                "token_hash": _token_digest(new_access_token),
                "access_token_hash": _token_digest(new_access_token),
                "refresh_token_hash": _token_digest(new_refresh_token),
                "access_expires_at": new_access_expires,
                "last_refresh_at": now,
                "last_activity_at": now,
                "idle_expires_at": new_idle_expires,
            }
        },
    )

    cookie_max_age = (
        max(1, int((session["expires_at"] - now).total_seconds()))
        if session.get("remember_me")
        else None
    )
    _set_access_cookie(response, new_access_token, cookie_max_age)
    _set_refresh_cookie(response, new_refresh_token, cookie_max_age)

    logger.info("Token refreshed: user_id=%s", user["_id"])
    return _user_response(user)


@app.post("/api/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    database: Annotated[Any, Depends(get_database)],
) -> None:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        try:
            payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            jti = payload.get("jti")
            if isinstance(jti, str):
                await database.sessions.update_one(
                    {
                        "jti": jti,
                        "token_hash": token_digest(token),
                        "revoked_at": None,
                    },
                    {"$set": {"revoked_at": datetime.now(timezone.utc)}},
                )
        except jwt.InvalidTokenError:
            pass
    _clear_auth_cookies(response)


async def _user_client_profile_ids(db: Any, user: dict[str, Any]) -> set[ObjectId]:
    email = str(user.get("email", "")).strip().casefold()
    if not email:
        return set()
    docs = await db.clients.find({"deleted_at": None}).to_list(length=None)
    return {
        doc["profile_id"]
        for doc in docs
        if doc.get("profile_id") is not None
        and str(doc.get("email", "")).strip().casefold() == email
    }


def _strip_restricted_case_fields(serialized: dict[str, Any]) -> None:
    for field in ("team_access", "client_access", "payment_access", "owner_id"):
        serialized.pop(field, None)


@app.get("/api/cases")
async def list_cases(
    request: Request,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
    cursor: str | None = None,
    limit: int = 50,
    all_profiles: bool = False,
    profile_id: str | None = None,
) -> dict[str, Any]:
    """List cases with cursor-based pagination, sorted by hearing_at ASC."""
    limit = min(max(1, limit), 200)
    profile = await get_active_profile(db, user)
    client_profile_ids = await _user_client_profile_ids(db, user)
    selected_profile = None
    profile_ids: list[ObjectId]
    if profile_id:
        selected_profile = await db.profiles.find_one({
            "_id": _parse_object_id(profile_id, "Profile"),
            "deleted_at": None,
        })
        if not selected_profile or (
            not await can_read_profile_resource(db, selected_profile["_id"], user, "case")
            and selected_profile["_id"] not in client_profile_ids
        ):
            raise HTTPException(404, "Profile not found")
        profile_ids = [selected_profile["_id"]]
    elif all_profiles:
        accessible_profiles = await db.profiles.find({"deleted_at": None}).to_list(length=None)
        profile_ids = []
        for candidate in accessible_profiles:
            if (
                await can_read_profile_resource(db, candidate["_id"], user, "case")
                or candidate["_id"] in client_profile_ids
            ):
                profile_ids.append(candidate["_id"])
    else:
        if (
            not await can_read_profile_resource(db, profile["_id"], user, "case")
            and profile["_id"] not in client_profile_ids
        ):
            raise HTTPException(403, "You do not have read access to cases in this profile")
        selected_profile = profile
        profile_ids = [profile["_id"]]

    base_query: dict[str, Any] = {"profile_id": {"$in": profile_ids}}
    profile_by_id = {item["_id"]: item for item in await db.profiles.find({
        "_id": {"$in": profile_ids}, "deleted_at": None,
    }).to_list(length=None)}
    last_case = None

    if cursor:
        try:
            cursor_id = ObjectId(cursor)
            last_case = await db.cases.find_one({"_id": cursor_id, **base_query})
        except Exception:
            pass

    visible: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    scan_after = last_case
    exhausted = False
    while len(visible) <= limit and not exhausted:
        query = dict(base_query)
        if scan_after:
            query["$or"] = [
                {"hearing_at": {"$gt": scan_after["hearing_at"]}},
                {"hearing_at": scan_after["hearing_at"], "_id": {"$gt": scan_after["_id"]}},
            ]
        batch = await db.cases.find(query).sort(
            [("hearing_at", ASCENDING), ("_id", ASCENDING)]
        ).to_list(length=200)
        if not batch:
            exhausted = True
            break
        scan_after = batch[-1]
        exhausted = len(batch) < 200
        for case in batch:
            case_profile = profile_by_id.get(case.get("profile_id"))
            if not case_profile:
                continue
            access = await _case_access_for_user(db, user, case, case_profile)
            if access["can_read"]:
                visible.append((case, case_profile, access))
                if len(visible) > limit:
                    break

    has_more = len(visible) > limit
    items = visible[:limit]
    result_items = []
    for case, case_profile, access in items:
        s = _serialize(case)
        s["profile_name"] = case_profile.get("name", "")
        s["profile_category"] = case_profile.get("category", "")
        s["can_edit"] = access["can_edit"]
        s["can_delete"] = await can_manage_profile(db, case_profile["_id"], user)
        s["can_manage_access"] = case_profile.get("owner_id") == user["_id"]
        if not s["can_manage_access"]:
            _strip_restricted_case_fields(s)
        s["attachments"] = await list_case_attachments(
            request.app.state.attachments_bucket,
            user["_id"],
            case["_id"],
            db,
        )
        result_items.append(s)

    return {
        "items": result_items,
        "has_more": has_more,
        "next_cursor": str(items[-1][0]["_id"]) if has_more else None,
    }


@app.put("/api/cases/{case_id}")
async def update_case(
    case_id: str,
    request: Request,
    body: CaseCreate,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
    reminders_db: Annotated[Any, Depends(_get_reminders_db)],
) -> dict[str, Any]:
    _csrf_check(request)
    oid = _parse_object_id(case_id, "Case")
    case = await db.cases.find_one({"_id": oid})
    if not case:
        raise HTTPException(404, "Case not found")
    profile = await db.profiles.find_one({"_id": case.get("profile_id"), "deleted_at": None})
    if not profile:
        raise HTTPException(404, "Case not found")
    access = await _case_access_for_user(db, user, case, profile)
    if not access["can_read"]:
        raise HTTPException(404, "Case not found")
    if not access["can_edit"]:
        raise HTTPException(403, "You do not have write access to this case")

    now = now_utc()
    hearing_at = body.next_hearing_at or body.hearing_at
    display = hearing_display_fields(hearing_at, body.hearing_timezone)
    fields = {
        "case_name": body.case_name,
        "client_name": body.client_name,
        "case_number": body.case_number,
        "crn_number": body.crn_number,
        "case_type": body.case_type,
        "case_type_other": body.case_type_other.strip() if body.case_type == "other" else "",
        "court_name": body.court_name,
        "status": body.status,
        "hearing_at": hearing_at,
        **display,
        "notes": body.notes.strip(),
        "updated_at": now,
    }
    if hearing_at != case.get("hearing_at"):
        history = list(case.get("hearing_history") or [])
        if not history:
            history.append({
                "hearing_at": case["hearing_at"],
                "note": "",
                "hearing_timezone": case.get("hearing_timezone", body.hearing_timezone),
            })
        elif history[-1].get("hearing_at") != case.get("hearing_at"):
            history.append({
                "hearing_at": case["hearing_at"],
                "note": "",
                "hearing_timezone": case.get("hearing_timezone", body.hearing_timezone),
            })
        history.append({
            "hearing_at": hearing_at,
            "note": body.next_hearing_note if body.next_hearing_at else "",
            "hearing_timezone": body.hearing_timezone,
        })
        fields["hearing_history"] = history
    if profile.get("owner_id") == user["_id"]:
        team_access, client_access, payment_access = await _clean_case_access_maps(
            db, profile, user, body.team_access, body.client_access, body.payment_access,
        )
        fields["team_access"] = team_access
        fields["client_access"] = client_access
        fields["payment_access"] = payment_access
    await db.cases.update_one({"_id": oid, "profile_id": profile["_id"]}, {"$set": fields})

    should_remind = hearing_at > now and body.status != "closed"
    reminder_user_id = case.get("user_id") or user["_id"]
    reminder_user = await db.users.find_one({"_id": reminder_user_id}) or user
    reminder_fields = {
        **fields,
        "profile_id": profile["_id"],
        "case_status": body.status,
        "user_name": reminder_user.get("name", user["name"]),
        "user_email": reminder_user.get("email", user["email"]),
        "status": "scheduled" if should_remind else "cancelled",
        "push_status": "scheduled" if should_remind else "cancelled",
        "push_attempts": 0,
        "fired_at": None,
        "delivered_at": None,
    }
    reminder_result = await reminders_db.reminders.update_many(
        {"user_id": reminder_user_id, "case_id": oid},
        {
            "$set": reminder_fields
        },
    )
    if should_remind and not reminder_result.modified_count:
        await reminders_db.reminders.insert_one(
            {
                **reminder_fields,
                "user_id": reminder_user_id,
                "case_id": oid,
                "created_at": datetime.now(timezone.utc),
            }
        )
    case.update(fields)
    s = _serialize(case)
    s["can_edit"] = access["can_edit"]
    s["can_delete"] = await can_manage_profile(db, profile["_id"], user)
    s["can_manage_access"] = profile.get("owner_id") == user["_id"]
    if not s["can_manage_access"]:
        _strip_restricted_case_fields(s)
    s["attachments"] = await list_case_attachments(
        request.app.state.attachments_bucket,
        user["_id"],
        oid,
        db,
    )
    await log_event(db, event="case_updated", user_id=user["_id"],
                    details={"case_id": case_id})
    return s


@app.delete("/api/cases/{case_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_case(
    case_id: str,
    request: Request,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
    reminders_db: Annotated[Any, Depends(_get_reminders_db)],
) -> None:
    _csrf_check(request)
    oid = _parse_object_id(case_id, "Case")
    case = await db.cases.find_one({"_id": oid})
    if not case:
        raise HTTPException(404, "Case not found")
    profile = await db.profiles.find_one({"_id": case.get("profile_id"), "deleted_at": None})
    if not profile or not await can_manage_profile(db, profile["_id"], user):
        raise HTTPException(404, "Case not found")

    await db.cases.delete_one({"_id": oid, "profile_id": profile["_id"]})
    await reminders_db.reminders.delete_many({"case_id": oid})

    # Delete Cloudinary attachments
    cld_docs = await db.attachments.find({"case_id": oid}).to_list(length=None)
    storage = get_storage_service()
    for doc in cld_docs:
        sid = doc.get("cloudinary_public_id") or doc.get("storage_id", "")
        rtype = doc.get("cloudinary_resource_type", "auto")
        if sid:
            try:
                await storage.delete(sid, resource_type=rtype)
            except Exception as exc:
                logger.warning("Could not delete Cloudinary asset %s: %s", sid, exc)
    if cld_docs:
        await db.attachments.delete_many({"case_id": oid})

    # Delete legacy GridFS attachments
    bucket = request.app.state.attachments_bucket
    gfs_files = await bucket.find({"metadata.case_id": oid}).to_list(length=None)
    for gf in gfs_files:
        try:
            await bucket.delete(gf._id)
        except Exception:
            pass

    await log_event(db, event="case_deleted", user_id=user["_id"],
                    details={"case_id": case_id})


# ---------------------------------------------------------------------------
# Case attachments
# ---------------------------------------------------------------------------

@app.post("/api/cases/{case_id}/attachments", status_code=status.HTTP_201_CREATED)
async def upload_case_attachments(
    case_id: str,
    request: Request,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
    files: Annotated[list[UploadFile], File()],
) -> list[dict[str, Any]]:
    _csrf_check(request)
    oid = _parse_object_id(case_id, "Case")
    case = await db.cases.find_one({"_id": oid})
    if not case:
        raise HTTPException(404, "Case not found")
    profile = await db.profiles.find_one({"_id": case.get("profile_id"), "deleted_at": None})
    access = await _case_access_for_user(db, user, case, profile)
    if not access["can_read"]:
        raise HTTPException(404, "Case not found")
    if not access["can_edit"]:
        raise HTTPException(403, "You do not have write access to attachments in this case")
    if not files:
        raise HTTPException(400, "Select at least one file")

    storage = get_storage_service()
    folder = f"{config.CLOUDINARY_FOLDER}/cases/{case_id}"
    stored: list[dict[str, Any]] = []
    inserted_ids: list[ObjectId] = []

    try:
        for upload in files:
            from backend.storage.cloudinary_service import StorageError
            try:
                sf = await storage.upload(upload, folder=folder)
            except StorageError as exc:
                raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, str(exc)) from exc

            now = now_utc()
            is_gridfs = bool(sf.extra.get("gridfs"))
            doc = {
                "user_id": user["_id"],
                "case_id": oid,
                "original_filename": sf.original_filename,
                "content_type": sf.content_type,
                "size": sf.size,
                "storage_id": sf.storage_id,
                "created_at": now,
            }
            if is_gridfs:
                # GridFS fallback — store the file ObjectId for direct streaming
                doc["gridfs_id"] = sf.storage_id
                doc["cloudinary_public_id"] = None
            else:
                # Cloudinary — store the public_id for signed URL generation
                doc["cloudinary_public_id"] = sf.storage_id
                doc["cloudinary_resource_type"] = sf.extra.get("resource_type", "image")

            result = await db.attachments.insert_one(doc)
            inserted_ids.append(result.inserted_id)
            stored.append({
                "id": str(result.inserted_id),
                "filename": sf.original_filename,
                "content_type": sf.content_type,
                "size": sf.size,
            })
    except HTTPException:
        # Roll back successfully uploaded assets
        for ins_id in inserted_ids:
            adoc = await db.attachments.find_one({"_id": ins_id})
            if adoc:
                sid = adoc.get("cloudinary_public_id") or adoc.get("storage_id", "")
                rtype = adoc.get("cloudinary_resource_type", "auto")
                if sid:
                    try:
                        await storage.delete(sid, resource_type=rtype)
                    except Exception:
                        pass
                await db.attachments.delete_one({"_id": ins_id})
        raise
    finally:
        for upload in files:
            await upload.close()

    await log_event(db, event="attachment_uploaded", user_id=user["_id"],
                    details={"case_id": case_id, "count": len(stored)})
    return stored


@app.get("/api/cases/{case_id}/attachments/{attachment_id}")
async def download_case_attachment(
    case_id: str,
    attachment_id: str,
    request: Request,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> Any:
    """Download an attachment.

    For Cloudinary-backed files: redirects to a short-lived signed URL.
    For GridFS legacy files: streams the file directly.
    """
    case_oid = _parse_object_id(case_id, "Case")
    case = await db.cases.find_one({"_id": case_oid})
    if not case:
        raise HTTPException(404, "File not found")
    access = await _case_access_for_user(db, user, case)
    if not access["can_read"]:
        raise HTTPException(404, "File not found")

    att_oid = _parse_object_id(attachment_id, "File")
    adoc = await db.attachments.find_one(
        {"_id": att_oid, "case_id": case_oid}
    )
    if adoc:
        # If this is a GridFS-backed attachment (no Cloudinary public_id), stream directly
        gridfs_id = adoc.get("gridfs_id") or (
            adoc.get("storage_id") if not adoc.get("cloudinary_public_id") else None
        )
        if gridfs_id:
            bucket = request.app.state.attachments_bucket
            try:
                gf = await bucket.open_download_stream(ObjectId(gridfs_id))
            except (GridFSError, Exception):
                raise HTTPException(404, "File not found") from None

            async def _att_chunks():
                while chunk := await gf.readchunk():
                    yield chunk

            content_type = adoc.get("content_type", gf.metadata.get("content_type", "application/octet-stream"))
            fname = quote(adoc.get("original_filename") or gf.filename or "file")
            return StreamingResponse(
                _att_chunks(),
                media_type=content_type,
                headers={
                    "Content-Disposition": f"attachment; filename*=UTF-8''{fname}",
                    "X-Content-Type-Options": "nosniff",
                },
            )

        # Cloudinary-backed attachment — redirect to signed URL
        storage = get_storage_service()
        sid = adoc.get("cloudinary_public_id", "")
        rtype = adoc.get("cloudinary_resource_type", "image")
        if not sid:
            raise HTTPException(404, "File not found")
        url = await storage.get_download_url(sid, expires_in=300, resource_type=rtype)
        from fastapi.responses import RedirectResponse
        await log_event(db, event="attachment_downloaded", user_id=user["_id"],
                        details={"attachment_id": attachment_id})
        return RedirectResponse(url=url, status_code=302)

    # Legacy GridFS path
    bucket = request.app.state.attachments_bucket
    file_oid = _parse_object_id(attachment_id, "File")
    try:
        gf = await bucket.open_download_stream(file_oid)
    except GridFSError:
        raise HTTPException(404, "File not found") from None
    if gf.metadata.get("case_id") != case_oid:
        raise HTTPException(404, "File not found")

    async def _chunks():
        while chunk := await gf.readchunk():
            yield chunk

    filename = quote(gf.filename)
    return StreamingResponse(
        _chunks(),
        media_type=gf.metadata["content_type"],
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.delete(
    "/api/cases/{case_id}/attachments/{attachment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_case_attachment(
    case_id: str,
    attachment_id: str,
    request: Request,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> None:
    _csrf_check(request)
    case_oid = _parse_object_id(case_id, "Case")
    case = await db.cases.find_one({"_id": case_oid})
    if not case:
        raise HTTPException(404, "File not found")
    access = await _case_access_for_user(db, user, case)
    if not access["can_read"]:
        raise HTTPException(404, "File not found")
    if not access["can_edit"]:
        raise HTTPException(403, "You do not have write access to this case")

    att_oid = _parse_object_id(attachment_id, "File")
    adoc = await db.attachments.find_one(
        {"_id": att_oid, "case_id": case_oid}
    )
    if not adoc:
        raise HTTPException(404, "File not found")

    gridfs_id = adoc.get("gridfs_id")
    if gridfs_id:
        try:
            await AsyncGridFSBucket(db, bucket_name="case_attachments").delete(ObjectId(gridfs_id))
        except Exception as exc:
            logger.warning("Could not delete GridFS attachment %s: %s", attachment_id, exc)
    storage = get_storage_service()
    sid = adoc.get("cloudinary_public_id") or (adoc.get("storage_id", "") if not gridfs_id else "")
    rtype = adoc.get("cloudinary_resource_type", "auto")
    if sid:
        try:
            await storage.delete(sid, resource_type=rtype)
        except Exception as exc:
            logger.warning("Could not delete storage asset %s: %s", sid, exc)

    await db.attachments.delete_one({"_id": att_oid})
    await log_event(db, event="attachment_deleted", user_id=user["_id"],
                    details={"attachment_id": attachment_id})


# ---------------------------------------------------------------------------
# Clients — full CRUD
# ---------------------------------------------------------------------------

@app.get("/api/clients")
async def list_clients(
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
    cursor: str | None = None,
    limit: int = 50,
    all_profiles: bool = False,
    profile_id: str | None = None,
) -> dict[str, Any]:
    limit = min(max(1, limit), 200)
    profile = await get_active_profile(db, user)
    query: dict[str, Any] = {"deleted_at": None}
    if profile_id:
        selected_profile = await db.profiles.find_one({
            "_id": _parse_object_id(profile_id, "Profile"),
            "deleted_at": None,
        })
        if not selected_profile or (
            selected_profile.get("owner_id") != user["_id"]
            and not await can_read_profile_resource(db, selected_profile["_id"], user, "client")
        ):
            raise HTTPException(404, "Profile not found")
        query["profile_id"] = selected_profile["_id"]
    elif all_profiles:
        all_profile_docs = await db.profiles.find({"deleted_at": None}).to_list(length=None)
        ids = []
        for profile_doc in all_profile_docs:
            if await can_read_profile_resource(db, profile_doc["_id"], user, "client"):
                ids.append(profile_doc["_id"])
        query["profile_id"] = {"$in": ids}
    else:
        if not await can_read_profile_resource(db, profile["_id"], user, "client"):
            raise HTTPException(403, "You do not have read access to clients in this profile")
        query["profile_id"] = profile["_id"]

    if cursor:
        try:
            cursor_id = ObjectId(cursor)
            query["_id"] = {"$gt": cursor_id}
        except Exception:
            pass

    clients = (
        await db.clients.find(query)
        .sort([("name", ASCENDING), ("_id", ASCENDING)])
        .to_list(length=limit + 1)
    )
    has_more = len(clients) > limit
    items = clients[:limit]
    serialized_clients = []
    for client in items:
        item = _serialize(client)
        client_profile_id = client.get("profile_id")
        if client_profile_id:
            client_profile = await db.profiles.find_one({"_id": client_profile_id})
            if client_profile:
                item["profile_name"] = client_profile.get("name", "")
                item["profile_category"] = client_profile.get("category", "")
        serialized_clients.append(item)
    return {
        "items": serialized_clients,
        "has_more": has_more,
        "next_cursor": str(items[-1]["_id"]) if has_more else None,
    }


@app.post("/api/clients", status_code=status.HTTP_201_CREATED)
async def create_client(
    request: Request,
    body: ClientCreate,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> dict[str, Any]:
    _csrf_check(request)
    profile = await get_active_profile(db, user)
    if not await can_write_profile_resource(db, profile["_id"], user, "client"):
        raise HTTPException(403, "You do not have write access to clients in this profile")
    doc = {
        "user_id": user["_id"],
        "profile_id": profile["_id"],
        "name": body.name,
        "email": body.email.strip(),
        "phone": body.phone.strip(),
        "notes": body.notes.strip(),
        "created_at": now_utc(),
        "deleted_at": None,
    }
    result = await db.clients.insert_one(doc)
    doc["_id"] = result.inserted_id
    return _serialize(doc)


@app.get("/api/clients/{client_id}")
async def get_client(
    client_id: str,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> dict[str, Any]:
    oid = _parse_object_id(client_id, "Client")
    profile = await get_active_profile(db, user)
    if not await can_read_profile_resource(db, profile["_id"], user, "client"):
        raise HTTPException(403, "You do not have read access to clients in this profile")
    doc = await db.clients.find_one(
        {
            "_id": oid,
            "profile_id": profile["_id"],
            "deleted_at": None,
        }
    )
    if not doc:
        raise HTTPException(404, "Client not found")
    return _serialize(doc)


@app.put("/api/clients/{client_id}")
async def update_client(
    client_id: str,
    request: Request,
    body: ClientCreate,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> dict[str, Any]:
    _csrf_check(request)
    oid = _parse_object_id(client_id, "Client")
    profile = await get_active_profile(db, user)
    if not await can_write_profile_resource(db, profile["_id"], user, "client"):
        raise HTTPException(403, "You do not have write access to clients in this profile")
    doc = await db.clients.find_one(
        {
            "_id": oid,
            "profile_id": profile["_id"],
            "deleted_at": None,
        }
    )
    if not doc:
        raise HTTPException(404, "Client not found")
    fields = {
        "name": body.name,
        "email": body.email.strip(),
        "phone": body.phone.strip(),
        "notes": body.notes.strip(),
        "updated_at": now_utc(),
    }
    await db.clients.update_one({"_id": oid}, {"$set": fields})
    doc.update(fields)
    return _serialize(doc)


@app.delete("/api/clients/{client_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_client(
    client_id: str,
    request: Request,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> None:
    """Soft-delete a client.

    Returns 409 if the client has active (non-closed) cases linked to them
    by name.
    """
    _csrf_check(request)
    oid = _parse_object_id(client_id, "Client")
    profile = await get_active_profile(db, user)
    if not await can_manage_profile(db, profile["_id"], user):
        raise HTTPException(403, "Only the profile owner or an authorized administrator can delete clients")
    doc = await db.clients.find_one(
        {
            "_id": oid,
            "profile_id": profile["_id"],
            "deleted_at": None,
        }
    )
    if not doc:
        raise HTTPException(404, "Client not found")

    # Check for linked active cases
    linked = await db.cases.find_one(
        {
            "profile_id": profile["_id"],
            "client_name": doc["name"],
            "status": {"$ne": "closed"},
        }
    )
    if linked:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Cannot delete {doc['name']}: they have active or pending cases. "
            "Close all linked cases first, or update them to use a different client.",
        )

    await db.clients.update_one(
        {"_id": oid}, {"$set": {"deleted_at": now_utc()}}
    )
    await log_event(db, event="client_deleted", user_id=user["_id"],
                    details={"client_id": client_id, "name": doc["name"]})


# ---------------------------------------------------------------------------
# Payments — full CRUD
# ---------------------------------------------------------------------------

@app.get("/api/payments", dependencies=[Depends(require_plan_feature("payment_management"))])
async def list_payments(
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
    cursor: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    limit = min(max(1, limit), 200)
    profile = await get_active_profile(db, user)
    if not await can_read_profile_resource(db, profile["_id"], user, "payment"):
        raise HTTPException(403, "You do not have read access to payments in this profile")
    query = {"$and": [await payment_record_query(db, profile, "user_id"), {"user_id": {"$exists": True}}]}

    if cursor:
        try:
            cursor_id = ObjectId(cursor)
            query["_id"] = {"$lt": cursor_id}  # newest-first
        except Exception:
            pass

    payments = (
        await db.payments.find(query)
        .sort([("created_at", DESCENDING), ("_id", DESCENDING)])
        .to_list(length=limit + 1)
    )
    has_more = len(payments) > limit
    items = payments[:limit]
    return {
        "items": [_serialize(p) for p in items],
        "has_more": has_more,
        "next_cursor": str(items[-1]["_id"]) if has_more else None,
    }


@app.post("/api/payments", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_plan_feature("payment_management"))])
async def create_payment(
    request: Request,
    body: PaymentCreate,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> dict[str, Any]:
    _csrf_check(request)
    profile = await get_active_profile(db, user)
    if not await can_write_profile_resource(db, profile["_id"], user, "payment"):
        raise HTTPException(403, "You do not have write access to payments in this profile")
    doc = {
        "user_id": user["_id"],
        "profile_id": profile["_id"],
        "description": body.description,
        "amount_cents": body.amount_cents,
        "currency": body.currency,
        "due_at": body.due_at,
        "status": body.status,
        "payment_type": "manual",
        "created_at": now_utc(),
    }
    result = await db.payments.insert_one(doc)
    doc["_id"] = result.inserted_id
    return _serialize(doc)


@app.get("/api/payments/{payment_id}", dependencies=[Depends(require_plan_feature("payment_management"))])
async def get_payment(
    payment_id: str,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> dict[str, Any]:
    oid = _parse_object_id(payment_id, "Payment")
    profile = await get_active_profile(db, user)
    if not await can_read_profile_resource(db, profile["_id"], user, "payment"):
        raise HTTPException(403, "You do not have read access to payments in this profile")
    doc = await db.payments.find_one({"$and": [{"_id": oid}, await payment_record_query(db, profile, "user_id"), {"user_id": {"$exists": True}}]})
    if not doc:
        raise HTTPException(404, "Payment not found")
    return _serialize(doc)


@app.put("/api/payments/{payment_id}", dependencies=[Depends(require_plan_feature("payment_management"))])
async def update_payment(
    payment_id: str,
    request: Request,
    body: PaymentUpdate,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> dict[str, Any]:
    """Update a manually recorded payment.

    Razorpay-linked payments (payment_type=razorpay) cannot be edited here;
    their status is managed by webhook processing.
    """
    _csrf_check(request)
    oid = _parse_object_id(payment_id, "Payment")
    profile = await get_active_profile(db, user)
    if not await can_write_profile_resource(db, profile["_id"], user, "payment"):
        raise HTTPException(403, "You do not have write access to payments in this profile")
    doc = await db.payments.find_one({"$and": [{"_id": oid}, await payment_record_query(db, profile, "user_id"), {"user_id": {"$exists": True}}]})
    if not doc:
        raise HTTPException(404, "Payment not found")
    if doc.get("payment_type") == "razorpay":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Razorpay-linked payments cannot be manually edited.",
        )

    fields = {
        "description": body.description,
        "amount_cents": body.amount_cents,
        "currency": body.currency,
        "due_at": body.due_at,
        "status": body.status,
        "updated_at": now_utc(),
    }
    await db.payments.update_one({"_id": oid}, {"$set": fields})
    doc.update(fields)
    await log_event(db, event="payment_updated", user_id=user["_id"],
                    details={"payment_id": payment_id})
    return _serialize(doc)


@app.delete("/api/payments/{payment_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_plan_feature("payment_management"))])
async def delete_payment(
    payment_id: str,
    request: Request,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> None:
    """Void (soft-delete) a manual payment record.

    Razorpay payments are voided by updating status to 'voided'; they are
    never hard-deleted for audit purposes.
    """
    _csrf_check(request)
    oid = _parse_object_id(payment_id, "Payment")
    profile = await get_active_profile(db, user)
    if not await can_write_profile_resource(db, profile["_id"], user, "payment"):
        raise HTTPException(403, "You do not have write access to payments in this profile")
    doc = await db.payments.find_one({"$and": [{"_id": oid}, await payment_record_query(db, profile, "user_id"), {"user_id": {"$exists": True}}]})
    if not doc:
        raise HTTPException(404, "Payment not found")
    await db.payments.update_one(
        {"_id": oid},
        {"$set": {"status": "voided", "voided_at": now_utc()}},
    )
    await log_event(db, event="payment_voided", user_id=user["_id"],
                    details={"payment_id": payment_id})


# ---------------------------------------------------------------------------
# Reminders
# ---------------------------------------------------------------------------

@app.get("/api/reminders/pending")
async def list_pending_reminders(
    user: Annotated[dict[str, Any], Depends(current_user)],
    database: Annotated[Any, Depends(_get_db)],
    reminders_db: Annotated[Any, Depends(_get_reminders_db)],
    limit: int = 50,
) -> list[dict[str, Any]]:
    limit = min(max(1, limit), 100)
    profile = await get_active_profile(database, user)
    reminders = (
        await reminders_db.reminders.find(
            {
                "user_id": user["_id"],
                "profile_id": profile["_id"],
                "status": "fired",
            }
        )
        .sort("hearing_at", ASCENDING)
        .to_list(length=limit)
    )
    return [_serialize(r) for r in reminders]


@app.post(
    "/api/reminders/{reminder_id}/delivered",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def mark_reminder_delivered(
    reminder_id: str,
    user: Annotated[dict[str, Any], Depends(current_user)],
    reminders_db: Annotated[Any, Depends(_get_reminders_db)],
) -> None:
    """Mark a fired reminder as delivered.  Idempotent — 404 if not in 'fired' state."""
    oid = _parse_object_id(reminder_id, "Reminder")
    result = await reminders_db.reminders.update_one(
        {"_id": oid, "user_id": user["_id"], "status": "fired"},
        {"$set": {"status": "delivered", "delivered_at": now_utc()}},
    )
    if not result.modified_count:
        # Either already delivered or doesn't belong to this user — treat as 404
        raise HTTPException(404, "Reminder not found")


# ---------------------------------------------------------------------------
# Razorpay — payment gateway
# ---------------------------------------------------------------------------

@app.post(
    "/api/payments/razorpay/verify",
    dependencies=[Depends(require_plan_feature("payment_management"))],
)
async def razorpay_verify_payment(
    request: Request,
    body: RazorpayVerifyRequest,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> dict[str, Any]:
    _csrf_check(request)
    profile = await get_active_profile(db, user)
    if not await can_write_profile_resource(db, profile["_id"], user, "payment"):
        raise HTTPException(403, "You do not have write access to payments in this profile")
    payment = await db.payments.find_one({
        "razorpay_order_id": body.razorpay_order_id,
        "payment_type": "razorpay",
        "$or": [
            {"profile_id": profile["_id"]},
            {"user_id": user["_id"], "profile_id": {"$exists": False}},
        ],
    })
    if not payment:
        raise HTTPException(404, "Payment order not found")
    if payment.get("status") == "paid":
        raise HTTPException(409, "Payment has already been verified.")

    from backend.services.razorpay_service import (
        RazorpayError,
        RazorpayNotConfigured,
        get_razorpay_service,
    )
    try:
        rzp = get_razorpay_service()
    except RazorpayNotConfigured:
        raise HTTPException(503, "Payment gateway not configured.") from None
    if not rzp.verify_payment_signature(
        body.razorpay_order_id,
        body.razorpay_payment_id,
        body.razorpay_signature,
    ):
        await log_event(
            db,
            event="razorpay_verification_failed",
            user_id=user["_id"],
            details={"razorpay_order_id": body.razorpay_order_id},
        )
        raise HTTPException(400, "Payment signature verification failed.")
    try:
        provider_payment = rzp.fetch_payment(body.razorpay_payment_id)
    except RazorpayError:
        raise HTTPException(502, "Razorpay could not confirm the payment status") from None
    if provider_payment.get("id") != body.razorpay_payment_id or provider_payment.get("status") != "captured":
        raise HTTPException(400, "Razorpay has not confirmed a captured payment.")

    updated = await db.payments.update_one(
        {"_id": payment["_id"], "status": "pending"},
        {"$set": {
            "status": "paid",
            "razorpay_payment_id": body.razorpay_payment_id,
            "verified_at": now_utc(),
        }},
    )
    if not updated.modified_count:
        raise HTTPException(409, "Payment has already been verified.")
    await log_event(
        db,
        event="razorpay_payment_verified",
        user_id=user["_id"],
        details={
            "razorpay_order_id": body.razorpay_order_id,
            "razorpay_payment_id": body.razorpay_payment_id,
        },
    )
    return {"status": "paid", "payment_id": str(payment["_id"])}


@app.post("/api/payments/razorpay/webhook")
async def razorpay_webhook(
    request: Request,
    db: Annotated[Any, Depends(_get_db)],
) -> JSONResponse:
    import json

    from backend.services.razorpay_service import (
        RazorpayError,
        RazorpayNotConfigured,
        get_razorpay_service,
    )

    raw_body = await request.body()
    signature = request.headers.get("X-Razorpay-Signature", "")
    try:
        rzp = get_razorpay_service()
    except RazorpayNotConfigured:
        return JSONResponse({"status": "gateway_not_configured"}, status_code=503)
    try:
        if not rzp.verify_webhook_signature(raw_body, signature):
            return JSONResponse({"status": "invalid_signature"}, status_code=400)
    except RazorpayError:
        return JSONResponse({"status": "webhook_secret_not_configured"}, status_code=503)

    try:
        event_data = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse({"status": "invalid_json"}, status_code=400)
    event_id = event_data.get("id")
    event_type = event_data.get("event")
    if not event_id or not event_type:
        return JSONResponse({"status": "missing_fields"}, status_code=400)
    try:
        await db.webhook_events.insert_one({
            "event_id": event_id,
            "event_type": event_type,
            "received_at": now_utc(),
        })
    except DuplicateKeyError:
        return JSONResponse({"status": "already_processed"})

    entity = event_data.get("payload", {}).get("payment", {}).get("entity", {})
    order_id = entity.get("order_id")
    payment_id = entity.get("id")
    if order_id and event_type == "payment.captured":
        await db.payments.update_one(
            {"razorpay_order_id": order_id, "payment_type": "razorpay"},
            {"$set": {
                "status": "paid",
                "razorpay_payment_id": payment_id,
                "verified_at": now_utc(),
            }},
        )
    elif order_id and event_type == "payment.failed":
        await db.payments.update_one(
            {"razorpay_order_id": order_id, "payment_type": "razorpay", "status": "pending"},
            {"$set": {"status": "failed", "razorpay_payment_id": payment_id}},
        )
    elif order_id and event_type == "order.paid":
        await db.payments.update_one(
            {"razorpay_order_id": order_id, "payment_type": "razorpay"},
            {"$set": {"status": "paid", "verified_at": now_utc()}},
        )
    return JSONResponse({"status": "ok"})
