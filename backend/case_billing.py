from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import textwrap
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import quote

import fitz
import httpx
from bson import ObjectId
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING, DESCENDING
from pymongo.errors import DuplicateKeyError

from backend import config
from backend.subscription_access import (
    PLAN_CATALOG,
    PLAN_RANK,
    feature_is_available,
    get_plan_state,
    plan_catalog,
)

logger = logging.getLogger(__name__)

FREE_CASE_LIMIT = 5

CASE_CREATION_PRICE_RAW = os.getenv("CASE_CREATION_PRICE_PAISE", "").strip()
CASE_CREATION_CURRENCY = os.getenv("CASE_CREATION_CURRENCY", "INR").strip().upper()
CASE_CREATION_RAZORPAY_KEY_ID = (
    os.getenv("CASE_CREATION_RAZORPAY_KEY_ID", "").strip()
    or config.RAZORPAY_KEY_ID.strip()
)
CASE_CREATION_RAZORPAY_KEY_SECRET = (
    os.getenv("CASE_CREATION_RAZORPAY_KEY_SECRET", "")
    or config.RAZORPAY_KEY_SECRET
)
CASE_CREATION_RAZORPAY_WEBHOOK_SECRET = (
    os.getenv("CASE_CREATION_RAZORPAY_WEBHOOK_SECRET", "")
    or config.RAZORPAY_WEBHOOK_SECRET
)
CASE_CREATION_RAZORPAY_ENVIRONMENT = (
    os.getenv("CASE_CREATION_RAZORPAY_ENVIRONMENT", "").strip()
    or os.getenv("RAZORPAY_ENVIRONMENT", "").strip()
    or config.RAZORPAY_MODE.strip()
).lower()
CASE_CREATION_ALLOW_LIVE = os.getenv("CASE_CREATION_ALLOW_LIVE", "false").strip().lower() == "true"
MAX_CASE_PRICE_PAISE = 100_000_000_00
CASE_SUBSCRIPTION_PRICE_PAISE = 59_900
CASE_SUBSCRIPTION_PLAN_KEY = "legalsmart-unlimited-monthly-599"
CASE_SUBSCRIPTION_PLAN_ID = os.getenv("CASE_SUBSCRIPTION_PLAN_ID", "").strip()
CASE_SUBSCRIPTION_TOTAL_COUNT = 120


class CasePaymentVerification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    razorpay_order_id: str = Field(min_length=8, max_length=80)
    razorpay_payment_id: str = Field(min_length=8, max_length=80)
    razorpay_signature: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$")


class CaseSubscriptionVerification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    razorpay_subscription_id: str = Field(min_length=8, max_length=80)
    razorpay_payment_id: str = Field(min_length=8, max_length=80)
    razorpay_signature: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$")


class PlanPurchaseVerification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: str = Field(pattern=r"^(go|pro)$")
    razorpay_order_id: str = Field(min_length=8, max_length=80)
    razorpay_payment_id: str = Field(min_length=8, max_length=80)
    razorpay_signature: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$")


class PlanOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: str = Field(pattern=r"^(go|pro)$")


class BillingError(Exception):
    def __init__(self, message: str, *, uncertain: bool):
        super().__init__(message)
        self.uncertain = uncertain


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _price() -> int | None:
    if not CASE_CREATION_PRICE_RAW:
        return None
    try:
        value = int(CASE_CREATION_PRICE_RAW)
    except ValueError:
        return None
    if value < 100 or value > MAX_CASE_PRICE_PAISE:
        return None
    return value


def _platform_key_matches_environment() -> bool:
    if CASE_CREATION_RAZORPAY_ENVIRONMENT == "test":
        return CASE_CREATION_RAZORPAY_KEY_ID.startswith("rzp_test_")
    if CASE_CREATION_RAZORPAY_ENVIRONMENT == "live":
        return CASE_CREATION_ALLOW_LIVE and CASE_CREATION_RAZORPAY_KEY_ID.startswith("rzp_live_")
    return False


def _pricing_configured() -> bool:
    return _price() is not None and CASE_CREATION_CURRENCY == "INR"


def _payment_configured() -> bool:
    return bool(
        _pricing_configured()
        and CASE_CREATION_RAZORPAY_KEY_ID
        and CASE_CREATION_RAZORPAY_KEY_SECRET
        and CASE_CREATION_RAZORPAY_WEBHOOK_SECRET
        and _platform_key_matches_environment()
    )


def _subscription_payment_configured() -> bool:
    return bool(
        CASE_CREATION_RAZORPAY_KEY_ID
        and CASE_CREATION_RAZORPAY_KEY_SECRET
        and CASE_CREATION_RAZORPAY_WEBHOOK_SECRET
        and _platform_key_matches_environment()
    )


def _subscription_configuration_message() -> str:
    if not CASE_CREATION_RAZORPAY_KEY_ID or not CASE_CREATION_RAZORPAY_KEY_SECRET:
        return "Razorpay server credentials are missing. Configure RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET in backend/.env."
    if not CASE_CREATION_RAZORPAY_WEBHOOK_SECRET:
        return "Razorpay webhook verification is not configured. Set RAZORPAY_WEBHOOK_SECRET in backend/.env."
    if not _platform_key_matches_environment():
        return "The Razorpay key prefix does not match the configured test/live mode."
    return "Razorpay plan purchases are ready."


def _configuration_message() -> str:
    if not _price():
        return "Paid case creation is not configured yet. Set CASE_CREATION_PRICE_PAISE before collecting a fee."
    if CASE_CREATION_CURRENCY != "INR":
        return "Paid case creation is currently configured for INR only."
    if not CASE_CREATION_RAZORPAY_KEY_ID or not CASE_CREATION_RAZORPAY_KEY_SECRET:
        return "Razorpay credentials are not configured on the backend. Set RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET, or the CASE_CREATION_RAZORPAY_* overrides."
    if not CASE_CREATION_RAZORPAY_WEBHOOK_SECRET:
        return "The Razorpay webhook secret is not configured on the backend. Set RAZORPAY_WEBHOOK_SECRET or CASE_CREATION_RAZORPAY_WEBHOOK_SECRET."
    if not _platform_key_matches_environment():
        return "The LegalSmart platform Razorpay key does not match its configured environment or live mode has not been explicitly enabled."
    return "Paid case creation is ready."


def _subscription_signature_matches(subscription_id: str, payment_id: str, signature: str) -> bool:
    if not CASE_CREATION_RAZORPAY_KEY_SECRET:
        return False
    expected = hmac.new(
        CASE_CREATION_RAZORPAY_KEY_SECRET.encode("utf-8"),
        f"{payment_id}|{subscription_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def _provider_datetime(value: Any) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


async def _active_subscription(database: Any, user_id: ObjectId) -> dict[str, Any] | None:
    subscriptions = await database.case_subscriptions.find({
        "user_id": user_id,
        "status": {"$in": ["active", "resumed", "pending", "halted", "cancelled", "paused"]},
        "current_end": {"$gt": _now()},
    }).sort("current_end", DESCENDING).to_list(length=1)
    return subscriptions[0] if subscriptions else None


async def _ensure_subscription_plan(database: Any) -> str:
    if CASE_SUBSCRIPTION_PLAN_ID:
        plan = await _billing_provider_request(
            "GET",
            f"plans/{quote(CASE_SUBSCRIPTION_PLAN_ID, safe='')}",
        )
        item = plan.get("item") or {}
        if (
            plan.get("id") != CASE_SUBSCRIPTION_PLAN_ID
            or plan.get("period") != "monthly"
            or plan.get("interval") != 1
            or item.get("amount") != CASE_SUBSCRIPTION_PRICE_PAISE
            or item.get("currency") != "INR"
        ):
            raise HTTPException(
                status_code=503,
                detail="The configured Razorpay Plan must be ₹599 INR billed monthly.",
            )
        return CASE_SUBSCRIPTION_PLAN_ID

    plans = database.case_subscription_plans
    plan = await plans.find_one({"plan_key": CASE_SUBSCRIPTION_PLAN_KEY})
    if plan and plan.get("status") == "created":
        return plan["razorpay_plan_id"]
    if plan and plan.get("status") == "creating":
        raise HTTPException(status_code=409, detail="The monthly plan is being prepared. Retry shortly.")
    if plan and plan.get("status") == "needs_reconciliation":
        raise HTTPException(status_code=503, detail="Razorpay plan creation needs reconciliation before checkout can continue.")

    claim_id = secrets.token_urlsafe(18)
    if plan:
        claimed = await plans.update_one(
            {"_id": plan["_id"], "status": "failed"},
            {"$set": {"status": "creating", "claim_id": claim_id, "updated_at": _now()}},
        )
        if not claimed.modified_count:
            raise HTTPException(status_code=409, detail="The monthly plan is being prepared. Retry shortly.")
    else:
        try:
            await plans.insert_one({
                "plan_key": CASE_SUBSCRIPTION_PLAN_KEY,
                "status": "creating",
                "claim_id": claim_id,
                "created_at": _now(),
                "updated_at": _now(),
            })
        except DuplicateKeyError:
            raise HTTPException(status_code=409, detail="The monthly plan is being prepared. Retry shortly.") from None

    try:
        created = await _billing_provider_request("POST", "plans", {
            "period": "monthly",
            "interval": 1,
            "item": {
                "name": "LegalSmart Unlimited",
                "amount": CASE_SUBSCRIPTION_PRICE_PAISE,
                "currency": "INR",
                "description": "Unlimited case creation on LegalSmart",
            },
            "notes": {"plan_key": CASE_SUBSCRIPTION_PLAN_KEY},
        })
        plan_id = created.get("id")
        if not isinstance(plan_id, str) or not plan_id.startswith("plan_"):
            raise BillingError("Razorpay returned an invalid subscription plan", uncertain=True)
    except (BillingError, HTTPException) as error:
        uncertain = error.uncertain if isinstance(error, BillingError) else True
        await plans.update_one(
            {"plan_key": CASE_SUBSCRIPTION_PLAN_KEY, "claim_id": claim_id},
            {"$set": {
                "status": "needs_reconciliation" if uncertain else "failed",
                "updated_at": _now(),
            }},
        )
        raise HTTPException(
            status_code=502,
            detail="Razorpay could not confirm the monthly plan. Retry after checking the Razorpay account.",
        ) from None

    await plans.update_one(
        {"plan_key": CASE_SUBSCRIPTION_PLAN_KEY, "claim_id": claim_id},
        {"$set": {
            "razorpay_plan_id": plan_id,
            "amount_paise": CASE_SUBSCRIPTION_PRICE_PAISE,
            "currency": "INR",
            "status": "created",
            "updated_at": _now(),
        }},
    )
    return plan_id


def _request_fingerprint(case_data: dict[str, Any]) -> str:
    encoded = json.dumps(case_data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _scoped_key(user_id: ObjectId, idempotency_key: str) -> str:
    return hashlib.sha256(f"{user_id}:{idempotency_key}".encode("utf-8")).hexdigest()


def _validate_idempotency_key(value: str | None) -> str:
    key = (value or "").strip()
    if not key:
        # Older API clients remain usable; the React client always supplies a stable key.
        return secrets.token_urlsafe(24)
    if len(key) < 8 or len(key) > 128 or not re.fullmatch(r"[A-Za-z0-9._:-]+", key):
        raise HTTPException(status_code=400, detail="Idempotency-Key must be 8–128 letters, numbers, dots, underscores, colons, or hyphens")
    return key


async def ensure_case_billing_indexes(database: Any) -> None:
    await database.case_usage.create_index(
        [("user_id", ASCENDING)], unique=True, name="unique_case_usage_user"
    )
    await database.pending_case_requests.create_index(
        [("user_id", ASCENDING), ("idempotency_key_hash", ASCENDING)],
        unique=True,
        name="unique_pending_case_idempotency",
    )
    await database.pending_case_requests.create_index(
        [("user_id", ASCENDING), ("status", ASCENDING), ("created_at", DESCENDING)],
        name="user_pending_case_status",
    )
    await database.case_creation_usage.create_index(
        [("user_id", ASCENDING), ("idempotency_key_hash", ASCENDING)],
        unique=True,
        name="unique_case_usage_idempotency",
    )
    await database.case_creation_usage.create_index(
        [("user_id", ASCENDING), ("case_id", ASCENDING)],
        unique=True,
        name="unique_case_usage_case",
    )
    await database.case_creation_usage.create_index(
        [("user_id", ASCENDING), ("created_at", DESCENDING)],
        name="user_case_usage_history",
    )
    await database.case_payment_orders.create_index(
        [("razorpay_order_id", ASCENDING)], unique=True, sparse=True, name="unique_case_razorpay_order"
    )
    await database.case_payment_orders.create_index(
        [("user_id", ASCENDING), ("pending_case_request_id", ASCENDING), ("created_at", DESCENDING)],
        name="user_case_payment_orders",
    )
    await database.case_platform_payments.create_index(
        [("razorpay_payment_id", ASCENDING)], unique=True, sparse=True, name="unique_case_razorpay_payment"
    )
    await database.case_platform_payments.create_index(
        [("user_id", ASCENDING), ("created_at", DESCENDING)], name="user_platform_billing_history"
    )
    await database.case_platform_payments.create_index(
        [("receipt_number", ASCENDING)], unique=True, sparse=True, name="unique_case_platform_receipt"
    )
    await database.case_payment_webhook_events.create_index(
        [("event_id", ASCENDING)], unique=True, name="unique_case_payment_webhook_event"
    )
    await database.plan_purchase_orders.create_index(
        [("razorpay_order_id", ASCENDING)], unique=True, sparse=True, name="unique_plan_razorpay_order"
    )
    await database.plan_purchase_orders.create_index(
        [("user_id", ASCENDING), ("created_at", DESCENDING)], name="user_plan_purchase_orders"
    )
    await database.case_subscription_plans.create_index(
        [("plan_key", ASCENDING)], unique=True, name="unique_case_subscription_plan_key"
    )
    await database.case_subscriptions.create_index(
        [("razorpay_subscription_id", ASCENDING)], unique=True, name="unique_case_razorpay_subscription"
    )
    await database.case_subscriptions.create_index(
        [("user_id", ASCENDING), ("status", ASCENDING), ("current_end", DESCENDING)],
        name="user_case_subscriptions",
    )
    await database.cases.create_index(
        [("creation_idempotency_hash", ASCENDING)], unique=True, sparse=True, name="unique_case_creation_idempotency"
    )


async def _ensure_usage(database: Any, user_id: ObjectId) -> dict[str, Any]:
    now = _now()
    existing_cases = await database.cases.count_documents({"user_id": user_id})
    free_cases_used = min(existing_cases, FREE_CASE_LIMIT)
    initial = {
        "user_id": user_id,
        "free_case_limit": FREE_CASE_LIMIT,
        "free_cases_used": free_cases_used,
        "free_cases_reserved": 0,
        "free_cases_remaining": max(0, FREE_CASE_LIMIT - free_cases_used),
        "free_case_reservations": [],
        "paid_cases_count": 0,
        "paid_case_creation_keys": [],
        "plan": "free",
        "plan_name": "free",
        "plan_case_limit": FREE_CASE_LIMIT,
        "plan_cases_used": free_cases_used,
        "plan_cases_remaining": max(0, FREE_CASE_LIMIT - free_cases_used),
        "plan_case_reservations": [],
        "plan_status": "active" if free_cases_used < FREE_CASE_LIMIT else "exhausted",
        "created_at": now,
        "updated_at": now,
    }
    try:
        await database.case_usage.update_one(
            {"user_id": user_id},
            {"$setOnInsert": initial},
            upsert=True,
        )
    except DuplicateKeyError:
        # A concurrent first request may have won the unique user_id insert.
        pass
    usage = await database.case_usage.find_one({"user_id": user_id})
    if not usage:
        raise HTTPException(status_code=503, detail="Case usage could not be initialized")
    if "plan_name" not in usage:
        limit = int(usage.get("free_case_limit", FREE_CASE_LIMIT))
        used = int(usage.get("free_cases_used", 0))
        remaining = max(0, int(usage.get("free_cases_remaining", limit - used)))
        await database.case_usage.update_one(
            {"user_id": user_id, "plan_name": {"$exists": False}},
            {"$set": {
                "plan_name": "free",
                "plan_case_limit": limit,
                "plan_cases_used": used,
                "plan_cases_remaining": remaining,
                "plan_case_reservations": [],
                "plan_status": "active" if remaining > 0 else "exhausted",
                "updated_at": now,
            }},
        )
        usage.update({
            "plan_name": "free",
            "plan_case_limit": limit,
            "plan_cases_used": used,
            "plan_cases_remaining": remaining,
            "plan_case_reservations": [],
            "plan_status": "active" if remaining > 0 else "exhausted",
        })
    return usage


def _pending_summary(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(item["_id"]),
        "case_name": item.get("case_data", {}).get("case_name", "New case"),
        "status": item.get("status", "new"),
        "created_at": item.get("created_at"),
        "payment_id": str(item["payment_id"]) if item.get("payment_id") else None,
    }


async def _usage_response(database: Any, user: dict[str, Any], is_admin_user: Callable[..., bool]) -> dict[str, Any]:
    usage = await _ensure_usage(database, user["_id"])
    pending = await database.pending_case_requests.find({
        "user_id": user["_id"],
        "status": {"$in": ["awaiting_payment", "payment_pending", "subscription_pending", "paid_entitlement", "free_saved_pending_finalize"]},
    }).sort("created_at", DESCENDING).to_list(length=50)
    payments = await database.case_platform_payments.find({"user_id": user["_id"], "payment_status": {"$in": ["captured", "captured_unapplied"]}}).to_list(length=5000)
    is_admin = bool(is_admin_user(user))
    active_subscription = await _active_subscription(database, user["_id"])
    plan_state = await get_plan_state(database, user, is_admin)
    subscriptions = await database.case_subscriptions.find(
        {"user_id": user["_id"]}
    ).sort("created_at", DESCENDING).to_list(length=1)
    current_subscription = active_subscription or (subscriptions[0] if subscriptions else None)
    limit = int(usage.get("free_case_limit", FREE_CASE_LIMIT))
    used = int(usage.get("free_cases_used", 0))
    remaining = int(usage.get("free_cases_remaining", max(0, limit - used)))
    return {
        "free_case_limit": limit,
        "free_cases_used": used,
        "free_cases_remaining": max(0, remaining),
        "free_cases_reserved": int(usage.get("free_cases_reserved", 0)),
        "paid_cases_count": int(usage.get("paid_cases_count", 0)),
        "plan": plan_state["plan"],
        "plan_name": plan_state["plan_name"],
        "plan_status": plan_state["plan_status"],
        "case_limit": plan_state["case_limit"],
        "cases_used": plan_state["cases_used"],
        "cases_remaining": plan_state["cases_remaining"],
        "plan_case_limit": plan_state["case_limit"],
        "plan_cases_used": plan_state["cases_used"],
        "plan_cases_remaining": plan_state["cases_remaining"],
        "plan_started_at": plan_state["started_at"],
        "plan_purchase_id": plan_state["purchase_id"],
        "total_cases_created": await database.cases.count_documents({"user_id": user["_id"]}),
        "paid_features_active": plan_state["paid_features_active"],
        "feature_access": {
            feature: feature_is_available(feature, plan_state)
            for feature in (
                "payment_management",
                "legal_dictionary",
                "legal_knowledge_hub",
                "live_court_board",
                "all_laws",
            )
        },
        "plans": plan_catalog(),
        "admin_exempt": is_admin,
        "subscription": {
            "active": bool(active_subscription),
            "status": current_subscription.get("status") if current_subscription else "none",
            "current_period_start": current_subscription.get("current_start") if current_subscription else None,
            "current_period_end": current_subscription.get("current_end") if current_subscription else None,
            "cancel_at_cycle_end": bool(current_subscription.get("cancel_at_cycle_end")) if current_subscription else False,
        },
        "legacy_subscription": plan_state["legacy_subscription"],
        "plan_purchase_payment_configured": _subscription_payment_configured(),
        "plan_purchase_configuration_message": _subscription_configuration_message(),
        "subscription_price_paise": CASE_SUBSCRIPTION_PRICE_PAISE,
        "subscription_currency": "INR",
        "subscription_payment_configured": _subscription_payment_configured(),
        "subscription_configuration_message": _subscription_configuration_message(),
        "case_creation_price_paise": _price(),
        "currency": CASE_CREATION_CURRENCY,
        "pricing_configured": _pricing_configured(),
        "payment_configured": _payment_configured(),
        "configuration_message": _configuration_message(),
        "total_paid_to_legalsmart_paise": sum(int(item.get("amount_paise", 0)) for item in payments),
        "pending_case_requests": [_pending_summary(item) for item in pending],
    }


async def _get_or_create_pending_request(
    database: Any,
    user: dict[str, Any],
    body: Any,
    idempotency_key: str,
) -> dict[str, Any]:
    now = _now()
    case_data = body.model_dump(mode="json")
    fingerprint = _request_fingerprint(case_data)
    idempotency_hash = _scoped_key(user["_id"], idempotency_key)
    existing = await database.pending_case_requests.find_one({
        "user_id": user["_id"], "idempotency_key_hash": idempotency_hash,
    })
    if existing:
        if existing.get("payload_hash") != fingerprint:
            raise HTTPException(status_code=409, detail="This Idempotency-Key was already used with different case details")
        return existing
    request_doc = {
        "user_id": user["_id"],
        "idempotency_key_hash": idempotency_hash,
        "payload_hash": fingerprint,
        "case_data": case_data,
        "status": "new",
        "payment_id": None,
        "active_order_id": None,
        "order_claim_id": None,
        "created_at": now,
        "updated_at": now,
    }
    try:
        result = await database.pending_case_requests.insert_one(request_doc)
        request_doc["_id"] = result.inserted_id
        return request_doc
    except DuplicateKeyError:
        existing = await database.pending_case_requests.find_one({
            "user_id": user["_id"], "idempotency_key_hash": idempotency_hash,
        })
        if not existing:
            raise HTTPException(status_code=409, detail="Case creation request is being reconciled") from None
        if existing.get("payload_hash") != fingerprint:
            raise HTTPException(status_code=409, detail="This Idempotency-Key was already used with different case details")
        return existing


async def _insert_usage_ledger(
    database: Any,
    user_id: ObjectId,
    pending: dict[str, Any],
    case_id: ObjectId,
    usage_type: str,
    payment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ledger = {
        "user_id": user_id,
        "case_id": case_id,
        "pending_case_request_id": pending["_id"],
        "usage_type": usage_type,
        "payment_id": payment["_id"] if payment else None,
        "razorpay_order_id": payment.get("razorpay_order_id") if payment else None,
        "razorpay_payment_id": payment.get("razorpay_payment_id") if payment else None,
        "amount_paise": payment.get("amount_paise") if payment else 0,
        "currency": payment.get("currency", CASE_CREATION_CURRENCY) if payment else CASE_CREATION_CURRENCY,
        "idempotency_key_hash": pending["idempotency_key_hash"],
        "created_at": _now(),
    }
    try:
        result = await database.case_creation_usage.insert_one(ledger)
        ledger["_id"] = result.inserted_id
        return ledger
    except DuplicateKeyError:
        existing = await database.case_creation_usage.find_one({
            "user_id": user_id, "idempotency_key_hash": pending["idempotency_key_hash"],
        })
        if not existing or existing.get("case_id") != case_id:
            raise HTTPException(status_code=409, detail="Case usage is already associated with a different case") from None
        return existing


async def _release_free_reservation(database: Any, user_id: ObjectId, idempotency_hash: str) -> None:
    result = await database.case_usage.update_one(
        {"user_id": user_id, "free_case_reservations.idempotency_key_hash": idempotency_hash},
        {
            "$inc": {"free_cases_remaining": 1, "free_cases_reserved": -1},
            "$pull": {"free_case_reservations": {"idempotency_key_hash": idempotency_hash}},
            "$set": {"updated_at": _now()},
        },
    )
    if result.modified_count:
        await database.case_usage.update_one(
            {"user_id": user_id, "plan_name": "free"},
            {"$inc": {"plan_cases_remaining": 1}, "$set": {"updated_at": _now()}},
        )


async def _finalize_free_reservation(database: Any, user_id: ObjectId, pending: dict[str, Any]) -> None:
    result = await database.case_usage.update_one(
        {"user_id": user_id, "free_case_reservations.idempotency_key_hash": pending["idempotency_key_hash"]},
        {
            "$inc": {
                "free_cases_used": 1,
                "free_cases_reserved": -1,
            },
            "$pull": {"free_case_reservations": {"idempotency_key_hash": pending["idempotency_key_hash"]}},
            "$set": {"updated_at": _now()},
        },
    )
    if result.modified_count:
        await database.case_usage.update_one(
            {"user_id": user_id, "plan_name": "free"},
            {"$inc": {"plan_cases_used": 1}, "$set": {"updated_at": _now()}},
        )
        return
    ledger = await database.case_creation_usage.find_one({
        "user_id": user_id,
        "idempotency_key_hash": pending["idempotency_key_hash"],
        "usage_type": "free",
    })
    usage = await database.case_usage.find_one({"user_id": user_id})
    reservation_exists = any(
        item.get("idempotency_key_hash") == pending["idempotency_key_hash"]
        for item in usage.get("free_case_reservations", [])
    ) if usage else False
    if not ledger or reservation_exists:
        raise HTTPException(status_code=503, detail="The saved case is awaiting usage reconciliation; retry without paying again")


async def _reserve_free_slot(database: Any, usage: dict[str, Any], pending: dict[str, Any]) -> bool:
    key_hash = pending["idempotency_key_hash"]
    existing = any(item.get("idempotency_key_hash") == key_hash for item in usage.get("free_case_reservations", []))
    if existing:
        return True
    result = await database.case_usage.update_one(
        {
            "user_id": usage["user_id"],
            "plan_name": "free",
            "free_cases_remaining": {"$gt": 0},
            "free_case_reservations.idempotency_key_hash": {"$ne": key_hash},
        },
        {
            "$inc": {"free_cases_remaining": -1, "free_cases_reserved": 1},
            "$push": {"free_case_reservations": {
                "idempotency_key_hash": key_hash,
                "pending_case_request_id": pending["_id"],
                "reserved_at": _now(),
            }},
            "$set": {"updated_at": _now()},
        },
    )
    if result.modified_count:
        await database.case_usage.update_one(
            {"user_id": usage["user_id"], "plan_name": "free"},
            {"$inc": {"plan_cases_remaining": -1}, "$set": {"updated_at": _now()}},
        )
        return True
    refreshed = await database.case_usage.find_one({"user_id": usage["user_id"]})
    return bool(refreshed and any(item.get("idempotency_key_hash") == key_hash for item in refreshed.get("free_case_reservations", [])))


async def _release_plan_reservation(database: Any, user_id: ObjectId, idempotency_hash: str) -> None:
    await database.case_usage.update_one(
        {"user_id": user_id, "plan_case_reservations.idempotency_key_hash": idempotency_hash},
        {
            "$inc": {"plan_cases_remaining": 1},
            "$pull": {"plan_case_reservations": {"idempotency_key_hash": idempotency_hash}},
            "$set": {"updated_at": _now()},
        },
    )


async def _finalize_plan_reservation(
    database: Any,
    user_id: ObjectId,
    pending: dict[str, Any],
) -> None:
    key_hash = pending["idempotency_key_hash"]
    result = await database.case_usage.update_one(
        {"user_id": user_id, "plan_case_reservations.idempotency_key_hash": key_hash},
        {
            "$inc": {"plan_cases_used": 1},
            "$pull": {"plan_case_reservations": {"idempotency_key_hash": key_hash}},
            "$set": {"updated_at": _now()},
        },
    )
    if result.modified_count:
        return
    ledger = await database.case_creation_usage.find_one({
        "user_id": user_id,
        "idempotency_key_hash": key_hash,
        "usage_type": {"$in": ["go_quota", "pro_quota"]},
    })
    usage = await database.case_usage.find_one({"user_id": user_id})
    reservation_exists = any(
        item.get("idempotency_key_hash") == key_hash
        for item in usage.get("plan_case_reservations", [])
    ) if usage else False
    if not ledger or reservation_exists:
        raise HTTPException(status_code=503, detail="The saved case is awaiting usage reconciliation; retry without paying again")


async def _reserve_plan_slot(database: Any, usage: dict[str, Any], pending: dict[str, Any]) -> bool:
    key_hash = pending["idempotency_key_hash"]
    existing = any(
        item.get("idempotency_key_hash") == key_hash
        for item in usage.get("plan_case_reservations", [])
    )
    if existing:
        return True
    result = await database.case_usage.update_one(
        {
            "user_id": usage["user_id"],
            "plan_name": {"$in": ["go", "pro"]},
            "plan_cases_remaining": {"$gt": 0},
            "plan_case_reservations.idempotency_key_hash": {"$ne": key_hash},
        },
        {
            "$inc": {"plan_cases_remaining": -1},
            "$push": {"plan_case_reservations": {
                "idempotency_key_hash": key_hash,
                "pending_case_request_id": pending["_id"],
                "reserved_at": _now(),
            }},
            "$set": {"updated_at": _now()},
        },
    )
    if result.modified_count:
        return True
    refreshed = await database.case_usage.find_one({"user_id": usage["user_id"]})
    return bool(refreshed and any(
        item.get("idempotency_key_hash") == key_hash
        for item in refreshed.get("plan_case_reservations", [])
    ))


async def _case_for_pending(database: Any, user_id: ObjectId, pending: dict[str, Any]) -> dict[str, Any] | None:
    return await database.cases.find_one({"_id": pending["_id"], "user_id": user_id})


async def _complete_free_case(
    database: Any,
    reminders_database: Any,
    user: dict[str, Any],
    pending: dict[str, Any],
    create_case_record: Callable[..., Any],
    case_model: Any,
    serialize_document: Callable[..., Any],
) -> dict[str, Any]:
    try:
        body = case_model.model_validate(pending["case_data"])
        existing = await create_case_record(
            body, user, database, reminders_database,
            case_id=pending["_id"], idempotency_hash=pending["idempotency_key_hash"],
        )
        await _insert_usage_ledger(database, user["_id"], pending, pending["_id"], "free")
        await _finalize_free_reservation(database, user["_id"], pending)
        await database.pending_case_requests.update_one(
            {"_id": pending["_id"], "user_id": user["_id"]},
            {"$set": {"status": "created", "case_id": pending["_id"], "updated_at": _now()}},
        )
        return serialize_document(existing)
    except Exception as error:
        current_case = await _case_for_pending(database, user["_id"], pending)
        if not current_case:
            await _release_free_reservation(database, user["_id"], pending["idempotency_key_hash"])
            await database.pending_case_requests.update_one(
                {"_id": pending["_id"], "user_id": user["_id"]},
                {"$set": {"status": "new", "updated_at": _now()}},
            )
        else:
            await database.pending_case_requests.update_one(
                {"_id": pending["_id"], "user_id": user["_id"]},
                {"$set": {"status": "free_saved_pending_finalize", "case_id": pending["_id"], "updated_at": _now()}},
            )
        if isinstance(error, HTTPException):
            raise
        logger.error("Free case creation needs reconciliation exception_type=%s", type(error).__name__)
        raise HTTPException(status_code=503, detail="The case save is being reconciled. Retry with the same Idempotency-Key; no fee was charged.") from None


async def _complete_plan_case(
    database: Any,
    reminders_database: Any,
    user: dict[str, Any],
    pending: dict[str, Any],
    create_case_record: Callable[..., Any],
    case_model: Any,
    serialize_document: Callable[..., Any],
) -> dict[str, Any]:
    try:
        body = case_model.model_validate(pending["case_data"])
        existing = await create_case_record(
            body, user, database, reminders_database,
            case_id=pending["_id"], idempotency_hash=pending["idempotency_key_hash"],
        )
        usage = await database.case_usage.find_one({"user_id": user["_id"]})
        plan = usage.get("plan_name") if usage else None
        if plan not in {"go", "pro"}:
            raise HTTPException(status_code=409, detail="The paid case quota changed before this case was saved")
        await _insert_usage_ledger(
            database, user["_id"], pending, pending["_id"], f"{plan}_quota",
        )
        await _finalize_plan_reservation(database, user["_id"], pending)
        await database.pending_case_requests.update_one(
            {"_id": pending["_id"], "user_id": user["_id"]},
            {"$set": {"status": "created", "case_id": pending["_id"], "updated_at": _now()}},
        )
        return serialize_document(existing)
    except Exception as error:
        current_case = await _case_for_pending(database, user["_id"], pending)
        if not current_case:
            await _release_plan_reservation(database, user["_id"], pending["idempotency_key_hash"])
            await database.pending_case_requests.update_one(
                {"_id": pending["_id"], "user_id": user["_id"]},
                {"$set": {"status": "awaiting_plan", "updated_at": _now()}},
            )
        else:
            await database.pending_case_requests.update_one(
                {"_id": pending["_id"], "user_id": user["_id"]},
                {"$set": {"status": "plan_saved_pending_finalize", "case_id": pending["_id"], "updated_at": _now()}},
            )
        if isinstance(error, HTTPException):
            raise
        logger.error("Paid plan case creation needs reconciliation exception_type=%s", type(error).__name__)
        raise HTTPException(status_code=503, detail="The case save is being reconciled. Retry with the same Idempotency-Key.") from None


async def _complete_paid_case(
    database: Any,
    reminders_database: Any,
    user: dict[str, Any],
    pending: dict[str, Any],
    payment: dict[str, Any],
    create_case_record: Callable[..., Any],
    case_model: Any,
    serialize_document: Callable[..., Any],
) -> dict[str, Any]:
    body = case_model.model_validate(pending["case_data"])
    existing = await create_case_record(
        body, user, database, reminders_database,
        case_id=pending["_id"], idempotency_hash=pending["idempotency_key_hash"],
    )
    await _insert_usage_ledger(database, user["_id"], pending, pending["_id"], "paid", payment)
    await database.case_usage.update_one(
        {"user_id": user["_id"], "paid_case_creation_keys": {"$ne": pending["idempotency_key_hash"]}},
        {
            "$inc": {"paid_cases_count": 1},
            "$addToSet": {"paid_case_creation_keys": pending["idempotency_key_hash"]},
            "$set": {"plan": "pay_per_case", "updated_at": _now()},
        },
    )
    await database.pending_case_requests.update_one(
        {"_id": pending["_id"], "user_id": user["_id"]},
        {"$set": {"status": "created", "case_id": pending["_id"], "updated_at": _now()}},
    )
    return serialize_document(existing)


async def _complete_subscription_case(
    database: Any,
    reminders_database: Any,
    user: dict[str, Any],
    pending: dict[str, Any],
    subscription: dict[str, Any],
    create_case_record: Callable[..., Any],
    case_model: Any,
    serialize_document: Callable[..., Any],
) -> dict[str, Any]:
    body = case_model.model_validate(pending["case_data"])
    existing = await create_case_record(
        body, user, database, reminders_database,
        case_id=pending["_id"], idempotency_hash=pending["idempotency_key_hash"],
    )
    existing_ledger = await database.case_creation_usage.find_one({
        "user_id": user["_id"],
        "idempotency_key_hash": pending["idempotency_key_hash"],
    })
    await _insert_usage_ledger(
        database, user["_id"], pending, pending["_id"], "subscription",
    )
    if not existing_ledger:
        await database.case_usage.update_one(
            {"user_id": user["_id"], "paid_case_creation_keys": {"$ne": pending["idempotency_key_hash"]}},
            {
                "$inc": {"paid_cases_count": 1},
                "$addToSet": {"paid_case_creation_keys": pending["idempotency_key_hash"]},
                "$set": {
                    "plan": "monthly_unlimited",
                    "subscription_id": subscription["razorpay_subscription_id"],
                    "updated_at": _now(),
                },
            },
        )
    await database.pending_case_requests.update_one(
        {"_id": pending["_id"], "user_id": user["_id"]},
        {"$set": {
            "status": "created",
            "case_id": pending["_id"],
            "subscription_id": subscription["razorpay_subscription_id"],
            "updated_at": _now(),
        }},
    )
    return serialize_document(existing)


async def _billing_provider_request(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not CASE_CREATION_RAZORPAY_KEY_ID or not CASE_CREATION_RAZORPAY_KEY_SECRET:
        raise HTTPException(status_code=503, detail="The LegalSmart platform Razorpay account is not configured")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=4.0)) as client:
            response = await client.request(
                method,
                f"https://api.razorpay.com/v1/{path.lstrip('/')}",
                auth=(CASE_CREATION_RAZORPAY_KEY_ID, CASE_CREATION_RAZORPAY_KEY_SECRET),
                json=payload,
            )
        if response.status_code >= 400:
            raise BillingError("Razorpay rejected the platform payment request", uncertain=response.status_code >= 500)
        return response.json()
    except BillingError:
        raise
    except httpx.HTTPError as error:
        raise BillingError("Razorpay did not return a definitive response", uncertain=True) from error
    except ValueError as error:
        raise BillingError("Razorpay returned an unreadable response", uncertain=True) from error


def _payment_signature_matches(order_id: str, payment_id: str, signature: str) -> bool:
    if not CASE_CREATION_RAZORPAY_KEY_SECRET:
        return False
    expected = hmac.new(
        CASE_CREATION_RAZORPAY_KEY_SECRET.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def _plan_quota_after_purchase(
    usage: dict[str, Any],
    requested_plan: str,
    carry_forward_usage: bool = False,
) -> tuple[int, int, list[dict[str, Any]]]:
    case_limit = int(PLAN_CATALOG[requested_plan]["case_limit"])
    reservations = list(usage.get("plan_case_reservations", []))
    current_plan = usage.get("plan_name", "free")
    preserve_usage = (
        carry_forward_usage
        and current_plan in {"go", "pro"}
        and PLAN_RANK[requested_plan] > PLAN_RANK[current_plan]
    )
    cases_used = int(usage.get("plan_cases_used", 0)) if preserve_usage else 0
    cases_remaining = max(0, case_limit - cases_used - len(reservations))
    return cases_used, cases_remaining, reservations


def _webhook_signature_matches(raw_body: bytes, signature: str) -> bool:
    if not CASE_CREATION_RAZORPAY_WEBHOOK_SECRET or len(signature) != 64:
        return False
    expected = hmac.new(CASE_CREATION_RAZORPAY_WEBHOOK_SECRET.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _public_billing_payment(payment: dict[str, Any]) -> dict[str, Any]:
    private_fields = {"user_id", "pending_case_request_id", "idempotency_key_hash", "source_document_hash"}
    result = {
        key: str(value) if isinstance(value, ObjectId) else value
        for key, value in payment.items()
        if key not in private_fields and key != "_id"
    }
    result["id"] = str(payment.get("_id", ""))
    result["pending_case_request_id"] = str(payment["pending_case_request_id"]) if payment.get("pending_case_request_id") else None
    return result


async def _apply_plan_payment(
    database: Any,
    order: dict[str, Any],
    provider_payment: dict[str, Any],
    source: str,
) -> dict[str, Any]:
    payment_id = provider_payment.get("id")
    if (
        not isinstance(payment_id, str)
        or provider_payment.get("order_id") != order.get("razorpay_order_id")
        or provider_payment.get("amount") != order.get("amount_paise")
        or provider_payment.get("currency") != order.get("currency")
    ):
        raise HTTPException(status_code=400, detail="Razorpay payment does not match this plan order")

    payment_status = provider_payment.get("status", "pending")
    if payment_status != "captured":
        if payment_status in {"failed", "authorized"}:
            await database.plan_purchase_orders.update_one(
                {"_id": order["_id"], "user_id": order["user_id"]},
                {"$set": {"status": payment_status, "updated_at": _now()}},
            )
        return {
            "payment_status": payment_status,
            "plan_activated": False,
            "message": "Your plan will activate only after Razorpay confirms the captured payment.",
        }

    existing_payment = await database.case_platform_payments.find_one({
        "razorpay_payment_id": payment_id,
    })
    if existing_payment and (
        existing_payment.get("user_id") != order["user_id"]
        or existing_payment.get("razorpay_order_id") != order["razorpay_order_id"]
    ):
        raise HTTPException(status_code=409, detail="This payment is already linked to another transaction")

    now = _now()
    if not existing_payment:
        payment = {
            "user_id": order["user_id"],
            "razorpay_order_id": order["razorpay_order_id"],
            "razorpay_payment_id": payment_id,
            "purpose": f"{order['plan']}_plan_quota",
            "plan": order["plan"],
            "plan_purchase_order_id": order["_id"],
            "amount_paise": order["amount_paise"],
            "currency": order["currency"],
            "payment_status": "captured",
            "verification_source": source,
            "created_at": now,
            "verified_at": now,
            "receipt_number": f"LS-PLAN-{payment_id[-12:].upper()}",
            "updated_at": now,
        }
        try:
            await database.case_platform_payments.insert_one(payment)
        except DuplicateKeyError:
            existing_payment = await database.case_platform_payments.find_one({
                "razorpay_payment_id": payment_id,
            })
            if not existing_payment or existing_payment.get("user_id") != order["user_id"]:
                raise HTTPException(status_code=409, detail="Plan payment is being reconciled") from None

    usage = await _ensure_usage(database, order["user_id"])
    if usage.get("plan_purchase_payment_id") == payment_id:
        await database.plan_purchase_orders.update_one(
            {"_id": order["_id"], "user_id": order["user_id"]},
            {"$set": {
                "status": "captured",
                "razorpay_payment_id": payment_id,
                "verified_at": order.get("verified_at", now),
                "updated_at": now,
            }},
        )
        return {
            "payment_status": "captured",
            "plan_activated": True,
            "plan": order["plan"],
            "plan_name": PLAN_CATALOG[order["plan"]]["name"],
            "case_limit": PLAN_CATALOG[order["plan"]]["case_limit"],
            "cases_remaining": int(usage.get("plan_cases_remaining", 0)),
        }
    if order.get("status") == "captured":
        return {
            "payment_status": "captured",
            "plan_activated": False,
            "message": "This plan purchase was already applied. Your current plan has not been changed.",
        }

    cases_used, cases_remaining, reservations = _plan_quota_after_purchase(
        usage, order["plan"], bool(order.get("carry_forward_usage")),
    )
    await database.case_usage.update_one(
        {"user_id": order["user_id"]},
        {"$set": {
            "plan": order["plan"],
            "plan_name": order["plan"],
            "plan_status": "active" if cases_remaining else "exhausted",
            "plan_case_limit": int(PLAN_CATALOG[order["plan"]]["case_limit"]),
            "plan_cases_used": cases_used,
            "plan_cases_remaining": cases_remaining,
            "plan_started_at": now,
            "plan_purchase_id": order["_id"],
            "plan_purchase_payment_id": payment_id,
            "plan_case_reservations": reservations,
            "updated_at": now,
        }},
    )
    await database.plan_purchase_orders.update_one(
        {"_id": order["_id"], "user_id": order["user_id"]},
        {"$set": {
            "status": "captured",
            "razorpay_payment_id": payment_id,
            "verified_at": now,
            "updated_at": now,
        }},
    )
    return {
        "payment_status": "captured",
        "plan_activated": True,
        "plan": order["plan"],
        "plan_name": PLAN_CATALOG[order["plan"]]["name"],
        "case_limit": PLAN_CATALOG[order["plan"]]["case_limit"],
        "cases_remaining": cases_remaining,
    }


async def _record_subscription_payment(
    database: Any,
    subscription: dict[str, Any],
    provider_payment: dict[str, Any],
    source: str,
) -> dict[str, Any] | None:
    payment_id = str(provider_payment.get("id", ""))
    if not payment_id or provider_payment.get("status") != "captured":
        return None
    linked_subscription = provider_payment.get("subscription_id")
    if linked_subscription and linked_subscription != subscription["razorpay_subscription_id"]:
        raise ValueError("Razorpay payment belongs to a different subscription")
    amount = provider_payment.get("amount")
    currency = provider_payment.get("currency")
    if (
        isinstance(amount, bool)
        or not isinstance(amount, int)
        or amount != CASE_SUBSCRIPTION_PRICE_PAISE
        or currency != "INR"
    ):
        raise ValueError("Razorpay subscription payment has an invalid amount or currency")

    existing = await database.case_platform_payments.find_one({
        "razorpay_payment_id": payment_id,
    })
    if existing:
        if (
            existing.get("user_id") != subscription["user_id"]
            or existing.get("razorpay_subscription_id") != subscription["razorpay_subscription_id"]
        ):
            raise ValueError("Razorpay payment is already linked to another account")
        return existing

    now = _now()
    payment = {
        "user_id": subscription["user_id"],
        "pending_case_request_id": subscription.get("pending_case_request_id"),
        "razorpay_subscription_id": subscription["razorpay_subscription_id"],
        "razorpay_payment_id": payment_id,
        "purpose": "monthly_unlimited_subscription",
        "amount_paise": amount,
        "currency": currency,
        "payment_status": "captured",
        "verification_source": source,
        "created_at": now,
        "verified_at": now,
        "receipt_number": f"LS-SUB-{payment_id[-12:].upper()}",
        "updated_at": now,
    }
    try:
        result = await database.case_platform_payments.insert_one(payment)
        payment["_id"] = result.inserted_id
        return payment
    except DuplicateKeyError:
        existing = await database.case_platform_payments.find_one({
            "razorpay_payment_id": payment_id,
        })
        if not existing:
            raise ValueError("Razorpay subscription payment is being reconciled") from None
        if (
            existing.get("user_id") != subscription["user_id"]
            or existing.get("razorpay_subscription_id") != subscription["razorpay_subscription_id"]
        ):
            raise ValueError("Razorpay payment is already linked to another account")
        return existing


async def _apply_platform_payment(
    database: Any,
    reminders_database: Any,
    order: dict[str, Any],
    provider_payment: dict[str, Any],
    source: str,
    user_loader: Callable[[ObjectId], Any],
    case_model: Any,
    create_case_record: Callable[..., Any],
    serialize_document: Callable[..., Any],
) -> dict[str, Any]:
    payment_id = str(provider_payment.get("id", ""))
    order_id = str(provider_payment.get("order_id", ""))
    amount = provider_payment.get("amount")
    currency = provider_payment.get("currency")
    provider_status = provider_payment.get("status")
    if not payment_id or order_id != order.get("razorpay_order_id"):
        raise ValueError("Platform payment is missing its matching provider references")
    if not isinstance(amount, int) or amount != order.get("amount_paise") or currency != order.get("currency"):
        raise ValueError("Platform payment amount or currency does not match the stored order")
    if provider_status not in {"captured", "authorized", "failed"}:
        return {"payment_status": "processing", "case_created": False}

    pending = await database.pending_case_requests.find_one({
        "_id": order["pending_case_request_id"], "user_id": order["user_id"],
    })
    if not pending:
        raise ValueError("Platform payment references an unavailable pending case request")
    existing = await database.case_platform_payments.find_one({"razorpay_payment_id": payment_id})
    if existing and (existing.get("user_id") != order["user_id"] or existing.get("pending_case_request_id") != pending["_id"]):
        raise ValueError("Platform payment reference is already linked to another request")
    if not existing:
        now = _now()
        payment = {
            "user_id": order["user_id"],
            "pending_case_request_id": pending["_id"],
            "case_id": pending["_id"] if provider_status == "captured" else None,
            "razorpay_order_id": order_id,
            "razorpay_payment_id": payment_id,
            "purpose": "additional_case_creation",
            "amount_paise": amount,
            "currency": currency,
            "payment_status": provider_status,
            "verification_source": source,
            "created_at": now,
            "verified_at": now if provider_status == "captured" else None,
            "receipt_number": f"LS-CASE-{payment_id[-12:].upper()}" if provider_status == "captured" else None,
            "updated_at": now,
        }
        try:
            result = await database.case_platform_payments.insert_one(payment)
            payment["_id"] = result.inserted_id
            existing = payment
        except DuplicateKeyError:
            existing = await database.case_platform_payments.find_one({"razorpay_payment_id": payment_id})
            if not existing:
                raise ValueError("Platform payment is being reconciled") from None
    elif existing.get("payment_status") != "captured_unapplied":
        prior_status = existing.get("payment_status")
        if provider_status == "captured" and prior_status != "captured":
            await database.case_platform_payments.update_one(
                {"_id": existing["_id"]},
                {"$set": {
                    "payment_status": "captured", "verified_at": _now(), "verification_source": source,
                    "case_id": pending["_id"], "receipt_number": f"LS-CASE-{payment_id[-12:].upper()}", "updated_at": _now(),
                }},
            )
            existing.update({"payment_status": "captured", "case_id": pending["_id"], "verified_at": _now()})
        elif provider_status == "failed" and prior_status not in {"captured", "captured_unapplied", "failed"}:
            await database.case_platform_payments.update_one(
                {"_id": existing["_id"]},
                {"$set": {"payment_status": "failed", "updated_at": _now()}},
            )
            existing.update({"payment_status": "failed"})

    current_order_status = order.get("payment_status")
    if provider_status == "captured" or current_order_status not in {"captured", "captured_unapplied"}:
        await database.case_payment_orders.update_one(
            {"_id": order["_id"]},
            {"$set": {"payment_status": provider_status, "updated_at": _now()}},
        )
    if provider_status != "captured":
        if provider_status == "failed":
            await database.pending_case_requests.update_one(
                {"_id": pending["_id"], "user_id": order["user_id"], "active_order_id": order_id},
                {"$set": {"active_order_id": None, "status": "awaiting_payment", "updated_at": _now()}},
            )
        return {"payment_status": provider_status, "case_created": False}

    captured_payment = await database.case_platform_payments.find_one({"razorpay_payment_id": payment_id})
    claim = await database.pending_case_requests.update_one(
        {
            "_id": pending["_id"],
            "user_id": order["user_id"],
            "$or": [
                {"payment_id": None},
                {"payment_id": {"$exists": False}},
                {"payment_id": captured_payment["_id"]},
            ],
        },
        {"$set": {
            "payment_id": captured_payment["_id"],
            "status": "paid_entitlement",
            "active_order_id": None,
            "updated_at": _now(),
        }},
    )
    if not claim.matched_count:
        current_pending = await database.pending_case_requests.find_one({
            "_id": pending["_id"], "user_id": order["user_id"],
        })
        if current_pending and current_pending.get("payment_id") == captured_payment["_id"]:
            pending = current_pending
        else:
            await database.case_platform_payments.update_one(
                {"_id": captured_payment["_id"]},
                {"$set": {"payment_status": "captured_unapplied", "updated_at": _now()}},
            )
            return {"payment_status": "captured_unapplied", "case_created": False}
    pending["payment_id"] = captured_payment["_id"]
    pending["status"] = "paid_entitlement"
    user = await user_loader(order["user_id"])
    if not user:
        raise ValueError("The case owner is unavailable for payment fulfilment")
    try:
        case = await _complete_paid_case(
            database, reminders_database, user, pending, captured_payment,
            create_case_record, case_model, serialize_document,
        )
        return {
            "payment_status": "captured", "case_created": True, "case": case,
            "payment_id": str(captured_payment["_id"]),
        }
    except Exception as error:
        logger.error("Captured platform case payment needs case-save retry exception_type=%s", type(error).__name__)
        return {
            "payment_status": "captured", "case_created": False,
            "case_retry_required": True, "payment_id": str(captured_payment["_id"]),
        }


async def _receipt_pdf(payment: dict[str, Any]) -> bytes:
    document = fitz.open()
    page = document.new_page(width=595, height=842)
    is_subscription = payment.get("purpose") == "monthly_unlimited_subscription"
    rows = [
        "LegalSmart",
        "SUBSCRIPTION RECEIPT" if is_subscription else "PLATFORM FEE RECEIPT",
        f"Receipt: {payment.get('receipt_number', '')}",
        f"Plan: LegalSmart Unlimited - INR {CASE_SUBSCRIPTION_PRICE_PAISE / 100:.2f} per month" if is_subscription else f"Purpose: {payment.get('purpose', 'additional_case_creation')}",
        f"Subscription: {payment.get('razorpay_subscription_id', '')}" if is_subscription else f"Case request: {payment.get('pending_case_request_id', '')}",
        f"Amount: {payment.get('currency', 'INR')} {payment.get('amount_paise', 0) / 100:.2f}",
        f"Razorpay order: {payment.get('razorpay_order_id', '')}",
        f"Razorpay payment: {payment.get('razorpay_payment_id', '')}",
        f"Payment date: {payment.get('verified_at') or payment.get('created_at')}",
        "Payment is for a LegalSmart platform case-creation service.",
        "This receipt is not a tax invoice.",
    ]
    page.insert_text((48, 62), rows[0], fontsize=20, fontname="helv", color=(0.12, 0.16, 0.18))
    page.insert_text((48, 92), rows[1], fontsize=14, fontname="helv", color=(0.12, 0.16, 0.18))
    page.draw_line((48, 112), (545, 112), color=(0.7, 0.6, 0.45), width=1)
    y = 145
    for row in rows[2:]:
        for line in textwrap.wrap(row, width=84, break_long_words=True, break_on_hyphens=False) or [""]:
            if y > 800:
                page = document.new_page(width=595, height=842)
                y = 55
            page.insert_text((48, y), line, fontsize=10, fontname="helv", color=(0.12, 0.16, 0.18))
            y += 16
        y += 6
    content = document.tobytes(garbage=4, deflate=True)
    document.close()
    return content


def create_case_billing_router(
    get_database: Any,
    get_reminders_database: Any,
    current_user: Any,
    is_admin_user: Callable[..., bool],
    case_model: Any,
    create_case_record: Callable[..., Any],
    serialize_document: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(tags=["Case billing"])
    database_dependency = Depends(get_database)
    reminders_dependency = Depends(get_reminders_database)
    user_dependency = Depends(current_user)

    async def load_user(database: Any, user_id: ObjectId) -> dict[str, Any] | None:
        return await database.users.find_one({"_id": user_id})

    async def payment_required(database: Any, user: dict[str, Any], pending: dict[str, Any]) -> None:
        usage = await _ensure_usage(database, user["_id"])
        state = await get_plan_state(database, user, bool(is_admin_user(user)))
        detail = {
            "code": "CASE_PLAN_REQUIRED",
            "message": "You have used all available cases. Choose a plan to continue; this case is safely saved.",
            "pending_case_request_id": str(pending["_id"]),
            "free_case_limit": int(usage.get("free_case_limit", FREE_CASE_LIMIT)),
            "free_cases_used": int(usage.get("free_cases_used", 0)),
            "plan": state["plan"],
            "plan_name": state["plan_name"],
            "plan_status": state["plan_status"],
            "plans": plan_catalog(),
            "payment_configured": _subscription_payment_configured(),
            "configuration_message": _subscription_configuration_message(),
        }
        raise HTTPException(status_code=status.HTTP_402_PAYMENT_REQUIRED, detail=detail)

    async def create_case_flow(
        body: Any,
        user: dict[str, Any],
        database: Any,
        reminders_database: Any,
        idempotency_key: str | None,
    ) -> dict[str, Any]:
        key = _validate_idempotency_key(idempotency_key)
        pending = await _get_or_create_pending_request(database, user, body, key)
        if pending.get("status") == "created":
            case = await _case_for_pending(database, user["_id"], pending)
            if case:
                return serialize_document(case)
            raise HTTPException(status_code=503, detail="The saved case record is being reconciled")
        if pending.get("status") == "paid_entitlement":
            payment = await database.case_platform_payments.find_one({
                "_id": pending.get("payment_id"), "user_id": user["_id"], "payment_status": "captured",
            })
            if not payment:
                raise HTTPException(status_code=409, detail="Verified case payment could not be found; contact support before paying again")
            case = await _complete_paid_case(database, reminders_database, user, pending, payment, create_case_record, case_model, serialize_document)
            return case
        if pending.get("status") == "free_saved_pending_finalize":
            await _complete_free_case(database, reminders_database, user, pending, create_case_record, case_model, serialize_document)
            case = await _case_for_pending(database, user["_id"], pending)
            return serialize_document(case)
        if pending.get("status") == "plan_saved_pending_finalize":
            case = await _case_for_pending(database, user["_id"], pending)
            if not case:
                raise HTTPException(status_code=503, detail="The saved case record is being reconciled")
            return serialize_document(case)

        usage = await _ensure_usage(database, user["_id"])
        if is_admin_user(user):
            body = case_model.model_validate(pending["case_data"])
            existing = await create_case_record(body, user, database, reminders_database, case_id=pending["_id"], idempotency_hash=pending["idempotency_key_hash"])
            await _insert_usage_ledger(database, user["_id"], pending, pending["_id"], "admin_exempt")
            await database.pending_case_requests.update_one({"_id": pending["_id"]}, {"$set": {"status": "created", "case_id": pending["_id"], "updated_at": _now()}})
            return serialize_document(existing)

        subscription = await _active_subscription(database, user["_id"])
        if subscription:
            return await _complete_subscription_case(
                database, reminders_database, user, pending, subscription,
                create_case_record, case_model, serialize_document,
            )

        plan = usage.get("plan_name", "free")
        if plan in {"go", "pro"}:
            if await _reserve_plan_slot(database, usage, pending):
                await database.pending_case_requests.update_one(
                    {"_id": pending["_id"], "user_id": user["_id"]},
                    {"$set": {"status": "plan_reserved", "updated_at": _now()}},
                )
                return await _complete_plan_case(
                    database, reminders_database, user, pending,
                    create_case_record, case_model, serialize_document,
                )
            await database.pending_case_requests.update_one(
                {"_id": pending["_id"], "user_id": user["_id"]},
                {"$set": {"status": "awaiting_plan", "updated_at": _now()}},
            )
            pending["status"] = "awaiting_plan"
            await payment_required(database, user, pending)

        reserved = await _reserve_free_slot(database, usage, pending)
        if reserved:
            await database.pending_case_requests.update_one(
                {"_id": pending["_id"], "user_id": user["_id"]},
                {"$set": {"status": "free_reserved", "updated_at": _now()}},
            )
            return await _complete_free_case(database, reminders_database, user, pending, create_case_record, case_model, serialize_document)
        await database.pending_case_requests.update_one(
            {"_id": pending["_id"], "user_id": user["_id"]},
            {"$set": {"status": "awaiting_plan", "updated_at": _now()}},
        )
        pending["status"] = "awaiting_plan"
        await payment_required(database, user, pending)
        raise AssertionError("payment_required must raise")

    @router.get("/api/billing/usage")
    async def get_billing_usage(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        return await _usage_response(database, user, is_admin_user)

    @router.get("/api/billing/plans")
    async def get_plans(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        state = await get_plan_state(database, user, bool(is_admin_user(user)))
        return {
            "plans": plan_catalog(),
            "current_plan": state,
            "payment_configured": _subscription_payment_configured(),
            "configuration_message": _subscription_configuration_message(),
        }

    @router.post("/api/billing/plans/create-order")
    async def create_plan_order(
        body: PlanOrderRequest,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        if is_admin_user(user):
            raise HTTPException(status_code=409, detail="Administrators do not need a paid plan")
        if not _subscription_payment_configured():
            raise HTTPException(status_code=503, detail=_subscription_configuration_message())

        usage = await _ensure_usage(database, user["_id"])
        state = await get_plan_state(database, user, False)
        if state["plan"] == "legacy_unlimited":
            raise HTTPException(status_code=409, detail="Your legacy Unlimited access is already active")
        requested_plan = body.plan
        current_rank = {"free": 0, "go": 1, "pro": 2}.get(state["plan"], -1)
        requested_rank = {"go": 1, "pro": 2}[requested_plan]
        carry_forward_usage = bool(
            state["paid_features_active"] and requested_rank > current_rank
        )
        if state["paid_features_active"] and requested_rank <= current_rank:
            raise HTTPException(status_code=409, detail="Your current case quota is still active")

        existing_order = await database.plan_purchase_orders.find_one({
            "user_id": user["_id"],
            "status": {"$in": ["created", "authorized"]},
        })
        if existing_order:
            if existing_order.get("plan") != requested_plan:
                raise HTTPException(
                    status_code=409,
                    detail="A different plan checkout is already in progress. Complete or close it before choosing another plan.",
                )
            await database.plan_purchase_orders.update_one(
                {"_id": existing_order["_id"], "user_id": user["_id"]},
                {"$set": {"carry_forward_usage": carry_forward_usage}},
            )
            return {
                "order_id": existing_order["razorpay_order_id"],
                "key_id": CASE_CREATION_RAZORPAY_KEY_ID,
                "amount_paise": existing_order["amount_paise"],
                "currency": "INR",
                "plan": requested_plan,
                "plan_name": PLAN_CATALOG[requested_plan]["name"],
            }

        now = _now()
        receipt = f"LSP-{secrets.token_hex(14)}"
        order = {
            "user_id": user["_id"],
            "plan": requested_plan,
            "amount_paise": PLAN_CATALOG[requested_plan]["price_paise"],
            "currency": "INR",
            "receipt": receipt,
            "status": "creating",
            "carry_forward_usage": carry_forward_usage,
            "created_at": now,
            "updated_at": now,
        }
        inserted = await database.plan_purchase_orders.insert_one(order)
        order["_id"] = inserted.inserted_id
        try:
            provider_order = await _billing_provider_request("POST", "orders", {
                "amount": order["amount_paise"],
                "currency": "INR",
                "receipt": receipt,
                "notes": {
                    "purpose": "plan_quota_purchase",
                    "plan": requested_plan,
                    "user_reference": str(user["_id"]),
                },
            })
            order_id = provider_order.get("id")
            if (
                not isinstance(order_id, str)
                or not order_id.startswith("order_")
                or provider_order.get("amount") != order["amount_paise"]
                or provider_order.get("currency") != "INR"
            ):
                raise BillingError("Razorpay returned an invalid plan order", uncertain=True)
            await database.plan_purchase_orders.update_one(
                {"_id": order["_id"], "user_id": user["_id"]},
                {"$set": {
                    "razorpay_order_id": order_id,
                    "status": "created",
                    "updated_at": _now(),
                }},
            )
        except (BillingError, HTTPException) as error:
            uncertain = error.uncertain if isinstance(error, BillingError) else True
            await database.plan_purchase_orders.update_one(
                {"_id": order["_id"], "user_id": user["_id"]},
                {"$set": {
                    "status": "needs_reconciliation" if uncertain else "failed",
                    "updated_at": _now(),
                }},
            )
            logger.error("Plan order creation failed uncertain=%s exception_type=%s", uncertain, type(error).__name__)
            raise HTTPException(
                status_code=502,
                detail="Razorpay could not confirm the plan order. Check the payment status before retrying.",
            ) from None
        return {
            "order_id": order_id,
            "key_id": CASE_CREATION_RAZORPAY_KEY_ID,
            "amount_paise": order["amount_paise"],
            "currency": "INR",
            "plan": requested_plan,
            "plan_name": PLAN_CATALOG[requested_plan]["name"],
        }

    @router.post("/api/billing/plans/verify")
    async def verify_plan_payment(
        body: PlanPurchaseVerification,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        order = await database.plan_purchase_orders.find_one({
            "razorpay_order_id": body.razorpay_order_id,
            "user_id": user["_id"],
            "plan": body.plan,
        })
        if not order:
            raise HTTPException(status_code=404, detail="Plan purchase order not found")
        if not _payment_signature_matches(
            body.razorpay_order_id,
            body.razorpay_payment_id,
            body.razorpay_signature,
        ):
            raise HTTPException(status_code=400, detail="Razorpay payment signature could not be verified")
        try:
            provider_payment = await _billing_provider_request(
                "GET",
                f"payments/{quote(body.razorpay_payment_id, safe='')}",
            )
        except (BillingError, HTTPException):
            raise HTTPException(status_code=502, detail="Razorpay payment status could not be confirmed. Your plan remains unchanged.") from None
        if provider_payment.get("id") != body.razorpay_payment_id:
            raise HTTPException(status_code=400, detail="Razorpay payment does not match this plan order")
        return await _apply_plan_payment(
            database,
            order,
            provider_payment,
            "checkout_signature_and_provider_api",
        )

    @router.post("/api/billing/pending-cases/{pending_case_request_id}/fulfill")
    async def fulfill_case_after_plan_purchase(
        pending_case_request_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        reminders_database: Any = reminders_dependency,
    ) -> dict[str, Any]:
        try:
            pending_id = ObjectId(pending_case_request_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="Pending case request not found") from None
        pending = await database.pending_case_requests.find_one({
            "_id": pending_id,
            "user_id": user["_id"],
        })
        if not pending:
            raise HTTPException(status_code=404, detail="Pending case request not found")
        if pending.get("status") == "created":
            case = await _case_for_pending(database, user["_id"], pending)
            if not case:
                raise HTTPException(status_code=503, detail="The saved case record is being reconciled")
            return {"case_created": True, "case": serialize_document(case)}
        usage = await _ensure_usage(database, user["_id"])
        if usage.get("plan_name") not in {"go", "pro"}:
            raise HTTPException(status_code=409, detail="An active Go or Pro case quota is required")
        if not await _reserve_plan_slot(database, usage, pending):
            raise HTTPException(status_code=402, detail="Your case quota is exhausted. Renew or upgrade your plan.")
        await database.pending_case_requests.update_one(
            {"_id": pending["_id"], "user_id": user["_id"]},
            {"$set": {"status": "plan_reserved", "updated_at": _now()}},
        )
        case = await _complete_plan_case(
            database, reminders_database, user, pending,
            create_case_record, case_model, serialize_document,
        )
        return {"case_created": True, "case": case}

    @router.get("/api/billing/pending-cases/{pending_case_request_id}")
    async def get_pending_case(
        pending_case_request_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        try:
            request_id = ObjectId(pending_case_request_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="Pending case request not found") from None
        pending = await database.pending_case_requests.find_one({"_id": request_id, "user_id": user["_id"]})
        if not pending:
            raise HTTPException(status_code=404, detail="Pending case request not found")
        return {"id": str(pending["_id"]), "case_data": pending["case_data"], "status": pending["status"], "payment_id": str(pending["payment_id"]) if pending.get("payment_id") else None}

    async def sync_case_subscription(
        subscription: dict[str, Any],
        user: dict[str, Any],
        database: Any,
        reminders_database: Any,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        remote = await _billing_provider_request(
            "GET",
            f"subscriptions/{quote(subscription['razorpay_subscription_id'], safe='')}",
        )
        if (
            remote.get("id") != subscription["razorpay_subscription_id"]
            or remote.get("plan_id") != subscription["razorpay_plan_id"]
        ):
            raise HTTPException(status_code=502, detail="Razorpay returned a different subscription or plan")
        current_start = _provider_datetime(remote.get("current_start"))
        current_end = _provider_datetime(remote.get("current_end"))
        status_value = str(remote.get("status", ""))
        await database.case_subscriptions.update_one(
            {"_id": subscription["_id"], "user_id": user["_id"]},
            {"$set": {
                "status": status_value,
                "current_start": current_start,
                "current_end": current_end,
                "paid_count": remote.get("paid_count", 0),
                "cancel_at_cycle_end": remote.get(
                    "cancel_at_cycle_end", subscription.get("cancel_at_cycle_end", False),
                ),
                "updated_at": _now(),
                "last_verified_at": _now(),
            }},
        )
        subscription.update({
            "status": status_value,
            "current_start": current_start,
            "current_end": current_end,
            "paid_count": remote.get("paid_count", 0),
        })
        has_access = bool(
            status_value in {"active", "resumed", "pending", "halted", "cancelled", "paused"}
            and current_end
            and current_end > _now()
        )
        saved_case = None
        if has_access and subscription.get("pending_case_request_id"):
            pending = await database.pending_case_requests.find_one({
                "_id": subscription["pending_case_request_id"],
                "user_id": user["_id"],
            })
            if pending:
                if pending.get("status") == "created":
                    existing = await _case_for_pending(database, user["_id"], pending)
                    if not existing:
                        raise HTTPException(status_code=503, detail="The saved case record is being reconciled")
                    saved_case = serialize_document(existing)
                else:
                    saved_case = await _complete_subscription_case(
                        database, reminders_database, user, pending, subscription,
                        create_case_record, case_model, serialize_document,
                    )
        return {
            "subscription_active": has_access,
            "subscription_status": status_value or "unknown",
            "current_period_end": current_end,
        }, saved_case

    @router.get("/api/billing/subscription/status/{pending_case_request_id}")
    async def get_case_subscription_status(
        pending_case_request_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        reminders_database: Any = reminders_dependency,
    ) -> dict[str, Any]:
        try:
            pending_id = ObjectId(pending_case_request_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="Pending case request not found") from None
        subscription = await database.case_subscriptions.find_one({
            "user_id": user["_id"],
            "pending_case_request_id": pending_id,
        })
        if not subscription:
            raise HTTPException(status_code=404, detail="LegalSmart subscription not found")
        try:
            result, saved_case = await sync_case_subscription(
                subscription, user, database, reminders_database,
            )
        except (BillingError, HTTPException):
            raise HTTPException(status_code=502, detail="Razorpay subscription status could not be refreshed") from None
        return {
            **result,
            "case_created": saved_case is not None,
            "case": saved_case,
        }

    @router.post("/api/billing/subscription/create")
    async def create_case_subscription(
        payload: dict[str, str],
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        reminders_database: Any = reminders_dependency,
    ) -> dict[str, Any]:
        try:
            pending_id = ObjectId(payload.get("pending_case_request_id", ""))
        except (TypeError, ValueError):
            raise HTTPException(status_code=404, detail="Pending case request not found") from None
        pending = await database.pending_case_requests.find_one({
            "_id": pending_id, "user_id": user["_id"],
        })
        if not pending:
            raise HTTPException(status_code=404, detail="Pending case request not found")
        if pending.get("status") == "created":
            case = await _case_for_pending(database, user["_id"], pending)
            if not case:
                raise HTTPException(status_code=503, detail="The saved case record is being reconciled")
            return {"subscription_active": True, "case_created": True, "case": serialize_document(case)}

        active_subscription = await _active_subscription(database, user["_id"])
        if active_subscription:
            case = await _complete_subscription_case(
                database, reminders_database, user, pending, active_subscription,
                create_case_record, case_model, serialize_document,
            )
            return {
                "subscription_active": True, "case_created": True,
                "case": case, "subscription_id": active_subscription["razorpay_subscription_id"],
            }
        existing_subscription = await database.case_subscriptions.find_one({
            "user_id": user["_id"],
            "pending_case_request_id": pending_id,
            "status": {"$in": ["created", "authenticated", "pending", "halted", "paused"]},
        })
        if existing_subscription:
            try:
                current, saved_case = await sync_case_subscription(
                    existing_subscription, user, database, reminders_database,
                )
            except (BillingError, HTTPException):
                raise HTTPException(status_code=502, detail="Razorpay subscription status could not be confirmed") from None
            if saved_case:
                return {
                    **current,
                    "case_created": True,
                    "case": saved_case,
                    "subscription_id": existing_subscription["razorpay_subscription_id"],
                }
            if existing_subscription.get("status") != "created":
                return {
                    **current,
                    "awaiting_confirmation": True,
                    "message": f"Razorpay subscription status is {current.get('subscription_status', 'pending')}. Premium access stays locked until an active paid period is confirmed.",
                }
            return {
                "subscription_id": existing_subscription["razorpay_subscription_id"],
                "plan_id": existing_subscription["razorpay_plan_id"],
                "key_id": CASE_CREATION_RAZORPAY_KEY_ID,
                "price_paise": CASE_SUBSCRIPTION_PRICE_PAISE,
                "currency": "INR",
                "subscription_status": existing_subscription["status"],
            }

        raise HTTPException(
            status_code=410,
            detail="New monthly Unlimited subscriptions are no longer sold. Choose a Go or Pro case quota instead.",
        )

    @router.post("/api/billing/subscription/verify")
    async def verify_case_subscription(
        body: CaseSubscriptionVerification,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        reminders_database: Any = reminders_dependency,
    ) -> dict[str, Any]:
        subscription = await database.case_subscriptions.find_one({
            "razorpay_subscription_id": body.razorpay_subscription_id,
            "user_id": user["_id"],
        })
        if not subscription:
            raise HTTPException(status_code=404, detail="LegalSmart subscription not found")
        if not _subscription_signature_matches(
            body.razorpay_subscription_id,
            body.razorpay_payment_id,
            body.razorpay_signature,
        ):
            raise HTTPException(status_code=400, detail="Razorpay subscription signature could not be verified")
        try:
            remote_subscription = await _billing_provider_request(
                "GET",
                f"subscriptions/{quote(body.razorpay_subscription_id, safe='')}",
            )
            provider_payment = await _billing_provider_request(
                "GET",
                f"payments/{quote(body.razorpay_payment_id, safe='')}",
            )
        except (BillingError, HTTPException):
            raise HTTPException(status_code=502, detail="Razorpay subscription status could not be confirmed. Premium access remains locked.") from None

        if (
            remote_subscription.get("id") != body.razorpay_subscription_id
            or remote_subscription.get("plan_id") != subscription.get("razorpay_plan_id")
        ):
            raise HTTPException(status_code=400, detail="Razorpay returned a different subscription or plan")
        linked_subscription = provider_payment.get("subscription_id")
        if linked_subscription and linked_subscription != body.razorpay_subscription_id:
            raise HTTPException(status_code=400, detail="Razorpay payment belongs to a different subscription")
        if provider_payment.get("status") not in {"captured", "authorized"}:
            return {
                "subscription_active": False,
                "subscription_status": remote_subscription.get("status", "pending"),
                "payment_status": provider_payment.get("status", "pending"),
                "message": "Razorpay has not confirmed the subscription payment yet.",
            }

        status_value = str(remote_subscription.get("status", ""))
        current_start = _provider_datetime(remote_subscription.get("current_start"))
        current_end = _provider_datetime(remote_subscription.get("current_end"))
        await database.case_subscriptions.update_one(
            {"_id": subscription["_id"], "user_id": user["_id"]},
            {"$set": {
                "status": status_value,
                "current_start": current_start,
                "current_end": current_end,
                "paid_count": remote_subscription.get("paid_count", 0),
                "updated_at": _now(),
                "last_verified_at": _now(),
            }},
        )
        subscription.update({
            "status": status_value,
            "current_start": current_start,
            "current_end": current_end,
            "paid_count": remote_subscription.get("paid_count", 0),
        })
        payment = await _record_subscription_payment(
            database, subscription, provider_payment, "checkout_signature_and_provider_api",
        )
        is_active = bool(
            status_value in {"active", "resumed"}
            and current_end
            and current_end > _now()
        )
        if not is_active:
            return {
                "subscription_active": False,
                "subscription_status": status_value or "pending",
                "payment_status": provider_payment.get("status", "pending"),
                "message": "Your subscription is being confirmed by Razorpay. Premium access will unlock after the first monthly charge is confirmed.",
            }

        pending = await database.pending_case_requests.find_one({
            "_id": subscription["pending_case_request_id"],
            "user_id": user["_id"],
        })
        if not pending:
            raise HTTPException(status_code=409, detail="The case request could not be found; contact support before retrying payment")
        saved_case = await _complete_subscription_case(
            database, reminders_database, user, pending, subscription,
            create_case_record, case_model, serialize_document,
        )
        return {
            "subscription_active": True,
            "subscription_status": status_value,
            "case_created": True,
            "case": saved_case,
            "payment_id": str(payment["_id"]) if payment else None,
            "current_period_end": current_end,
        }

    @router.post("/api/billing/subscription/cancel")
    async def cancel_case_subscription(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        subscription = await _active_subscription(database, user["_id"])
        if not subscription:
            raise HTTPException(status_code=404, detail="No active LegalSmart subscription was found")
        if subscription.get("cancel_at_cycle_end"):
            return {
                "status": subscription.get("status"),
                "cancel_at_cycle_end": True,
                "current_period_end": subscription.get("current_end"),
            }
        try:
            remote = await _billing_provider_request(
                "POST",
                f"subscriptions/{quote(subscription['razorpay_subscription_id'], safe='')}/cancel",
                {"cancel_at_cycle_end": True},
            )
        except (BillingError, HTTPException):
            raise HTTPException(status_code=502, detail="Razorpay could not confirm the cancellation request") from None
        current_end = _provider_datetime(remote.get("current_end")) or subscription.get("current_end")
        await database.case_subscriptions.update_one(
            {"_id": subscription["_id"], "user_id": user["_id"]},
            {"$set": {
                "status": remote.get("status", subscription.get("status")),
                "cancel_at_cycle_end": True,
                "current_end": current_end,
                "updated_at": _now(),
            }},
        )
        return {
            "status": remote.get("status", subscription.get("status")),
            "cancel_at_cycle_end": True,
            "current_period_end": current_end,
        }

    async def create_case(
        body: case_model,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        reminders_database: Any = reminders_dependency,
    ) -> dict[str, Any]:
        result = await create_case_flow(body, user, database, reminders_database, idempotency_key)
        result.setdefault("attachments", [])
        return result

    create_case.__annotations__["body"] = case_model
    router.add_api_route("/api/cases", create_case, methods=["POST"], status_code=status.HTTP_201_CREATED)
    router.add_api_route("/api/cases/create", create_case, methods=["POST"], status_code=status.HTTP_201_CREATED)

    @router.post("/api/billing/case-payment/create-order")
    async def create_case_payment_order(
        payload: dict[str, str],
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        try:
            pending_id = ObjectId(payload.get("pending_case_request_id", ""))
        except (TypeError, ValueError):
            raise HTTPException(status_code=404, detail="Pending case request not found") from None
        pending = await database.pending_case_requests.find_one({"_id": pending_id, "user_id": user["_id"]})
        if not pending:
            raise HTTPException(status_code=404, detail="Pending case request not found")
        if pending.get("status") == "paid_entitlement":
            return {
                "case_payment_status": "captured", "case_created": False,
                "case_retry_required": True,
                "payment_id": str(pending["payment_id"]) if pending.get("payment_id") else None,
            }
        if pending.get("status") == "created":
            return {"case_payment_status": "captured", "case_created": True}
        if not pending.get("active_order_id"):
            raise HTTPException(
                status_code=410,
                detail="Pay-per-case checkout is no longer available. Choose a Go or Pro case quota instead.",
            )
        if not _payment_configured():
            raise HTTPException(status_code=503, detail=_configuration_message())
        amount = _price()
        if pending.get("active_order_id"):
            active = await database.case_payment_orders.find_one({
                "razorpay_order_id": pending["active_order_id"], "user_id": user["_id"],
            })
            if active and active.get("payment_status") in {"created", "authorized"}:
                return {
                    "order_id": active["razorpay_order_id"], "amount_paise": active["amount_paise"],
                    "currency": active["currency"], "key_id": CASE_CREATION_RAZORPAY_KEY_ID,
                    "purpose": "additional_case_creation", "environment": CASE_CREATION_RAZORPAY_ENVIRONMENT,
                }
            await database.pending_case_requests.update_one(
                {"_id": pending_id, "user_id": user["_id"], "active_order_id": pending.get("active_order_id")},
                {"$set": {"active_order_id": None, "updated_at": _now()}},
            )
            pending["active_order_id"] = None
        claim_id = secrets.token_urlsafe(18)
        claimed = await database.pending_case_requests.update_one(
            {"_id": pending_id, "user_id": user["_id"], "active_order_id": None, "order_claim_id": None},
            {"$set": {"order_claim_id": claim_id, "status": "payment_pending", "updated_at": _now()}},
        )
        if not claimed.modified_count:
            refreshed = await database.pending_case_requests.find_one({"_id": pending_id, "user_id": user["_id"]})
            if refreshed and refreshed.get("active_order_id"):
                order = await database.case_payment_orders.find_one({"razorpay_order_id": refreshed["active_order_id"], "user_id": user["_id"]})
                if order and order.get("payment_status") in {"created", "authorized"}:
                    return {
                        "order_id": order["razorpay_order_id"], "amount_paise": order["amount_paise"],
                        "currency": order["currency"], "key_id": CASE_CREATION_RAZORPAY_KEY_ID,
                        "purpose": "additional_case_creation", "environment": CASE_CREATION_RAZORPAY_ENVIRONMENT,
                    }
            raise HTTPException(status_code=409, detail="A payment order is already being prepared. Retry shortly.")

        receipt = f"LSC-{secrets.token_hex(16)}"
        now = _now()
        order_doc = {
            "user_id": user["_id"], "pending_case_request_id": pending_id,
            "receipt": receipt, "amount_paise": amount,
            "currency": CASE_CREATION_CURRENCY, "purpose": "additional_case_creation",
            "payment_status": "creating", "created_at": now, "updated_at": now,
        }
        inserted = await database.case_payment_orders.insert_one(order_doc)
        order_doc["_id"] = inserted.inserted_id
        try:
            provider_order = await _billing_provider_request("POST", "orders", {
                "amount": amount, "currency": CASE_CREATION_CURRENCY, "receipt": receipt,
                "notes": {"purpose": "additional_case_creation", "pending_case_request_id": str(pending_id), "user_reference": str(user["_id"])},
            })
            order_id = provider_order.get("id")
            if not isinstance(order_id, str) or not order_id.startswith("order_"):
                raise BillingError("Razorpay returned an invalid order reference", uncertain=True)
            await database.case_payment_orders.update_one(
                {"_id": order_doc["_id"]},
                {"$set": {"razorpay_order_id": order_id, "payment_status": "created", "updated_at": _now()}},
            )
            await database.pending_case_requests.update_one(
                {"_id": pending_id, "user_id": user["_id"], "order_claim_id": claim_id},
                {"$set": {"active_order_id": order_id, "order_claim_id": None, "status": "payment_pending", "updated_at": _now()}},
            )
        except (BillingError, HTTPException) as error:
            uncertain = error.uncertain if isinstance(error, BillingError) else True
            await database.case_payment_orders.update_one(
                {"_id": order_doc["_id"]},
                {"$set": {"payment_status": "needs_reconciliation" if uncertain else "failed", "updated_at": _now()}},
            )
            if not uncertain:
                await database.pending_case_requests.update_one(
                    {"_id": pending_id, "user_id": user["_id"], "order_claim_id": claim_id},
                    {"$set": {"order_claim_id": None, "status": "awaiting_payment", "updated_at": _now()}},
                )
            logger.error("Platform case order creation failed uncertain=%s exception_type=%s", uncertain, type(error).__name__)
            raise HTTPException(status_code=502, detail="Razorpay could not confirm the case payment order. Retry only after the order status is checked.") from None
        return {
            "order_id": order_id, "amount_paise": amount, "currency": CASE_CREATION_CURRENCY,
            "key_id": CASE_CREATION_RAZORPAY_KEY_ID, "purpose": "additional_case_creation",
            "environment": CASE_CREATION_RAZORPAY_ENVIRONMENT,
        }

    async def verify_order_payment(
        order: dict[str, Any],
        provider_payment: dict[str, Any],
        source: str,
        database: Any,
        reminders_database: Any,
    ) -> dict[str, Any]:
        return await _apply_platform_payment(
            database, reminders_database, order, provider_payment, source,
            lambda user_id: load_user(database, user_id), case_model, create_case_record, serialize_document,
        )

    @router.post("/api/billing/case-payment/verify")
    async def verify_case_payment(
        body: CasePaymentVerification,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        reminders_database: Any = reminders_dependency,
    ) -> dict[str, Any]:
        order = await database.case_payment_orders.find_one({
            "razorpay_order_id": body.razorpay_order_id, "user_id": user["_id"],
            "purpose": "additional_case_creation",
        })
        if not order:
            raise HTTPException(status_code=404, detail="Platform case payment order not found")
        if not _payment_signature_matches(body.razorpay_order_id, body.razorpay_payment_id, body.razorpay_signature):
            raise HTTPException(status_code=400, detail="Razorpay payment signature could not be verified")
        try:
            provider_payment = await _billing_provider_request("GET", f"payments/{quote(body.razorpay_payment_id, safe='')}")
        except (BillingError, HTTPException):
            raise HTTPException(status_code=502, detail="Razorpay payment status could not be confirmed. The case remains pending.") from None
        return await verify_order_payment(order, provider_payment, "checkout_signature_and_provider_api", database, reminders_database)

    @router.post("/api/billing/case-payment/fulfill")
    async def fulfill_case_payment(
        payload: dict[str, str],
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        reminders_database: Any = reminders_dependency,
    ) -> dict[str, Any]:
        try:
            pending_id = ObjectId(payload.get("pending_case_request_id", ""))
        except (TypeError, ValueError):
            raise HTTPException(status_code=404, detail="Pending case request not found") from None
        pending = await database.pending_case_requests.find_one({"_id": pending_id, "user_id": user["_id"]})
        if not pending:
            raise HTTPException(status_code=404, detail="Pending case request not found")
        payment = await database.case_platform_payments.find_one({
            "_id": pending.get("payment_id"), "user_id": user["_id"], "payment_status": "captured",
        })
        if not payment:
            raise HTTPException(status_code=409, detail="A verified payment is required before saving this case")
        try:
            saved_case = await _complete_paid_case(database, reminders_database, user, pending, payment, create_case_record, case_model, serialize_document)
        except Exception as error:
            logger.error("Paid case retry failed exception_type=%s", type(error).__name__)
            raise HTTPException(status_code=503, detail="Payment is verified. Case saving can be retried without another charge.") from None
        return {
            "case_created": True, "case": saved_case,
            "payment_id": str(payment["_id"]),
        }

    @router.get("/api/billing/history")
    async def billing_history(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> list[dict[str, Any]]:
        payments = await database.case_platform_payments.find({"user_id": user["_id"]}).sort("created_at", DESCENDING).to_list(length=1000)
        plan_orders = await database.plan_purchase_orders.find({
            "user_id": user["_id"],
            "status": {"$ne": "captured"},
        }).sort("created_at", DESCENDING).to_list(length=1000)
        payments.extend({
            "_id": order["_id"],
            "plan": order.get("plan"),
            "purpose": f"{order.get('plan', 'plan')}_plan_quota",
            "amount_paise": order.get("amount_paise", 0),
            "currency": order.get("currency", "INR"),
            "payment_status": order.get("status", "pending"),
            "created_at": order.get("created_at"),
            "verified_at": order.get("verified_at"),
        } for order in plan_orders)
        payments.sort(key=lambda item: item.get("created_at") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        return [_public_billing_payment(item) for item in payments]

    @router.get("/api/billing/history/{payment_id}/receipt")
    async def download_platform_receipt(
        payment_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> StreamingResponse:
        try:
            object_id = ObjectId(payment_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="Platform receipt not found") from None
        payment = await database.case_platform_payments.find_one({
            "_id": object_id, "user_id": user["_id"], "payment_status": "captured",
        })
        if not payment:
            raise HTTPException(status_code=404, detail="Platform receipt not found")
        content = await _receipt_pdf(payment)
        filename = f"{payment.get('receipt_number', 'LegalSmart-platform-receipt')}.pdf"
        return StreamingResponse(
            iter([content]), media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}", "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )

    @router.post("/api/billing/razorpay/webhook")
    async def platform_razorpay_webhook(
        request: Request,
        database: Any = database_dependency,
        reminders_database: Any = reminders_dependency,
    ) -> dict[str, str]:
        if not CASE_CREATION_RAZORPAY_WEBHOOK_SECRET:
            raise HTTPException(status_code=503, detail="The LegalSmart platform Razorpay webhook is not configured")
        raw_body = await request.body()
        if len(raw_body) > 2_000_000:
            raise HTTPException(status_code=413, detail="Webhook payload is too large")
        signature = request.headers.get("x-razorpay-signature", "")
        if not _webhook_signature_matches(raw_body, signature):
            raise HTTPException(status_code=400, detail="Webhook signature could not be verified")
        event_id = request.headers.get("x-razorpay-event-id", "").strip()
        if not event_id or len(event_id) > 120:
            raise HTTPException(status_code=400, detail="Webhook event reference is missing")
        try:
            event = json.loads(raw_body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="Webhook body is not valid JSON") from None
        body_hash = hashlib.sha256(raw_body).hexdigest()
        existing_event = await database.case_payment_webhook_events.find_one({"event_id": event_id})
        if existing_event:
            if existing_event.get("body_hash") != body_hash:
                raise HTTPException(status_code=400, detail="Webhook event reference was reused with different content")
            if existing_event.get("processing_status") in {"processed", "ignored"}:
                return {"status": "duplicate"}
            if existing_event.get("processing_status") == "processing":
                return {"status": "processing"}
            await database.case_payment_webhook_events.update_one(
                {"_id": existing_event["_id"], "processing_status": "failed"},
                {"$set": {"processing_status": "processing", "updated_at": _now()}},
            )
            event_record = existing_event
        else:
            event_record = {
                "event_id": event_id, "body_hash": body_hash, "event_type": event.get("event", ""),
                "processing_status": "processing", "created_at": _now(), "updated_at": _now(),
            }
            try:
                inserted = await database.case_payment_webhook_events.insert_one(event_record)
                event_record["_id"] = inserted.inserted_id
            except DuplicateKeyError:
                return {"status": "processing"}
        try:
            event_type = str(event.get("event", ""))
            payload = event.get("payload") or {}
            entity = payload.get("payment", {}).get("entity")
            subscription_entity = payload.get("subscription", {}).get("entity")
            subscription_id = (
                subscription_entity.get("id")
                if isinstance(subscription_entity, dict)
                else entity.get("subscription_id") if isinstance(entity, dict) else None
            )
            if event_type.startswith("subscription.") or subscription_id:
                subscription = await database.case_subscriptions.find_one({
                    "razorpay_subscription_id": subscription_id,
                }) if subscription_id else None
                if not subscription:
                    event_status = "ignored"
                else:
                    remote_subscription = await _billing_provider_request(
                        "GET",
                        f"subscriptions/{quote(subscription_id, safe='')}",
                    )
                    if (
                        remote_subscription.get("id") != subscription_id
                        or remote_subscription.get("plan_id") != subscription.get("razorpay_plan_id")
                    ):
                        raise ValueError("Razorpay subscription webhook references a different plan")
                    current_start = _provider_datetime(remote_subscription.get("current_start"))
                    current_end = _provider_datetime(remote_subscription.get("current_end"))
                    await database.case_subscriptions.update_one(
                        {"_id": subscription["_id"]},
                        {"$set": {
                            "status": remote_subscription.get("status", subscription.get("status")),
                            "current_start": current_start,
                            "current_end": current_end,
                            "paid_count": remote_subscription.get("paid_count", subscription.get("paid_count", 0)),
                            "cancel_at_cycle_end": remote_subscription.get(
                                "cancel_at_cycle_end", subscription.get("cancel_at_cycle_end", False),
                            ),
                            "updated_at": _now(),
                        }},
                    )
                    subscription.update({
                        "status": remote_subscription.get("status", subscription.get("status")),
                        "current_start": current_start,
                        "current_end": current_end,
                    })
                    if isinstance(entity, dict) and entity.get("id"):
                        provider_payment = await _billing_provider_request(
                            "GET",
                            f"payments/{quote(str(entity['id']), safe='')}",
                        )
                        await _record_subscription_payment(
                            database, subscription, provider_payment, "razorpay_subscription_webhook",
                        )
                    if (
                        subscription["status"] in {"active", "resumed"}
                        and current_end
                        and current_end > _now()
                        and subscription.get("pending_case_request_id")
                    ):
                        pending = await database.pending_case_requests.find_one({
                            "_id": subscription["pending_case_request_id"],
                            "user_id": subscription["user_id"],
                        })
                        account = await load_user(database, subscription["user_id"])
                        if pending and account and pending.get("status") != "created":
                            await _complete_subscription_case(
                                database, reminders_database, account, pending, subscription,
                                create_case_record, case_model, serialize_document,
                            )
                    event_status = "processed"
            elif event_type == "order.paid" and not entity:
                order_entity = payload.get("order", {}).get("entity") or {}
                if order_entity.get("id"):
                    remote = await _billing_provider_request("GET", f"orders/{quote(str(order_entity['id']), safe='')}/payments")
                    entity = next((item for item in remote.get("items", []) if item.get("status") == "captured"), None)
            if event_type in {"payment.authorized", "payment.captured", "payment.failed", "order.paid"}:
                if not entity:
                    raise ValueError("Platform payment webhook contains no payment entity")
                plan_order = await database.plan_purchase_orders.find_one({
                    "razorpay_order_id": entity.get("order_id"),
                })
                if plan_order:
                    await _apply_plan_payment(
                        database, plan_order, entity, "razorpay_webhook",
                    )
                else:
                    order = await database.case_payment_orders.find_one({
                        "razorpay_order_id": entity.get("order_id"),
                        "purpose": "additional_case_creation",
                    })
                    if not order:
                        raise ValueError("Platform payment webhook references an unknown order")
                    await verify_order_payment(order, entity, "razorpay_webhook", database, reminders_database)
                event_status = "processed"
            else:
                event_status = "ignored"
            await database.case_payment_webhook_events.update_one(
                {"_id": event_record["_id"]},
                {"$set": {"processing_status": event_status, "updated_at": _now()}},
            )
            return {"status": event_status}
        except Exception as error:
            await database.case_payment_webhook_events.update_one(
                {"_id": event_record["_id"]},
                {"$set": {"processing_status": "failed", "error_type": type(error).__name__, "updated_at": _now()}},
            )
            logger.error("Platform payment webhook failed exception_type=%s", type(error).__name__)
            raise HTTPException(status_code=500, detail="Verified platform payment event needs retry or case reconciliation") from None

    return router
