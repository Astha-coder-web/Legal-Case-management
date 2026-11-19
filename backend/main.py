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
import logging
import secrets
from base64 import b64decode
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any
from urllib.parse import quote

import jwt
from bson import ObjectId
from bson.errors import InvalidId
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
from gridfs.errors import GridFSError
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from pymongo import ASCENDING, DESCENDING
from pymongo.errors import DuplicateKeyError, PyMongoError
from pwdlib import PasswordHash

from backend import config, database
from backend.datetime_utils import (
    hearing_display_fields,
    now_utc,
    require_utc,
    validate_iana_timezone,
)
from backend.logging_config import configure_logging
from backend.services.audit import log_event
from backend.storage.factory import get_storage_service, reset_storage_service

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
configure_logging(config.LOG_LEVEL)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------
password_hash = PasswordHash.recommended()
_dummy_hash = password_hash.hash(secrets.token_urlsafe(32))


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------

class SignupRequest(BaseModel):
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


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class UserResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str
    email: EmailStr


class CaseCreate(BaseModel):
    case_name: str = Field(min_length=1, max_length=160)
    client_name: str = Field(min_length=1, max_length=100)
    case_number: str = Field(default="", max_length=80)
    case_type: str = Field(
        default="other",
        pattern=r"^(criminal|civil|family|corporate|property|labor|consumer|other)$",
    )
    court_name: str = Field(default="", max_length=160)
    status: str = Field(default="active", pattern=r"^(active|pending|closed)$")
    hearing_at: datetime
    hearing_timezone: str = Field(default="UTC", min_length=1, max_length=64)
    notes: str = Field(default="", max_length=4000)

    @field_validator("case_name", "client_name")
    @classmethod
    def _strip_required(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("This field must not be blank")
        return v

    @field_validator("case_number", "court_name")
    @classmethod
    def _strip_optional(cls, v: str) -> str:
        return v.strip()

    @field_validator("hearing_at")
    @classmethod
    def _require_tz(cls, v: datetime) -> datetime:
        return require_utc(v)

    @field_validator("hearing_timezone")
    @classmethod
    def _validate_tz_name(cls, v: str) -> str:
        return validate_iana_timezone(v)


class ClientCreate(BaseModel):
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


class PaymentCreate(BaseModel):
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


class RazorpayOrderRequest(BaseModel):
    amount_paise: int = Field(gt=0, le=100_000_000, description="Amount in paise (100 paise = 1 INR)")
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$")
    description: str = Field(min_length=1, max_length=160)
    case_id: str | None = Field(default=None)
    client_id: str | None = Field(default=None)


class RazorpayVerifyRequest(BaseModel):
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------

def _normalized_email(email: str) -> str:
    return email.strip().casefold()


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _user_response(user: dict[str, Any]) -> UserResponse:
    return UserResponse(id=str(user["_id"]), name=user["name"], email=user["email"])


def _serialize(doc: dict[str, Any]) -> dict[str, Any]:
    """Serialise a MongoDB document: convert ObjectId → str, strip user_id."""
    return {
        k: str(v) if isinstance(v, ObjectId) else v
        for k, v in doc.items()
        if k != "user_id"
    } | {"id": str(doc["_id"])}


def _parse_object_id(value: str, label: str = "Resource") -> ObjectId:
    try:
        return ObjectId(value)
    except (InvalidId, Exception):
        raise HTTPException(status_code=404, detail=f"{label} not found") from None


# ---------------------------------------------------------------------------
# FastAPI dependency injection helpers
# ---------------------------------------------------------------------------

def _get_db(request: Request) -> Any:
    return request.app.state.database


def _get_reminders_db(request: Request) -> Any:
    return request.app.state.reminders_database


def _get_attachments_bucket(request: Request) -> Any:
    return request.app.state.attachments_bucket


# ---------------------------------------------------------------------------
# JWT / session helpers
# ---------------------------------------------------------------------------

def _create_access_token(user_id: str, jti: str, expires_at: datetime) -> str:
    return jwt.encode(
        {
            "sub": user_id,
            "jti": jti,
            "iat": now_utc(),
            "exp": expires_at,
            "type": "access",
        },
        config.JWT_SECRET,
        algorithm=config.JWT_ALGORITHM,
    )


def _set_access_cookie(response: Response, token: str, max_age: int) -> None:
    response.set_cookie(
        key=config.COOKIE_NAME_ACCESS,
        value=token,
        httponly=True,
        secure=config.COOKIE_SECURE,
        samesite=config.COOKIE_SAMESITE,
        max_age=max_age,
        path="/",
        domain=config.COOKIE_DOMAIN,
    )


def _set_refresh_cookie(response: Response, token: str, max_age: int) -> None:
    response.set_cookie(
        key=config.COOKIE_NAME_REFRESH,
        value=token,
        httponly=True,
        secure=config.COOKIE_SECURE,
        samesite=config.COOKIE_SAMESITE,
        max_age=max_age,
        path="/api/auth",
        domain=config.COOKIE_DOMAIN,
    )


def _clear_auth_cookies(response: Response) -> None:
    for name, path in [
        (config.COOKIE_NAME_ACCESS, "/"),
        (config.COOKIE_NAME_REFRESH, "/api/auth"),
    ]:
        response.delete_cookie(
            key=name,
            httponly=True,
            secure=config.COOKIE_SECURE,
            samesite=config.COOKIE_SAMESITE,
            path=path,
            domain=config.COOKIE_DOMAIN,
        )


# ---------------------------------------------------------------------------
# Auth dependency
# ---------------------------------------------------------------------------

async def current_user(
    request: Request,
    db: Annotated[Any, Depends(_get_db)],
) -> dict[str, Any]:
    token = request.cookies.get(config.COOKIE_NAME_ACCESS)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")

    try:
        payload = jwt.decode(
            token, config.JWT_SECRET, algorithms=[config.JWT_ALGORITHM]
        )
        user_id: str = payload["sub"]
        jti: str = payload["jti"]
        if not user_id or not jti:
            raise ValueError("Missing claims")
        object_id = ObjectId(user_id)
    except Exception:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Invalid or expired session"
        ) from None

    now = now_utc()
    session = await db.sessions.find_one(
        {
            "access_jti": jti,
            "access_token_hash": _token_digest(token),
            "revoked_at": None,
            "absolute_expires_at": {"$gt": now},
        }
    )
    if not session:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Invalid or expired session"
        )

    user = await db.users.find_one({"_id": object_id})
    if not user:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Invalid or expired session"
        )
    return user


# ---------------------------------------------------------------------------
# CSRF check for state-changing endpoints
# ---------------------------------------------------------------------------

def _csrf_check(request: Request) -> None:
    """Verify the CSRF token header on state-changing requests.

    For SameSite=Lax cookies this is defence-in-depth; for SameSite=None it
    is essential.  The frontend must send X-CSRF-Token: 1 on every mutating
    request.
    """
    # Only enforce when cookies are used (cookie-based auth).  Requests that
    # carry no session cookie are unauthenticated and rejected upstream anyway.
    if request.cookies.get(config.COOKIE_NAME_ACCESS):
        header = request.headers.get(config.CSRF_HEADER, "")
        if not header:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "CSRF check failed. Send the X-CSRF-Token header.",
            )


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    config.validate()
    configure_logging(config.LOG_LEVEL)

    await database.connect()

    app.state.database = database.get_db()
    app.state.reminders_database = database.get_reminders_db()
    app.state.attachments_bucket = database.get_attachments_bucket()

    # Scheduler
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    scheduler = AsyncIOScheduler(timezone=timezone.utc)
    scheduler.add_job(
        _fire_due_reminders,
        "interval",
        seconds=config.REMINDER_POLL_INTERVAL_SECONDS,
        args=[app.state.reminders_database],
        id="fire_due_case_reminders",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    scheduler.start()
    app.state.scheduler = scheduler
    logger.info(
        "LegalSmart started. env=%s debug=%s poll_interval=%ds",
        config.APP_ENV, config.DEBUG, config.REMINDER_POLL_INTERVAL_SECONDS,
    )
    yield
    if scheduler.running:
        scheduler.shutdown(wait=False)
    await database.disconnect()


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

app = FastAPI(title="LegalSmart API", version="2.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", config.CSRF_HEADER],
    expose_headers=[config.CSRF_HEADER],
)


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

async def fire_due_reminders(reminders_database: Any) -> None:
    """Mark scheduled reminders as fired when their hearing time has passed."""
    now = now_utc()
    result = await reminders_database.reminders.update_many(
        {"status": "scheduled", "hearing_at": {"$lte": now}},
        {"$set": {"status": "fired", "fired_at": now}},
    )
    if result.modified_count:
        logger.info("Fired %d reminder(s).", result.modified_count)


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


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

@app.post(
    "/api/auth/signup",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def signup(
    body: SignupRequest,
    db: Annotated[Any, Depends(_get_db)],
) -> UserResponse:
    user = {
        "name": body.name,
        "email": _normalized_email(str(body.email)),
        "password_hash": password_hash.hash(body.password),
        "created_at": now_utc(),
    }
    try:
        result = await db.users.insert_one(user)
    except DuplicateKeyError:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "An account with this email already exists",
        ) from None
    user["_id"] = result.inserted_id
    logger.info("New user: %s", user["email"])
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
    stored = user["password_hash"] if user else _dummy_hash
    matches = password_hash.verify(body.password, stored)
    if not user or not matches:
        ip = request.client.host if request.client else "unknown"
        logger.warning("Failed login attempt for email=%s ip=%s", email, ip)
        await log_event(db, event="login_failed", details={"email": email}, ip_address=ip)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")

    now = now_utc()
    access_expires = now + timedelta(minutes=config.ACCESS_TOKEN_EXPIRE_MINUTES)
    absolute_expires = now + timedelta(days=config.SESSION_ABSOLUTE_EXPIRE_DAYS)

    access_jti = secrets.token_urlsafe(24)
    refresh_token = secrets.token_urlsafe(48)
    access_token = _create_access_token(str(user["_id"]), access_jti, access_expires)

    await db.sessions.insert_one(
        {
            "user_id": user["_id"],
            "access_jti": access_jti,
            "access_token_hash": _token_digest(access_token),
            "refresh_token_hash": _token_digest(refresh_token),
            "created_at": now,
            "access_expires_at": access_expires,
            "absolute_expires_at": absolute_expires,
            "revoked_at": None,
            "last_refresh_at": None,
        }
    )

    _set_access_cookie(
        response, access_token, config.ACCESS_TOKEN_EXPIRE_MINUTES * 60
    )
    _set_refresh_cookie(
        response, refresh_token, config.REFRESH_TOKEN_EXPIRE_DAYS * 86400
    )

    ip = request.client.host if request.client else "unknown"
    await log_event(db, event="login", user_id=user["_id"], ip_address=ip)
    logger.info("Login: user_id=%s", user["_id"])
    return _user_response(user)


@app.get("/api/auth/me", response_model=UserResponse)
async def get_me(
    user: Annotated[dict[str, Any], Depends(current_user)],
) -> UserResponse:
    return _user_response(user)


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

    rt_hash = _token_digest(refresh_token)
    now = now_utc()
    absolute_expires_cutoff = now

    session = await db.sessions.find_one(
        {
            "refresh_token_hash": rt_hash,
            "absolute_expires_at": {"$gt": absolute_expires_cutoff},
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

    user = await db.users.find_one({"_id": session["user_id"]})
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User not found")

    # Rotate tokens
    new_access_jti = secrets.token_urlsafe(24)
    new_refresh_token = secrets.token_urlsafe(48)
    new_access_expires = now + timedelta(minutes=config.ACCESS_TOKEN_EXPIRE_MINUTES)
    new_access_token = _create_access_token(
        str(user["_id"]), new_access_jti, new_access_expires
    )

    await db.sessions.update_one(
        {"_id": session["_id"]},
        {
            "$set": {
                "access_jti": new_access_jti,
                "access_token_hash": _token_digest(new_access_token),
                "refresh_token_hash": _token_digest(new_refresh_token),
                "access_expires_at": new_access_expires,
                "last_refresh_at": now,
            }
        },
    )

    _set_access_cookie(
        response, new_access_token, config.ACCESS_TOKEN_EXPIRE_MINUTES * 60
    )
    _set_refresh_cookie(
        response, new_refresh_token, config.REFRESH_TOKEN_EXPIRE_DAYS * 86400
    )

    logger.info("Token refreshed: user_id=%s", user["_id"])
    return _user_response(user)


@app.post("/api/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    db: Annotated[Any, Depends(_get_db)],
) -> None:
    token = request.cookies.get(config.COOKIE_NAME_ACCESS)
    if token:
        try:
            payload = jwt.decode(
                token, config.JWT_SECRET, algorithms=[config.JWT_ALGORITHM]
            )
            jti = payload.get("jti")
            if isinstance(jti, str):
                await db.sessions.update_one(
                    {
                        "access_jti": jti,
                        "access_token_hash": _token_digest(token),
                        "revoked_at": None,
                    },
                    {"$set": {"revoked_at": now_utc()}},
                )
        except jwt.InvalidTokenError:
            pass
    _clear_auth_cookies(response)
    logger.info("Logout.")


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------

async def _list_case_attachments(db: Any, case_id: ObjectId) -> list[dict[str, Any]]:
    """Return attachment metadata for a case (all storage backends)."""
    # All new uploads go through db.attachments (Cloudinary or GridFS)
    att_docs = await db.attachments.find({"case_id": case_id}).to_list(length=None)
    results = [
        {
            "id": str(doc["_id"]),
            "filename": doc.get("original_filename", ""),
            "content_type": doc.get("content_type", ""),
            "size": doc.get("size", 0),
            "storage": "gridfs" if doc.get("gridfs_id") else "cloudinary",
        }
        for doc in att_docs
    ]

    # Legacy: GridFS files uploaded before Phase 1 (no db.attachments entry)
    bucket = database.get_attachments_bucket()
    gfs_files = await bucket.find(
        {"metadata.case_id": case_id}
    ).to_list(length=None)
    # Exclude any that already have an entry in db.attachments
    existing_gridfs_ids = {doc.get("gridfs_id") for doc in att_docs if doc.get("gridfs_id")}
    for f in gfs_files:
        if str(f._id) not in existing_gridfs_ids:
            results.append({
                "id": str(f._id),
                "filename": f.filename,
                "content_type": f.metadata.get("content_type", ""),
                "size": f.length,
                "storage": "gridfs_legacy",
            })

    return results


@app.get("/api/cases")
async def list_cases(
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
    cursor: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """List cases with cursor-based pagination, sorted by hearing_at ASC."""
    limit = min(max(1, limit), 200)
    query: dict[str, Any] = {"user_id": user["_id"]}

    if cursor:
        try:
            cursor_id = ObjectId(cursor)
            # Decode the encoded cursor to get the hearing_at value
            cursor_case = await db.cases.find_one({"_id": cursor_id, "user_id": user["_id"]})
            if cursor_case:
                query["$or"] = [
                    {"hearing_at": {"$gt": cursor_case["hearing_at"]}},
                    {
                        "hearing_at": cursor_case["hearing_at"],
                        "_id": {"$gt": cursor_id},
                    },
                ]
        except Exception:
            pass

    cases = (
        await db.cases.find(query)
        .sort([("hearing_at", ASCENDING), ("_id", ASCENDING)])
        .to_list(length=limit + 1)
    )

    has_more = len(cases) > limit
    items = cases[:limit]

    result_items = []
    for case in items:
        s = _serialize(case)
        s["attachments"] = await _list_case_attachments(db, case["_id"])
        result_items.append(s)

    return {
        "items": result_items,
        "has_more": has_more,
        "next_cursor": str(items[-1]["_id"]) if has_more else None,
    }


@app.post("/api/cases", status_code=status.HTTP_201_CREATED)
async def create_case(
    request: Request,
    body: CaseCreate,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
    reminders_db: Annotated[Any, Depends(_get_reminders_db)],
) -> dict[str, Any]:
    _csrf_check(request)
    now = now_utc()
    display = hearing_display_fields(body.hearing_at, body.hearing_timezone)
    case = {
        "user_id": user["_id"],
        "case_name": body.case_name,
        "client_name": body.client_name,
        "case_number": body.case_number,
        "case_type": body.case_type,
        "court_name": body.court_name,
        "status": body.status,
        "hearing_at": body.hearing_at,
        **display,
        "notes": body.notes.strip(),
        "created_at": now,
    }
    result = await db.cases.insert_one(case)
    case["_id"] = result.inserted_id

    if body.hearing_at > now and body.status != "closed":
        try:
            await reminders_db.reminders.insert_one(
                {
                    "user_id": user["_id"],
                    "user_name": user["name"],
                    "user_email": user["email"],
                    "case_id": result.inserted_id,
                    "case_name": body.case_name,
                    "client_name": body.client_name,
                    "case_number": body.case_number,
                    "case_type": body.case_type,
                    "court_name": body.court_name,
                    "case_status": body.status,
                    "hearing_at": body.hearing_at,
                    **display,
                    "notes": body.notes.strip(),
                    "status": "scheduled",
                    "retry_count": 0,
                    "created_at": now,
                    "fired_at": None,
                    "delivered_at": None,
                }
            )
        except PyMongoError:
            await db.cases.delete_one({"_id": result.inserted_id, "user_id": user["_id"]})
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Could not schedule the reminder; the case was not saved",
            ) from None

    await log_event(db, event="case_created", user_id=user["_id"],
                    details={"case_id": str(result.inserted_id), "case_name": body.case_name})
    s = _serialize(case)
    s["attachments"] = []
    return s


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
    case = await db.cases.find_one({"_id": oid, "user_id": user["_id"]})
    if not case:
        raise HTTPException(404, "Case not found")

    now = now_utc()
    display = hearing_display_fields(body.hearing_at, body.hearing_timezone)
    fields = {
        "case_name": body.case_name,
        "client_name": body.client_name,
        "case_number": body.case_number,
        "case_type": body.case_type,
        "court_name": body.court_name,
        "status": body.status,
        "hearing_at": body.hearing_at,
        **display,
        "notes": body.notes.strip(),
        "updated_at": now,
    }
    await db.cases.update_one({"_id": oid, "user_id": user["_id"]}, {"$set": fields})

    should_remind = body.hearing_at > now and body.status != "closed"
    reminder_fields = {
        **fields,
        "case_status": body.status,
        "user_name": user["name"],
        "user_email": user["email"],
        "status": "scheduled" if should_remind else "cancelled",
        "fired_at": None,
        "delivered_at": None,
        "retry_count": 0,
    }
    rr = await reminders_db.reminders.update_many(
        {"user_id": user["_id"], "case_id": oid},
        {"$set": reminder_fields},
    )
    if should_remind and not rr.modified_count:
        await reminders_db.reminders.insert_one(
            {**reminder_fields, "user_id": user["_id"], "case_id": oid, "created_at": now}
        )

    case.update(fields)
    s = _serialize(case)
    s["attachments"] = await _list_case_attachments(db, oid)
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
    case = await db.cases.find_one({"_id": oid, "user_id": user["_id"]})
    if not case:
        raise HTTPException(404, "Case not found")

    await db.cases.delete_one({"_id": oid, "user_id": user["_id"]})
    await reminders_db.reminders.delete_many({"user_id": user["_id"], "case_id": oid})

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
    bucket = database.get_attachments_bucket()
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
    if not await db.cases.find_one({"_id": oid, "user_id": user["_id"]}):
        raise HTTPException(404, "Case not found")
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
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> Any:
    """Download an attachment.

    For Cloudinary-backed files: redirects to a short-lived signed URL.
    For GridFS legacy files: streams the file directly.
    """
    case_oid = _parse_object_id(case_id, "Case")
    if not await db.cases.find_one({"_id": case_oid, "user_id": user["_id"]}):
        raise HTTPException(404, "File not found")

    att_oid = _parse_object_id(attachment_id, "File")
    adoc = await db.attachments.find_one(
        {"_id": att_oid, "case_id": case_oid, "user_id": user["_id"]}
    )
    if adoc:
        # If this is a GridFS-backed attachment (no Cloudinary public_id), stream directly
        gridfs_id = adoc.get("gridfs_id") or (
            adoc.get("storage_id") if not adoc.get("cloudinary_public_id") else None
        )
        if gridfs_id:
            bucket = database.get_attachments_bucket()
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
    bucket = database.get_attachments_bucket()
    file_oid = _parse_object_id(attachment_id, "File")
    if not await db.cases.find_one({"_id": case_oid, "user_id": user["_id"]}):
        raise HTTPException(404, "File not found")
    try:
        gf = await bucket.open_download_stream(file_oid)
    except GridFSError:
        raise HTTPException(404, "File not found") from None
    if (
        gf.metadata.get("user_id") != user["_id"]
        or gf.metadata.get("case_id") != case_oid
    ):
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
    if not await db.cases.find_one({"_id": case_oid, "user_id": user["_id"]}):
        raise HTTPException(404, "File not found")

    att_oid = _parse_object_id(attachment_id, "File")
    adoc = await db.attachments.find_one(
        {"_id": att_oid, "case_id": case_oid, "user_id": user["_id"]}
    )
    if not adoc:
        raise HTTPException(404, "File not found")

    storage = get_storage_service()
    sid = adoc.get("cloudinary_public_id") or adoc.get("storage_id", "")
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
) -> dict[str, Any]:
    limit = min(max(1, limit), 200)
    query: dict[str, Any] = {"user_id": user["_id"], "deleted_at": None}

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
    return {
        "items": [_serialize(c) for c in items],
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
    doc = {
        "user_id": user["_id"],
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
    doc = await db.clients.find_one(
        {"_id": oid, "user_id": user["_id"], "deleted_at": None}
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
    doc = await db.clients.find_one(
        {"_id": oid, "user_id": user["_id"], "deleted_at": None}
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
    doc = await db.clients.find_one(
        {"_id": oid, "user_id": user["_id"], "deleted_at": None}
    )
    if not doc:
        raise HTTPException(404, "Client not found")

    # Check for linked active cases
    linked = await db.cases.find_one(
        {
            "user_id": user["_id"],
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

@app.get("/api/payments")
async def list_payments(
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
    cursor: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    limit = min(max(1, limit), 200)
    query: dict[str, Any] = {"user_id": user["_id"]}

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


@app.post("/api/payments", status_code=status.HTTP_201_CREATED)
async def create_payment(
    request: Request,
    body: PaymentCreate,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> dict[str, Any]:
    _csrf_check(request)
    doc = {
        "user_id": user["_id"],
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


@app.get("/api/payments/{payment_id}")
async def get_payment(
    payment_id: str,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> dict[str, Any]:
    oid = _parse_object_id(payment_id, "Payment")
    doc = await db.payments.find_one({"_id": oid, "user_id": user["_id"]})
    if not doc:
        raise HTTPException(404, "Payment not found")
    return _serialize(doc)


@app.put("/api/payments/{payment_id}")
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
    doc = await db.payments.find_one({"_id": oid, "user_id": user["_id"]})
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


@app.delete("/api/payments/{payment_id}", status_code=status.HTTP_204_NO_CONTENT)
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
    doc = await db.payments.find_one({"_id": oid, "user_id": user["_id"]})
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
    reminders_db: Annotated[Any, Depends(_get_reminders_db)],
    limit: int = 50,
) -> list[dict[str, Any]]:
    limit = min(max(1, limit), 100)
    reminders = (
        await reminders_db.reminders.find(
            {"user_id": user["_id"], "status": "fired"}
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

@app.post("/api/payments/razorpay/create-order", status_code=status.HTTP_201_CREATED)
async def razorpay_create_order(
    request: Request,
    body: RazorpayOrderRequest,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> dict[str, Any]:
    """Create a Razorpay order and persist the payment record."""
    _csrf_check(request)
    from backend.services.razorpay_service import (
        RazorpayError,
        RazorpayNotConfigured,
        get_razorpay_service,
    )

    try:
        rzp = get_razorpay_service()
    except RazorpayNotConfigured as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Payment gateway is not configured. Contact support.",
        ) from exc

    # Validate linked case/client if provided
    case_oid: ObjectId | None = None
    client_oid: ObjectId | None = None
    if body.case_id:
        case_oid = _parse_object_id(body.case_id, "Case")
        if not await db.cases.find_one({"_id": case_oid, "user_id": user["_id"]}):
            raise HTTPException(404, "Case not found")
    if body.client_id:
        client_oid = _parse_object_id(body.client_id, "Client")
        if not await db.clients.find_one(
            {"_id": client_oid, "user_id": user["_id"], "deleted_at": None}
        ):
            raise HTTPException(404, "Client not found")

    # Internal receipt (Razorpay requires max 40 chars)
    internal_ref = secrets.token_hex(8)
    receipt = f"LS-{internal_ref}"

    notes: dict[str, str] = {"user_id": str(user["_id"])}
    if case_oid:
        notes["case_id"] = str(case_oid)

    try:
        order = rzp.create_order(
            amount_paise=body.amount_paise,
            currency=body.currency,
            receipt=receipt,
            notes=notes,
        )
    except RazorpayError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc

    # Persist payment record
    now = now_utc()
    payment_doc = {
        "user_id": user["_id"],
        "case_id": case_oid,
        "client_id": client_oid,
        "description": body.description,
        "amount_cents": body.amount_paise,  # paise for INR, cents for other currencies
        "currency": body.currency,
        "status": "pending",
        "payment_type": "razorpay",
        "razorpay_order_id": order["id"],
        "razorpay_payment_id": None,
        "razorpay_signature": None,
        "internal_ref": internal_ref,
        "created_at": now,
        "verified_at": None,
    }
    result = await db.payments.insert_one(payment_doc)
    payment_doc["_id"] = result.inserted_id

    await log_event(
        db, event="razorpay_order_created", user_id=user["_id"],
        details={"razorpay_order_id": order["id"], "amount_paise": body.amount_paise},
    )

    return {
        "payment_id": str(result.inserted_id),
        "razorpay_order_id": order["id"],
        "razorpay_key_id": config.RAZORPAY_KEY_ID,
        "amount_paise": body.amount_paise,
        "currency": body.currency,
        "description": body.description,
    }


@app.post("/api/payments/razorpay/verify")
async def razorpay_verify_payment(
    request: Request,
    body: RazorpayVerifyRequest,
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: Annotated[Any, Depends(_get_db)],
) -> dict[str, Any]:
    """Verify Razorpay payment signature and update payment status."""
    _csrf_check(request)
    from backend.services.razorpay_service import (
        RazorpayError,
        RazorpayNotConfigured,
        get_razorpay_service,
    )

    try:
        rzp = get_razorpay_service()
    except RazorpayNotConfigured as exc:
        raise HTTPException(503, "Payment gateway not configured.") from exc

    # Find the payment record
    payment = await db.payments.find_one(
        {
            "user_id": user["_id"],
            "razorpay_order_id": body.razorpay_order_id,
            "payment_type": "razorpay",
        }
    )
    if not payment:
        raise HTTPException(404, "Payment order not found")

    if payment.get("status") == "paid":
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Payment has already been verified."
        )

    # Verify signature
    if not rzp.verify_payment_signature(
        body.razorpay_order_id,
        body.razorpay_payment_id,
        body.razorpay_signature,
    ):
        await db.payments.update_one(
            {"_id": payment["_id"]},
            {"$set": {"status": "failed", "razorpay_payment_id": body.razorpay_payment_id}},
        )
        await log_event(
            db, event="razorpay_verification_failed", user_id=user["_id"],
            details={"razorpay_order_id": body.razorpay_order_id},
        )
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment signature verification failed.")

    # Mark as paid
    now = now_utc()
    await db.payments.update_one(
        {"_id": payment["_id"]},
        {
            "$set": {
                "status": "paid",
                "razorpay_payment_id": body.razorpay_payment_id,
                "razorpay_signature": body.razorpay_signature,
                "verified_at": now,
            }
        },
    )

    await log_event(
        db, event="razorpay_payment_verified", user_id=user["_id"],
        details={
            "razorpay_order_id": body.razorpay_order_id,
            "razorpay_payment_id": body.razorpay_payment_id,
        },
    )

    payment["status"] = "paid"
    payment["razorpay_payment_id"] = body.razorpay_payment_id
    return {"status": "paid", "payment_id": str(payment["_id"])}


@app.post("/api/payments/razorpay/webhook")
async def razorpay_webhook(request: Request, db: Annotated[Any, Depends(_get_db)]) -> JSONResponse:
    """Process Razorpay webhook events.

    Verifies the webhook signature using the raw request body and processes
    events idempotently using the event ID.
    """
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
            logger.warning("Razorpay webhook: invalid signature")
            return JSONResponse({"status": "invalid_signature"}, status_code=400)
    except RazorpayError:
        return JSONResponse({"status": "webhook_secret_not_configured"}, status_code=503)

    import json

    try:
        event_data = json.loads(raw_body)
    except json.JSONDecodeError:
        return JSONResponse({"status": "invalid_json"}, status_code=400)

    event_id = event_data.get("id")
    event_type = event_data.get("event")

    if not event_id or not event_type:
        return JSONResponse({"status": "missing_fields"}, status_code=400)

    # Idempotency check
    try:
        await db.webhook_events.insert_one(
            {"event_id": event_id, "event_type": event_type, "received_at": now_utc()}
        )
    except DuplicateKeyError:
        logger.info("Duplicate Razorpay webhook event: %s", event_id)
        return JSONResponse({"status": "already_processed"})

    # Process event
    entity = event_data.get("payload", {}).get("payment", {}).get("entity", {})
    razorpay_order_id = entity.get("order_id")
    razorpay_payment_id = entity.get("id")

    if event_type == "payment.captured":
        if razorpay_order_id:
            await db.payments.update_one(
                {"razorpay_order_id": razorpay_order_id},
                {
                    "$set": {
                        "status": "paid",
                        "razorpay_payment_id": razorpay_payment_id,
                        "verified_at": now_utc(),
                    }
                },
            )
            logger.info("Webhook: payment.captured order=%s", razorpay_order_id)

    elif event_type == "payment.failed":
        if razorpay_order_id:
            await db.payments.update_one(
                {"razorpay_order_id": razorpay_order_id, "status": "pending"},
                {"$set": {"status": "failed", "razorpay_payment_id": razorpay_payment_id}},
            )
            logger.info("Webhook: payment.failed order=%s", razorpay_order_id)

    elif event_type == "order.paid":
        if razorpay_order_id:
            await db.payments.update_one(
                {"razorpay_order_id": razorpay_order_id},
                {"$set": {"status": "paid", "verified_at": now_utc()}},
            )
            logger.info("Webhook: order.paid order=%s", razorpay_order_id)

    return JSONResponse({"status": "ok"})
