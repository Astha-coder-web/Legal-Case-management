from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import textwrap
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from urllib.parse import quote

import fitz
import httpx
from bson import ObjectId
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from backend.payment_access import get_payment_profile, payment_record_query

logger = logging.getLogger(__name__)
PAISE_PER_RUPEE = 100
MAX_AMOUNT_PAISE = 100_000_000_00
PUBLIC_LINK_DAYS = 90
RAZORPAY_KEY_ID = os.getenv("RAZORPAY_KEY_ID", "").strip()
RAZORPAY_KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET", "")
RAZORPAY_WEBHOOK_SECRET = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")
RAZORPAY_ENVIRONMENT = os.getenv("RAZORPAY_ENVIRONMENT", "test").strip().lower()
RAZORPAY_ACCOUNT_MODE = os.getenv("RAZORPAY_ACCOUNT_MODE", "multi_lawyer").strip().lower()
RAZORPAY_ROUTE_ENABLED = os.getenv("RAZORPAY_ROUTE_ENABLED", "false").strip().lower() == "true"
PUBLIC_APP_URL = os.getenv("PUBLIC_APP_URL", "http://localhost:5173").strip().rstrip("/")
RAZORPAY_MERCHANT_NAME = os.getenv("RAZORPAY_MERCHANT_NAME", "LegalSmart").strip() or "LegalSmart"


class PaymentModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InvoiceCreate(PaymentModel):
    client_id: str | None = Field(default=None, min_length=24, max_length=24)
    client_name: str = Field(default="", max_length=160)
    client_email: str = Field(default="", max_length=254)
    client_phone: str = Field(default="", max_length=40)
    case_id: str | None = Field(default=None, min_length=24, max_length=24)
    description: str = Field(min_length=1, max_length=500)
    subtotal_paise: int = Field(ge=100, le=MAX_AMOUNT_PAISE)
    tax_paise: int = Field(default=0, ge=0, le=MAX_AMOUNT_PAISE)
    tax_label: str = Field(default="", max_length=80)
    due_date: datetime | None = None

    @field_validator("description", "tax_label")
    @classmethod
    def trim_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("client_name", "client_email", "client_phone")
    @classmethod
    def trim_recipient_fields(cls, value: str) -> str:
        return value.strip()

    @field_validator("description")
    @classmethod
    def require_description(cls, value: str) -> str:
        if not value:
            raise ValueError("Enter a service description")
        return value

    @field_validator("due_date")
    @classmethod
    def require_aware_due_date(cls, value: datetime | None) -> datetime | None:
        if value is not None:
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("Due date must include a timezone")
            return value.astimezone(timezone.utc)
        return value

    @model_validator(mode="after")
    def require_recipient(self):
        if not self.client_id and not self.client_name.strip():
            raise ValueError("Choose a client or enter the recipient's name")
        if self.client_email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", self.client_email):
            raise ValueError("Enter a valid recipient email address")
        return self


class ManualPaymentCreate(PaymentModel):
    amount_paise: int = Field(ge=1, le=MAX_AMOUNT_PAISE)
    payment_method: Literal["upi_manual", "bank_transfer", "cash", "other"]
    reference: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=500)
    confirm_received: bool

    @field_validator("reference", "notes")
    @classmethod
    def trim_optional_text(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def require_confirmation(self):
        if not self.confirm_received:
            raise ValueError("Confirm that the funds have reached your account")
        return self


class LegacyRazorpayOrderCreate(PaymentModel):
    amount_paise: int = Field(gt=0, le=100_000_000)
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$")
    description: str = Field(min_length=1, max_length=160)
    case_id: str | None = None
    client_id: str | None = None

    @field_validator("description")
    @classmethod
    def trim_description(cls, value: str) -> str:
        return value.strip()


class ReceivedPaymentCreate(PaymentModel):
    payer_name: str = Field(min_length=1, max_length=160)
    description: str = Field(min_length=1, max_length=300)
    amount_paise: int = Field(ge=1, le=MAX_AMOUNT_PAISE)
    payment_method: Literal["upi_manual", "bank_transfer", "cash", "other"]
    received_at: datetime
    case_id: str | None = Field(default=None, min_length=24, max_length=24)
    reference: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=500)
    confirm_received: bool

    @field_validator("payer_name", "description", "reference", "notes")
    @classmethod
    def trim_received_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("payer_name", "description")
    @classmethod
    def require_received_text(cls, value: str) -> str:
        if not value:
            raise ValueError("Enter who paid and what the payment was for")
        return value

    @field_validator("received_at")
    @classmethod
    def normalize_received_date(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Payment date must include a timezone")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def require_receipt_confirmation(self):
        if not self.confirm_received:
            raise ValueError("Confirm that the money has reached your account")
        return self


class CheckoutVerification(PaymentModel):
    razorpay_order_id: str = Field(min_length=8, max_length=80)
    razorpay_payment_id: str = Field(min_length=8, max_length=80)
    razorpay_signature: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$")


class RefundCreate(PaymentModel):
    amount_paise: int = Field(ge=100, le=MAX_AMOUNT_PAISE)
    reason: str = Field(min_length=1, max_length=300)

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        return value.strip()


class ExpenseCreate(PaymentModel):
    description: str = Field(min_length=1, max_length=300)
    category: Literal["court_fees", "travel", "office", "research", "professional", "other"]
    amount_paise: int = Field(ge=1, le=MAX_AMOUNT_PAISE)
    expense_date: datetime
    case_id: str | None = Field(default=None, min_length=24, max_length=24)
    recipient: str = Field(default="", max_length=160)
    payment_method: Literal["upi_manual", "bank_transfer", "cash", "other"] = "other"
    reference: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=500)
    confirm_sent: bool

    @field_validator("description", "recipient", "reference", "notes")
    @classmethod
    def clean_expense_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("description")
    @classmethod
    def require_expense_description(cls, value: str) -> str:
        if not value:
            raise ValueError("Enter an expense description")
        return value

    @field_validator("expense_date")
    @classmethod
    def normalize_expense_date(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Expense date must include a timezone")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def require_completed_payment_confirmation(self):
        if not self.confirm_sent:
            raise ValueError("Confirm that this payment was already made outside LegalSmart")
        return self


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _object_id(value: str) -> ObjectId:
    try:
        return ObjectId(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=404, detail="Payment record not found") from None


def _public(document: dict[str, Any] | None) -> dict[str, Any] | None:
    if not document:
        return None
    owner_fields = {
        "user_id", "lawyer_id", "actor_id", "applied_payment_ids", "payment_link_token_hash",
        "order_claim_id", "request_key", "body_hash", "provider_event_id", "error_type",
        "idempotency_key_hash", "payload_hash",
    }
    result = {key: str(value) if isinstance(value, ObjectId) else value for key, value in document.items() if key not in owner_fields}
    result["id"] = str(document.get("_id", ""))
    return result


def _is_admin(user: dict[str, Any], is_admin_user: Any) -> bool:
    return bool(is_admin_user(user))


def checkout_available() -> bool:
    key_matches_environment = (
        RAZORPAY_KEY_ID.startswith("rzp_test_") if RAZORPAY_ENVIRONMENT == "test"
        else RAZORPAY_KEY_ID.startswith("rzp_live_") if RAZORPAY_ENVIRONMENT == "live"
        else False
    )
    return (
        RAZORPAY_ACCOUNT_MODE == "single_firm"
        and not RAZORPAY_ROUTE_ENABLED
        and RAZORPAY_ENVIRONMENT in {"test", "live"}
        and bool(RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET)
        and key_matches_environment
    )


def checkout_unavailable_reason() -> str:
    if RAZORPAY_ACCOUNT_MODE == "multi_lawyer":
        return "Online checkout is disabled for this multi-lawyer workspace until Razorpay Route is approved and configured."
    if RAZORPAY_ROUTE_ENABLED:
        return "Razorpay Route is enabled in configuration but linked-account processing is not active in this build."
    if not RAZORPAY_KEY_ID or not RAZORPAY_KEY_SECRET:
        return "Razorpay test credentials are not configured on the backend."
    if RAZORPAY_ENVIRONMENT not in {"test", "live"} or not (
        RAZORPAY_KEY_ID.startswith("rzp_test_") if RAZORPAY_ENVIRONMENT == "test"
        else RAZORPAY_KEY_ID.startswith("rzp_live_")
    ):
        return "Razorpay key prefix does not match the configured environment. Check the backend credentials and environment setting."
    return "Razorpay checkout is not available in the current configuration."


async def ensure_payment_indexes(database: Any) -> None:
    await database.invoices.create_index(
        [("lawyer_id", ASCENDING), ("created_at", DESCENDING)], name="lawyer_invoices_created"
    )
    await database.invoices.create_index(
        [("lawyer_id", ASCENDING), ("profile_id", ASCENDING), ("created_at", DESCENDING)], name="profile_invoices_created"
    )
    await database.invoices.create_index(
        [("lawyer_id", ASCENDING), ("invoice_number", ASCENDING)], unique=True, name="unique_lawyer_invoice_number"
    )
    await database.invoice_counters.create_index(
        [("lawyer_id", ASCENDING), ("year", ASCENDING)], unique=True, name="unique_lawyer_invoice_counter"
    )
    await database.payment_orders.create_index(
        [("razorpay_order_id", ASCENDING)], unique=True, sparse=True, name="unique_razorpay_order"
    )
    await database.payment_orders.create_index(
        [("invoice_id", ASCENDING), ("created_at", DESCENDING)], name="invoice_payment_orders"
    )
    await database.payments.create_index(
        [("razorpay_payment_id", ASCENDING)], unique=True, sparse=True, name="unique_razorpay_payment"
    )
    await database.payments.create_index(
        [("lawyer_id", ASCENDING), ("created_at", DESCENDING)], name="lawyer_transactions_created"
    )
    await database.payments.create_index(
        [("lawyer_id", ASCENDING), ("profile_id", ASCENDING), ("created_at", DESCENDING)], name="profile_transactions_created"
    )
    await database.payments.create_index(
        [("invoice_id", ASCENDING), ("created_at", ASCENDING)], name="invoice_transactions_created"
    )
    await database.payments.create_index(
        [("lawyer_id", ASCENDING), ("idempotency_key_hash", ASCENDING)],
        unique=True,
        partialFilterExpression={"record_type": "manual_receipt"},
        name="unique_manual_receipt_idempotency",
    )
    await database.payment_webhook_events.create_index(
        [("event_id", ASCENDING)], unique=True, name="unique_razorpay_webhook_event"
    )
    await database.payment_refunds.create_index(
        [("razorpay_refund_id", ASCENDING)], unique=True, sparse=True, name="unique_razorpay_refund"
    )
    await database.payment_refunds.create_index(
        [("request_key", ASCENDING)], unique=True, sparse=True, name="unique_local_refund_request"
    )
    await database.payment_refunds.create_index(
        [("payment_id", ASCENDING), ("created_at", DESCENDING)], name="payment_refunds_created"
    )
    await database.payment_audit.create_index(
        [("lawyer_id", ASCENDING), ("created_at", DESCENDING)], name="lawyer_payment_audit"
    )
    await database.expenses.create_index(
        [("lawyer_id", ASCENDING), ("expense_date", DESCENDING)], name="lawyer_expenses_date"
    )
    await database.expenses.create_index(
        [("lawyer_id", ASCENDING), ("profile_id", ASCENDING), ("expense_date", DESCENDING)], name="profile_expenses_date"
    )
    await database.lawyer_payment_accounts.create_index(
        [("lawyer_id", ASCENDING)], unique=True, name="unique_lawyer_payment_account"
    )


async def _record_audit(database: Any, user_id: ObjectId, event: str, entity_id: Any, details: dict[str, Any] | None = None) -> None:
    await database.payment_audit.insert_one({
        "lawyer_id": user_id,
        "actor_id": user_id,
        "event": event,
        "entity_id": str(entity_id),
        "details": details or {},
        "created_at": _now(),
    })


async def _invoice_number(database: Any, lawyer_id: ObjectId, year: int) -> str:
    counter = await database.invoice_counters.find_one_and_update(
        {"lawyer_id": lawyer_id, "year": year},
        {"$inc": {"sequence": 1}, "$setOnInsert": {"lawyer_id": lawyer_id, "year": year}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return f"LS-{year}-{counter['sequence']:05d}"


async def _invoice_owner_query(
    database: Any,
    invoice_id: ObjectId,
    user: dict[str, Any],
    admin: bool,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if admin:
        return {"_id": invoice_id}
    if profile:
        return {"$and": [{"_id": invoice_id}, await payment_record_query(database, profile, "lawyer_id")]}
    return {"_id": invoice_id, "lawyer_id": user["_id"]}


async def _get_invoice(
    database: Any,
    invoice_id: ObjectId,
    user: dict[str, Any],
    admin: bool,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    invoice = await database.invoices.find_one(await _invoice_owner_query(database, invoice_id, user, admin, profile))
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")
    return invoice


def _invoice_status(invoice: dict[str, Any], now: datetime | None = None) -> str:
    now = now or _now()
    outstanding = int(invoice.get("outstanding_amount_paise", 0))
    paid = int(invoice.get("amount_paid_paise", 0))
    if outstanding <= 0:
        return "paid"
    if paid > 0:
        return "partially_paid"
    if invoice.get("invoice_status") == "authorized":
        return "authorized"
    if invoice.get("invoice_status") == "refund_pending":
        return "refund_pending"
    if invoice.get("active_order_id"):
        return "payment_pending"
    if invoice.get("invoice_status") == "draft":
        return "draft"
    due_date = invoice.get("due_date")
    if due_date and due_date < now:
        return "overdue"
    return "invoice_sent"


async def _validate_client_and_case(
    database: Any,
    profile: dict[str, Any],
    client_id: str | None,
    client_name: str,
    case_id: str | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    client = None
    if client_id:
        client = await database.clients.find_one({
            "_id": _object_id(client_id), "profile_id": profile["_id"], "deleted_at": None,
        })
        if not client:
            raise HTTPException(status_code=404, detail="Client not found")
    recipient_name = str(client.get("name") if client else client_name).strip()
    if not recipient_name:
        raise HTTPException(status_code=422, detail="Enter the recipient's name")
    case = None
    if case_id:
        case = await database.cases.find_one({"_id": _object_id(case_id), "profile_id": profile["_id"]})
        if not case or case.get("client_name") != recipient_name:
            raise HTTPException(status_code=404, detail="Case not found for this client")
    return client, case, recipient_name


async def _lawyer_snapshot(database: Any, owner_id: ObjectId) -> str:
    preferences = await database.user_preferences.find_one({"user_id": owner_id}) or {}
    firm_name = preferences.get("profile_preferences", {}).get("firm_name", "").strip()
    owner = await database.users.find_one({"_id": owner_id}) or {}
    return firm_name or str(owner.get("name", "Legal services provider"))


def _client_visible_invoice(invoice: dict[str, Any], gateway_available: bool) -> dict[str, Any]:
    return {
        "invoice_number": invoice["invoice_number"],
        "lawyer_name": invoice.get("lawyer_name", "Legal services provider"),
        "client_name": invoice.get("client_name", "Client"),
        "case_name": invoice.get("case_name", ""),
        "case_number": invoice.get("case_number", ""),
        "description": invoice["description"],
        "subtotal_paise": invoice["subtotal_paise"],
        "tax_paise": invoice["tax_paise"],
        "tax_label": invoice.get("tax_label", ""),
        "total_amount_paise": invoice["total_amount_paise"],
        "amount_paid_paise": invoice.get("amount_paid_paise", 0),
        "outstanding_amount_paise": invoice.get("outstanding_amount_paise", 0),
        "currency": "INR",
        "due_date": invoice.get("due_date"),
        "invoice_status": _invoice_status(invoice),
        "gateway_available": gateway_available,
        "gateway_unavailable_reason": None if gateway_available else checkout_unavailable_reason(),
    }


async def _razorpay_request(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    if not checkout_available():
        raise HTTPException(status_code=503, detail=checkout_unavailable_reason())
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=4.0)) as client:
            response = await client.request(
                method,
                f"https://api.razorpay.com/v1/{path.lstrip('/')}",
                auth=(RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET),
                json=payload,
                headers=headers,
            )
        if response.is_error:
            logger.warning("Razorpay API request failed status=%s operation=%s", response.status_code, method.upper())
            raise HTTPException(status_code=502, detail="Razorpay could not complete the payment request. Try again or contact support.")
        return response.json()
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError):
        logger.warning("Razorpay API request did not complete operation=%s", method.upper())
        raise HTTPException(status_code=502, detail="Razorpay did not respond. The invoice was not marked as paid.") from None


def _provider_signature_matches(order_id: str, payment_id: str, signature: str) -> bool:
    expected = hmac.new(
        RAZORPAY_KEY_SECRET.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def _webhook_signature_matches(raw_body: bytes, signature: str) -> bool:
    if not RAZORPAY_WEBHOOK_SECRET or len(signature) != 64:
        return False
    expected = hmac.new(RAZORPAY_WEBHOOK_SECRET.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


async def _lookup_public_invoice(database: Any, token: str) -> dict[str, Any]:
    if len(token) < 40 or len(token) > 100:
        raise HTTPException(status_code=404, detail="Invoice link not found or expired")
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    invoice = await database.invoices.find_one({
        "payment_link_token_hash": token_hash,
        "payment_link_expires_at": {"$gt": _now()},
    })
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice link not found or expired")
    return invoice


def _verify_public_token(request: Request, token: str) -> None:
    supplied = request.headers.get("x-public-payment-token", "")
    origin = request.headers.get("origin", "")
    allowed_origins = {item.strip().rstrip("/") for item in os.getenv("FRONTEND_ORIGINS", "http://localhost:5173").split(",") if item.strip()}
    if not hmac.compare_digest(supplied, token) or origin.rstrip("/") not in allowed_origins:
        raise HTTPException(status_code=403, detail="The payment request could not be verified")


async def _set_invoice_status(database: Any, invoice_id: ObjectId) -> None:
    invoice = await database.invoices.find_one({"_id": invoice_id})
    if invoice:
        await database.invoices.update_one(
            {"_id": invoice_id},
            {"$set": {"invoice_status": _invoice_status(invoice), "updated_at": _now()}},
        )


async def _find_payment_order(database: Any, order_id: str) -> dict[str, Any] | None:
    return await database.payment_orders.find_one({"razorpay_order_id": order_id})


async def _apply_provider_payment(
    database: Any,
    payment_order: dict[str, Any],
    provider_payment: dict[str, Any],
    source: str,
) -> dict[str, Any]:
    payment_id = str(provider_payment.get("id", ""))
    if not payment_id:
        raise HTTPException(status_code=400, detail="Razorpay did not provide a payment reference")
    invoice_id = payment_order["invoice_id"]
    invoice = await database.invoices.find_one({"_id": invoice_id, "lawyer_id": payment_order["lawyer_id"]})
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")
    amount = provider_payment.get("amount")
    currency = provider_payment.get("currency")
    order_id = provider_payment.get("order_id")
    provider_status = provider_payment.get("status")
    if order_id != payment_order.get("razorpay_order_id"):
        raise HTTPException(status_code=400, detail="Payment does not belong to this invoice order")
    if not isinstance(amount, int) or amount <= 0 or amount != payment_order["amount_paise"] or currency != "INR":
        raise HTTPException(status_code=409, detail="The verified payment amount does not match the invoice order")
    if provider_status not in {"captured", "authorized", "failed"}:
        return {"payment_status": "processing", "invoice_status": _invoice_status(invoice)}

    captured = provider_status == "captured"
    existing = await database.payments.find_one({"razorpay_payment_id": payment_id})
    if existing and (existing.get("invoice_id") != invoice_id or existing.get("lawyer_id") != payment_order["lawyer_id"]):
        raise HTTPException(status_code=409, detail="Payment reference is already associated with another invoice")
    if existing and existing.get("payment_status") == "captured" and provider_status != "captured":
        return {"payment_status": "captured", "invoice_status": _invoice_status(invoice)}
    if not existing:
        payment_document = {
            "invoice_id": invoice_id,
            "lawyer_id": payment_order["lawyer_id"],
            "profile_id": invoice.get("profile_id"),
            "client_id": invoice.get("client_id"),
            "case_id": invoice.get("case_id"),
            "amount_paise": amount,
            "currency": currency,
            "payment_method": provider_payment.get("method", "unknown"),
            "razorpay_order_id": payment_order["razorpay_order_id"],
            "razorpay_payment_id": payment_id,
            "payment_status": provider_status,
            "verification_source": source,
            "invoice_applied": False,
            "refunded_amount_paise": 0,
            "refund_pending_paise": 0,
            "fee_amount_paise": provider_payment.get("fee") if isinstance(provider_payment.get("fee"), int) else None,
            "settlement_status": "unconfirmed",
            "settlement_id": provider_payment.get("settlement_id"),
            "captured_at": datetime.fromtimestamp(provider_payment["created_at"], timezone.utc) if captured and isinstance(provider_payment.get("created_at"), int) else (_now() if captured else None),
            "created_at": _now(),
            "updated_at": _now(),
        }
        try:
            await database.payments.insert_one(payment_document)
            existing = payment_document
        except DuplicateKeyError:
            existing = await database.payments.find_one({"razorpay_payment_id": payment_id})
            if not existing:
                raise HTTPException(status_code=409, detail="Payment is being reconciled") from None
    elif existing.get("payment_status") != "captured" and provider_status == "captured":
        await database.payments.update_one(
            {"_id": existing["_id"]},
            {"$set": {"payment_status": "captured", "captured_at": _now(), "updated_at": _now(), "verification_source": source}},
        )
        existing["payment_status"] = "captured"

    if not captured:
        await database.payment_orders.update_one(
            {"_id": payment_order["_id"]},
            {"$set": {"payment_status": provider_status, "updated_at": _now()}},
        )
        if provider_status == "authorized":
            await database.invoices.update_one(
                {"_id": invoice_id, "active_order_id": payment_order["razorpay_order_id"]},
                {"$set": {"invoice_status": "authorized", "updated_at": _now()}},
            )
        await _record_audit(database, payment_order["lawyer_id"], f"razorpay_payment_{provider_status}", payment_id, {"invoice_id": str(invoice_id)})
        return {"payment_status": provider_status, "invoice_status": _invoice_status(await database.invoices.find_one({"_id": invoice_id}))}

    invoice = await database.invoices.find_one({"_id": invoice_id})
    if not existing.get("invoice_applied"):
        if invoice.get("active_order_id") != payment_order["razorpay_order_id"] or invoice.get("outstanding_amount_paise", 0) < amount:
            await database.payments.update_one(
                {"_id": existing["_id"]},
                {"$set": {"payment_status": "captured_unapplied", "updated_at": _now()}},
            )
            await _record_audit(database, payment_order["lawyer_id"], "captured_payment_requires_reconciliation", payment_id, {"invoice_id": str(invoice_id)})
            return {"payment_status": "captured_unapplied", "invoice_status": _invoice_status(invoice)}
        apply_result = await database.invoices.update_one(
            {
                "_id": invoice_id,
                "lawyer_id": payment_order["lawyer_id"],
                "active_order_id": payment_order["razorpay_order_id"],
                "outstanding_amount_paise": {"$gte": amount},
                "applied_payment_ids": {"$ne": payment_id},
            },
            {
                "$inc": {"amount_paid_paise": amount, "outstanding_amount_paise": -amount},
                "$addToSet": {"applied_payment_ids": payment_id},
                "$set": {"active_order_id": None, "invoice_status": "paid", "updated_at": _now()},
            },
        )
        current_invoice = await database.invoices.find_one({"_id": invoice_id})
        applied_already = payment_id in current_invoice.get("applied_payment_ids", [])
        if not apply_result.modified_count and not applied_already:
            await database.payments.update_one({"_id": existing["_id"]}, {"$set": {"payment_status": "captured_unapplied", "updated_at": _now()}})
            return {"payment_status": "captured_unapplied", "invoice_status": _invoice_status(current_invoice)}
        await database.payments.update_one(
            {"_id": existing["_id"]},
            {"$set": {"invoice_applied": True, "payment_status": "captured", "updated_at": _now()}},
        )
    await database.payment_orders.update_one(
        {"_id": payment_order["_id"]},
        {"$set": {"payment_status": "captured", "updated_at": _now()}},
    )
    await _set_invoice_status(database, invoice_id)
    await _record_audit(database, payment_order["lawyer_id"], "razorpay_payment_captured", payment_id, {"invoice_id": str(invoice_id)})
    final_invoice = await database.invoices.find_one({"_id": invoice_id})
    return {"payment_status": "captured", "invoice_status": _invoice_status(final_invoice)}


async def _public_payment_order(database: Any, invoice: dict[str, Any]) -> dict[str, Any]:
    if not checkout_available():
        raise HTTPException(status_code=503, detail=checkout_unavailable_reason())
    outstanding = int(invoice.get("outstanding_amount_paise", 0))
    if outstanding < 100:
        raise HTTPException(status_code=409, detail="No payable balance remains on this invoice")
    active_id = invoice.get("active_order_id")
    if active_id:
        existing = await database.payment_orders.find_one({"razorpay_order_id": active_id, "invoice_id": invoice["_id"]})
        if existing and existing.get("payment_status") != "cancelled":
            return {
                "order_id": active_id, "amount_paise": existing["amount_paise"], "currency": "INR",
                "key_id": RAZORPAY_KEY_ID, "merchant_name": invoice.get("lawyer_name", RAZORPAY_MERCHANT_NAME),
                "invoice_number": invoice["invoice_number"], "environment": RAZORPAY_ENVIRONMENT,
            }
    claim_id = secrets.token_urlsafe(18)
    claimed = await database.invoices.update_one(
        {
            "_id": invoice["_id"],
            "outstanding_amount_paise": {"$gte": 100},
            "active_order_id": None,
            "order_claim_id": None,
        },
        {"$set": {"order_claim_id": claim_id, "updated_at": _now()}},
    )
    if not claimed.modified_count:
        refreshed = await database.invoices.find_one({"_id": invoice["_id"]})
        if refreshed and refreshed.get("active_order_id"):
            return await _public_payment_order(database, refreshed)
        raise HTTPException(status_code=409, detail="Another payment request is being prepared. Please retry shortly.")
    receipt = f"{invoice['invoice_number']}-{secrets.token_hex(6)}"
    try:
        response = await _razorpay_request("POST", "orders", {
            "amount": outstanding,
            "currency": "INR",
            "receipt": receipt,
            "notes": {"invoice_id": str(invoice["_id"]), "reference": invoice["invoice_number"]},
        })
        order_id = response.get("id")
        if not isinstance(order_id, str) or not order_id.startswith("order_"):
            raise HTTPException(status_code=502, detail="Razorpay returned an invalid order reference")
        created_at = _now()
        payment_order = {
            "invoice_id": invoice["_id"], "lawyer_id": invoice["lawyer_id"], "profile_id": invoice.get("profile_id"), "client_id": invoice.get("client_id"),
            "case_id": invoice.get("case_id"), "receipt": receipt, "razorpay_order_id": order_id,
            "amount_paise": outstanding, "currency": "INR", "payment_status": "created",
            "created_at": created_at, "updated_at": created_at,
        }
        await database.payment_orders.insert_one(payment_order)
        await database.invoices.update_one(
            {"_id": invoice["_id"], "order_claim_id": claim_id},
            {"$set": {"active_order_id": order_id, "order_claim_id": None, "invoice_status": "payment_pending", "updated_at": created_at}},
        )
        await _record_audit(database, invoice["lawyer_id"], "razorpay_order_created", invoice["_id"], {"amount_paise": outstanding})
        return {
            "order_id": order_id, "amount_paise": outstanding, "currency": "INR", "key_id": RAZORPAY_KEY_ID,
            "merchant_name": invoice.get("lawyer_name", RAZORPAY_MERCHANT_NAME), "invoice_number": invoice["invoice_number"],
            "environment": RAZORPAY_ENVIRONMENT,
        }
    except Exception:
        # The provider may have accepted the request before a timeout or local write error.
        # Keep the claim so a retry cannot create a second chargeable order blindly.
        logger.error("Razorpay order creation needs reconciliation invoice_id=%s", str(invoice["_id"]))
        raise


async def _verify_checkout(database: Any, invoice: dict[str, Any], body: CheckoutVerification) -> dict[str, Any]:
    if not checkout_available():
        raise HTTPException(status_code=503, detail=checkout_unavailable_reason())
    payment_order = await database.payment_orders.find_one({
        "invoice_id": invoice["_id"],
        "razorpay_order_id": body.razorpay_order_id,
    })
    if not payment_order:
        raise HTTPException(status_code=404, detail="Payment order not found for this invoice")
    if not _provider_signature_matches(body.razorpay_order_id, body.razorpay_payment_id, body.razorpay_signature):
        raise HTTPException(status_code=400, detail="Razorpay payment signature could not be verified")
    provider_payment = await _razorpay_request("GET", f"payments/{quote(body.razorpay_payment_id, safe='')}")
    result = await _apply_provider_payment(database, payment_order, provider_payment, "checkout_signature_and_provider_api")
    final_invoice = await database.invoices.find_one({"_id": invoice["_id"]})
    return {**result, "invoice_number": invoice["invoice_number"], "outstanding_amount_paise": final_invoice.get("outstanding_amount_paise", 0)}


async def _get_payment(
    database: Any,
    payment_id: ObjectId,
    user: dict[str, Any],
    admin: bool,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if admin:
        query = {"_id": payment_id}
    elif profile:
        query = {"$and": [{"_id": payment_id}, await payment_record_query(database, profile, "lawyer_id")]}
    else:
        query = {"_id": payment_id, "lawyer_id": user["_id"]}
    payment = await database.payments.find_one(query)
    if not payment:
        raise HTTPException(status_code=404, detail="Payment record not found")
    return payment


async def _process_refund_event(database: Any, event_id: str, refund_entity: dict[str, Any]) -> None:
    refund_id = str(refund_entity.get("id", ""))
    payment_id = str(refund_entity.get("payment_id", ""))
    amount = refund_entity.get("amount")
    state = refund_entity.get("status")
    if not refund_id or not payment_id or not isinstance(amount, int) or amount <= 0:
        raise ValueError("Incomplete verified refund event")
    payment = await database.payments.find_one({"razorpay_payment_id": payment_id})
    if not payment:
        raise ValueError("Refund references an unknown payment")
    refund = await database.payment_refunds.find_one({"razorpay_refund_id": refund_id})
    request_key = (refund_entity.get("notes") or {}).get("legalsmart_refund_request") or refund_entity.get("receipt")
    if not refund and request_key:
        refund = await database.payment_refunds.find_one({"request_key": request_key})
    is_new = refund is None
    if not refund:
        refund = {
            "payment_id": payment["_id"], "invoice_id": payment["invoice_id"], "lawyer_id": payment["lawyer_id"],
            "razorpay_refund_id": refund_id, "amount_paise": amount, "refund_status": state or "pending",
            "reason": "Refund initiated in Razorpay", "invoice_applied": False, "pending_reserved": False,
            "provider_event_id": event_id,
            "created_at": _now(), "updated_at": _now(),
        }
        try:
            result = await database.payment_refunds.insert_one(refund)
            refund["_id"] = result.inserted_id
        except DuplicateKeyError:
            refund = await database.payment_refunds.find_one({"razorpay_refund_id": refund_id})
    if not refund or refund.get("amount_paise") != amount or refund.get("payment_id") != payment["_id"]:
        raise ValueError("Refund amount or payment reference does not match the local request")
    current_status = refund.get("refund_status")
    if current_status == "processed" and state != "processed":
        state = "processed"
    elif current_status in {"failed", "rejected"} and state not in {"processed", "failed", "rejected"}:
        state = current_status
    if state:
        await database.payment_refunds.update_one(
            {"_id": refund["_id"]},
            {"$set": {"razorpay_refund_id": refund_id, "refund_status": state, "updated_at": _now(), "provider_event_id": event_id}},
        )
    if is_new and state not in {"processed", "failed", "rejected"}:
        if not refund.get("pending_reserved"):
            reserved = await database.payments.update_one(
                {
                    "_id": payment["_id"],
                    "refunded_amount_paise": {"$lte": payment.get("amount_paise", 0) - payment.get("refund_pending_paise", 0) - amount},
                    "refund_pending_paise": payment.get("refund_pending_paise", 0),
                },
                {"$inc": {"refund_pending_paise": amount}, "$set": {"updated_at": _now()}},
            )
            if not reserved.modified_count:
                raise ValueError("Refund exceeds the unrefunded captured amount")
            await database.payment_refunds.update_one(
                {"_id": refund["_id"]}, {"$set": {"pending_reserved": True, "updated_at": _now()}}
            )
            refund["pending_reserved"] = True
    if state == "processed" and not refund.get("invoice_applied"):
        pending_other = int(payment.get("refund_pending_paise", 0)) - (amount if refund.get("pending_reserved") else 0)
        if int(payment.get("refunded_amount_paise", 0)) + pending_other + amount > int(payment.get("amount_paise", 0)):
            raise ValueError("Processed refund exceeds the remaining captured amount")
        invoice_id = refund.get("invoice_id") or payment["invoice_id"]
        invoice = await database.invoices.find_one({"_id": invoice_id})
        if not invoice:
            raise ValueError("Refund invoice record is unavailable")
        invoice_result = await database.invoices.update_one(
            {"_id": invoice_id, "amount_paid_paise": {"$gte": amount}, "applied_refund_ids": {"$ne": refund_id}},
            {"$inc": {"amount_paid_paise": -amount, "outstanding_amount_paise": amount}, "$addToSet": {"applied_refund_ids": refund_id}, "$set": {"updated_at": _now()}},
        )
        latest_invoice = await database.invoices.find_one({"_id": invoice_id})
        if invoice_result.modified_count or refund_id in latest_invoice.get("applied_refund_ids", []):
            payment_result = await database.payments.update_one(
                {"_id": payment["_id"], "refund_application_ids": {"$ne": refund_id}},
                {"$inc": {"refunded_amount_paise": amount, "refund_pending_paise": -amount if refund.get("pending_reserved") else 0}, "$addToSet": {"refund_application_ids": refund_id}, "$set": {"updated_at": _now()}},
            )
            if payment_result.modified_count or refund_id in payment.get("refund_application_ids", []):
                await database.payment_refunds.update_one({"_id": refund["_id"]}, {"$set": {"invoice_applied": True, "pending_reserved": False, "updated_at": _now()}})
                await _set_invoice_status(database, invoice_id)
        else:
            raise ValueError("Processed refund requires invoice reconciliation")
    elif state in {"failed", "rejected"} and refund.get("pending_reserved"):
        await database.payments.update_one(
            {"_id": payment["_id"]}, {"$inc": {"refund_pending_paise": -amount}, "$set": {"updated_at": _now()}}
        )
        await database.payment_refunds.update_one(
            {"_id": refund["_id"]}, {"$set": {"pending_reserved": False, "updated_at": _now()}}
        )
    await database.payments.update_one(
        {"_id": payment["_id"]},
        {"$set": {"settlement_status": payment.get("settlement_status", "unconfirmed"), "updated_at": _now()}},
    )


async def _process_webhook_event(database: Any, event_id: str, event: dict[str, Any]) -> None:
    event_type = event.get("event")
    payload = event.get("payload") or {}
    if event_type in {"payment.authorized", "payment.captured", "payment.failed", "order.paid"}:
        entity = payload.get("payment", {}).get("entity")
        if not entity and event_type == "order.paid":
            order_entity = payload.get("order", {}).get("entity") or {}
            if order_entity.get("id"):
                result = await _razorpay_request("GET", f"orders/{quote(order_entity['id'], safe='')}/payments")
                items = result.get("items", [])
                entity = next((item for item in items if item.get("status") == "captured"), None)
        if not entity:
            raise ValueError("Payment webhook contains no payment entity")
        order = await _find_payment_order(database, str(entity.get("order_id", "")))
        if not order:
            raise ValueError("Payment webhook references an unknown order")
        await _apply_provider_payment(database, order, entity, "razorpay_webhook")
        return
    if event_type in {"refund.created", "refund.processed", "refund.failed", "refund.speed_changed"}:
        entity = payload.get("refund", {}).get("entity") or {}
        await _process_refund_event(database, event_id, entity)
        return
    if event_type == "payment.dispute.created":
        dispute = payload.get("dispute", {}).get("entity") or {}
        payment = await database.payments.find_one({"razorpay_payment_id": dispute.get("payment_id")})
        if payment:
            await database.payments.update_one({"_id": payment["_id"]}, {"$set": {"payment_status": "disputed", "dispute_id": dispute.get("id"), "updated_at": _now()}})
            await _record_audit(database, payment["lawyer_id"], "razorpay_payment_disputed", payment["_id"], {"dispute_id": str(dispute.get("id", ""))})
        return


def _invoice_pdf(invoice: dict[str, Any], payment: dict[str, Any] | None = None) -> bytes:
    document = fitz.open()
    page = document.new_page(width=595, height=842)
    title = "PAYMENT RECEIPT" if payment else "INVOICE / FEE STATEMENT"
    rows = [
        "LegalSmart",
        title,
        f"Invoice: {invoice.get('invoice_number', '')}",
        f"Lawyer / firm: {invoice.get('lawyer_name', 'Legal services provider')}",
        f"Client: {invoice.get('client_name', '')}",
        f"Case: {invoice.get('case_name', '')} {invoice.get('case_number', '')}".strip(),
        f"Description: {invoice.get('description', '')}",
        f"Subtotal: INR {invoice.get('subtotal_paise', 0) / PAISE_PER_RUPEE:.2f}",
        f"{invoice.get('tax_label') or 'Tax'}: INR {invoice.get('tax_paise', 0) / PAISE_PER_RUPEE:.2f}",
        f"Total: INR {invoice.get('total_amount_paise', 0) / PAISE_PER_RUPEE:.2f}",
        f"Paid: INR {invoice.get('amount_paid_paise', 0) / PAISE_PER_RUPEE:.2f}",
        f"Outstanding: INR {invoice.get('outstanding_amount_paise', 0) / PAISE_PER_RUPEE:.2f}",
    ]
    if payment:
        rows.extend([
            f"Transaction reference: {payment.get('razorpay_payment_id') or payment.get('reference') or payment.get('id', '')}",
            f"Payment method: {payment.get('payment_method', 'Manual record')}",
            f"Payment date: {payment.get('captured_at') or payment.get('created_at') or ''}",
            f"Payment status: {payment.get('payment_status') or payment.get('status', '')}",
            "This receipt records payment; it is not a tax invoice.",
        ])
    else:
        rows.extend([f"Due date: {invoice.get('due_date') or 'Not specified'}", "This fee statement is not a tax invoice."])
    page.insert_text((48, 62), rows[0], fontsize=19, fontname="helv", color=(0.12, 0.16, 0.18))
    page.insert_text((48, 88), rows[1], fontsize=14, fontname="helv", color=(0.12, 0.16, 0.18))
    page.draw_line((48, 109), (545, 109), color=(0.7, 0.6, 0.45), width=1)
    y = 132
    for row in rows[2:]:
        for line in textwrap.wrap(row, width=88, break_long_words=True, break_on_hyphens=False) or [""]:
            if y > 800:
                page = document.new_page(width=595, height=842)
                y = 55
            page.insert_text((48, y), line, fontsize=10, fontname="helv", color=(0.12, 0.16, 0.18))
            y += 15
        y += 5
    data = document.tobytes(garbage=4, deflate=True)
    document.close()
    return data


def _pdf_response(invoice: dict[str, Any], payment: dict[str, Any] | None = None) -> StreamingResponse:
    content = _invoice_pdf(invoice, payment)
    stem = payment.get("razorpay_payment_id") if payment else invoice.get("invoice_number", "invoice")
    filename = f"LegalSmart-{stem}.pdf"
    return StreamingResponse(
        iter([content]),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _webhook_event_supported(event_type: str) -> bool:
    return event_type in {
        "payment.authorized", "payment.captured", "payment.failed", "order.paid",
        "refund.created", "refund.processed", "refund.failed", "refund.speed_changed",
        "payment.dispute.created",
    }


def create_payments_router(
    get_database: Any,
    current_user: Any,
    require_admin: Any,
    is_admin_user: Any,
    require_feature: Any | None = None,
) -> APIRouter:
    router = APIRouter(tags=["Payments"])
    protected_dependencies = [Depends(require_feature("payment_management"))] if require_feature else []
    protected_router = APIRouter(tags=["Payments"], dependencies=protected_dependencies)
    database_dependency = Depends(get_database)
    user_dependency = Depends(current_user)
    admin_dependency = Depends(require_admin)

    async def profile_context(database: Any, user: dict[str, Any], *, write: bool = False):
        return await get_payment_profile(database, user, write=write)

    async def scoped_query(database: Any, user: dict[str, Any], *, write: bool = False):
        profile = await profile_context(database, user, write=write)
        return profile, await payment_record_query(database, profile, "lawyer_id")

    @protected_router.get("/api/payments/provider-status")
    async def provider_status(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        await profile_context(database, user)
        return {
            "provider": "razorpay",
            "account_mode": RAZORPAY_ACCOUNT_MODE,
            "environment": RAZORPAY_ENVIRONMENT,
            "credentials_configured": bool(RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET),
            "webhook_configured": bool(RAZORPAY_WEBHOOK_SECRET),
            "checkout_available": checkout_available(),
            "route_enabled": RAZORPAY_ROUTE_ENABLED,
            "route_implemented": False,
            "reason": None if checkout_available() else checkout_unavailable_reason(),
        }

    @protected_router.get("/api/payments/invoices")
    async def list_invoices(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> list[dict[str, Any]]:
        if _is_admin(user, is_admin_user):
            query = {}
        else:
            _, query = await scoped_query(database, user)
        invoices = await database.invoices.find(query).sort("created_at", DESCENDING).to_list(length=1000)
        result = []
        for invoice in invoices:
            invoice["invoice_status"] = _invoice_status(invoice)
            result.append(_public(invoice))
        return result

    @protected_router.post("/api/payments/invoices", status_code=status.HTTP_201_CREATED)
    async def create_invoice(
        body: InvoiceCreate,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        if body.tax_paise + body.subtotal_paise > MAX_AMOUNT_PAISE:
            raise HTTPException(status_code=422, detail="Invoice total exceeds the allowed amount")
        profile = await profile_context(database, user, write=True)
        client, case, client_name = await _validate_client_and_case(
            database, profile, body.client_id, body.client_name, body.case_id,
        )
        now = _now()
        year = now.year
        owner_id = profile["owner_id"]
        invoice_number = await _invoice_number(database, owner_id, year)
        total = body.subtotal_paise + body.tax_paise
        invoice = {
            "lawyer_id": owner_id,
            "profile_id": profile["_id"],
            "created_by": user["_id"],
            "client_id": client["_id"] if client else None,
            "client_email": client.get("email", "") if client else body.client_email,
            "client_phone": client.get("phone", "") if client else body.client_phone,
            "case_id": case["_id"] if case else None,
            "invoice_number": invoice_number,
            "lawyer_name": await _lawyer_snapshot(database, owner_id),
            "client_name": client_name,
            "case_name": case.get("case_name", "") if case else "",
            "case_number": case.get("case_number", "") if case else "",
            "description": body.description,
            "subtotal_paise": body.subtotal_paise,
            "tax_paise": body.tax_paise,
            "tax_label": body.tax_label,
            "total_amount_paise": total,
            "amount_paid_paise": 0,
            "outstanding_amount_paise": total,
            "due_date": body.due_date,
            "invoice_status": "draft",
            "active_order_id": None,
            "order_claim_id": None,
            "applied_payment_ids": [],
            "payment_link_token_hash": None,
            "payment_link_expires_at": None,
            "created_at": now,
            "updated_at": now,
        }
        try:
            result = await database.invoices.insert_one(invoice)
        except DuplicateKeyError:
            raise HTTPException(status_code=409, detail="Invoice number conflict. Try creating the invoice again.") from None
        invoice["_id"] = result.inserted_id
        await _record_audit(database, owner_id, "invoice_created", result.inserted_id, {"invoice_number": invoice_number, "actor_id": str(user["_id"]), "profile_id": str(profile["_id"])})
        return _public(invoice)

    @protected_router.get("/api/payments/invoices/{invoice_id}")
    async def get_invoice(
        invoice_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        admin = _is_admin(user, is_admin_user)
        profile = None if admin else await profile_context(database, user)
        invoice = await _get_invoice(database, _object_id(invoice_id), user, admin, profile)
        invoice["invoice_status"] = _invoice_status(invoice)
        transactions = await database.payments.find({"invoice_id": invoice["_id"]}).sort("created_at", DESCENDING).to_list(length=200)
        refunds = await database.payment_refunds.find({"invoice_id": invoice["_id"]}).sort("created_at", DESCENDING).to_list(length=200)
        return {"invoice": _public(invoice), "transactions": [_public(item) for item in transactions], "refunds": [_public(item) for item in refunds]}

    @protected_router.post("/api/payments/invoices/{invoice_id}/share")
    async def share_invoice(
        invoice_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        object_id = _object_id(invoice_id)
        profile = await profile_context(database, user, write=True)
        invoice = await _get_invoice(database, object_id, user, False, profile)
        if invoice.get("outstanding_amount_paise", 0) <= 0:
            raise HTTPException(status_code=409, detail="A payment link cannot be created for a fully paid invoice")
        token = secrets.token_urlsafe(32)
        expiry = _now() + timedelta(days=PUBLIC_LINK_DAYS)
        await database.invoices.update_one(
            {"_id": object_id, "lawyer_id": invoice["lawyer_id"]},
            {"$set": {"payment_link_token_hash": hashlib.sha256(token.encode()).hexdigest(), "payment_link_expires_at": expiry, "invoice_status": "invoice_sent", "last_shared_at": _now(), "updated_at": _now()}},
        )
        await _record_audit(database, invoice["lawyer_id"], "invoice_payment_link_created", object_id, {"expires_at": expiry.isoformat(), "actor_id": str(user["_id"])})
        return {"url": f"{PUBLIC_APP_URL}/pay/{token}", "expires_at": expiry, "invoice_number": invoice["invoice_number"]}

    @protected_router.post("/api/payments/razorpay/create-order", status_code=status.HTTP_201_CREATED)
    async def create_legacy_payment_order(
        body: LegacyRazorpayOrderCreate,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        profile = await profile_context(database, user, write=True)
        owner_id = profile["owner_id"]
        if body.case_id:
            case_id = _object_id(body.case_id)
            if not await database.cases.find_one({"_id": case_id, "profile_id": profile["_id"]}):
                raise HTTPException(status_code=404, detail="Case not found")
        else:
            case_id = None
        if body.client_id:
            client_id = _object_id(body.client_id)
            if not await database.clients.find_one({
                "_id": client_id,
                "profile_id": profile["_id"],
                "deleted_at": None,
            }):
                raise HTTPException(status_code=404, detail="Client not found")
        else:
            client_id = None

        from backend.services.razorpay_service import (
            RazorpayError,
            RazorpayNotConfigured,
            get_razorpay_service,
        )
        try:
            gateway = get_razorpay_service()
        except RazorpayNotConfigured:
            raise HTTPException(
                status_code=503,
                detail="Payment gateway is not configured. Contact support.",
            ) from None

        internal_ref = secrets.token_hex(8)
        try:
            order = gateway.create_order(
                amount_paise=body.amount_paise,
                currency=body.currency,
                receipt=f"LS-{internal_ref}",
                notes={"user_id": str(owner_id), "profile_id": str(profile["_id"]), **({"case_id": str(case_id)} if case_id else {})},
            )
        except RazorpayError:
            raise HTTPException(status_code=502, detail="Razorpay could not create the payment order") from None

        payment = {
            "user_id": owner_id,
            "lawyer_id": owner_id,
            "profile_id": profile["_id"],
            "created_by": user["_id"],
            "case_id": case_id,
            "client_id": client_id,
            "description": body.description,
            "amount_cents": body.amount_paise,
            "currency": body.currency,
            "status": "pending",
            "payment_type": "razorpay",
            "razorpay_order_id": order["id"],
            "razorpay_payment_id": None,
            "internal_ref": internal_ref,
            "created_at": _now(),
            "verified_at": None,
        }
        result = await database.payments.insert_one(payment)
        return {
            "payment_id": str(result.inserted_id),
            "razorpay_order_id": order["id"],
            "razorpay_key_id": RAZORPAY_KEY_ID,
            "amount_paise": body.amount_paise,
            "currency": body.currency,
            "description": body.description,
        }

    @protected_router.post("/api/payments/{invoice_id}/create-order")
    @protected_router.post("/api/payments/invoices/{invoice_id}/create-order")
    async def authenticated_create_order(
        invoice_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        profile = await profile_context(database, user, write=True)
        invoice = await _get_invoice(database, _object_id(invoice_id), user, False, profile)
        return await _public_payment_order(database, invoice)

    @protected_router.post("/api/payments/invoices/{invoice_id}/manual-payment", status_code=status.HTTP_201_CREATED)
    async def record_manual_payment(
        invoice_id: str,
        body: ManualPaymentCreate,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        object_id = _object_id(invoice_id)
        profile = await profile_context(database, user, write=True)
        invoice = await _get_invoice(database, object_id, user, False, profile)
        outstanding = int(invoice.get("outstanding_amount_paise", 0))
        if invoice.get("active_order_id"):
            raise HTTPException(status_code=409, detail="Complete or close the active online payment before recording another payment")
        if body.amount_paise > outstanding:
            raise HTTPException(status_code=422, detail="Payment amount exceeds the invoice balance")
        now = _now()
        payment = {
            "invoice_id": object_id,
            "lawyer_id": invoice["lawyer_id"],
            "profile_id": profile["_id"],
            "created_by": user["_id"],
            "client_id": invoice["client_id"],
            "case_id": invoice.get("case_id"),
            "amount_paise": body.amount_paise,
            "currency": "INR",
            "payment_method": body.payment_method,
            "provider": "manual",
            "reference": body.reference,
            "notes": body.notes,
            "payment_status": "paid",
            "verification_source": "lawyer_confirmed_receipt",
            "invoice_applied": True,
            "settlement_status": "not_applicable",
            "captured_at": now,
            "created_at": now,
            "updated_at": now,
        }
        result = await database.payments.insert_one(payment)
        payment["_id"] = result.inserted_id
        applied = await database.invoices.update_one(
            {"_id": object_id, "lawyer_id": invoice["lawyer_id"], "profile_id": profile["_id"], "outstanding_amount_paise": {"$gte": body.amount_paise}, "active_order_id": None},
            {"$inc": {"amount_paid_paise": body.amount_paise, "outstanding_amount_paise": -body.amount_paise}, "$addToSet": {"applied_payment_ids": str(result.inserted_id)}, "$set": {"updated_at": now}},
        )
        if not applied.modified_count:
            await database.payments.delete_one({"_id": result.inserted_id})
            raise HTTPException(status_code=409, detail="Invoice balance changed. Refresh and retry the payment record.")
        await _set_invoice_status(database, object_id)
        await _record_audit(database, invoice["lawyer_id"], "manual_payment_confirmed", result.inserted_id, {"invoice_id": str(object_id), "amount_paise": body.amount_paise, "method": body.payment_method, "actor_id": str(user["_id"])})
        return _public(payment)

    @protected_router.get("/api/payments/invoices/{invoice_id}/pdf")
    async def download_invoice_pdf(
        invoice_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> StreamingResponse:
        admin = _is_admin(user, is_admin_user)
        profile = None if admin else await profile_context(database, user)
        invoice = await _get_invoice(database, _object_id(invoice_id), user, admin, profile)
        return _pdf_response(invoice)

    @router.get("/api/public/invoices/{token}")
    async def public_invoice(token: str, database: Any = database_dependency) -> dict[str, Any]:
        invoice = await _lookup_public_invoice(database, token)
        result = _client_visible_invoice(invoice, checkout_available())
        receipts = await database.payments.find({
            "invoice_id": invoice["_id"], "payment_status": {"$in": ["captured", "paid"]},
        }).sort("created_at", DESCENDING).to_list(length=20)
        result["payments"] = [{
            "id": str(item["_id"]), "amount_paise": item.get("amount_paise", 0),
            "payment_status": item.get("payment_status"), "captured_at": item.get("captured_at") or item.get("created_at"),
            "razorpay_payment_id": item.get("razorpay_payment_id"),
        } for item in receipts]
        return result

    @router.get("/api/public/invoices/{token}/pdf")
    async def download_public_invoice_pdf(token: str, database: Any = database_dependency) -> StreamingResponse:
        invoice = await _lookup_public_invoice(database, token)
        return _pdf_response(invoice)

    @router.post("/api/public/invoices/{token}/order")
    async def public_create_order(
        token: str,
        request: Request,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        _verify_public_token(request, token)
        invoice = await _lookup_public_invoice(database, token)
        return await _public_payment_order(database, invoice)

    @router.post("/api/public/invoices/{token}/verify")
    async def public_verify_checkout(
        token: str,
        body: CheckoutVerification,
        request: Request,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        _verify_public_token(request, token)
        invoice = await _lookup_public_invoice(database, token)
        return await _verify_checkout(database, invoice, body)

    @protected_router.post("/api/payments/verify")
    async def verify_checkout(
        body: CheckoutVerification,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        profile = await profile_context(database, user, write=True)
        order = await _find_payment_order(database, body.razorpay_order_id)
        if not order or order["lawyer_id"] != profile["owner_id"] or order.get("profile_id") != profile["_id"]:
            raise HTTPException(status_code=404, detail="Payment order not found")
        invoice = await database.invoices.find_one({"_id": order["invoice_id"], "lawyer_id": profile["owner_id"], "profile_id": profile["_id"]})
        if not invoice:
            raise HTTPException(status_code=404, detail="Invoice not found")
        return await _verify_checkout(database, invoice, body)

    @protected_router.get("/api/payments/transactions")
    async def list_transactions(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> list[dict[str, Any]]:
        if _is_admin(user, is_admin_user):
            query = {}
        else:
            _, query = await scoped_query(database, user)
        rows = await database.payments.find(query).sort("created_at", DESCENDING).to_list(length=2000)
        return [_public(item) for item in rows]

    @protected_router.post("/api/payments/received", status_code=status.HTTP_201_CREATED)
    async def record_received_payment(
        body: ReceivedPaymentCreate,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        key = (idempotency_key or secrets.token_urlsafe(24)).strip()
        if not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", key):
            raise HTTPException(status_code=400, detail="Idempotency-Key must be 8–128 letters, numbers, dots, underscores, colons, or hyphens")
        profile = await profile_context(database, user, write=True)
        owner_id = profile["owner_id"]
        key_hash = hashlib.sha256(f"{profile['_id']}:{user['_id']}:{key}".encode("utf-8")).hexdigest()
        payload_hash = hashlib.sha256(json.dumps(
            body.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")).hexdigest()
        existing = await database.payments.find_one({
            "lawyer_id": owner_id, "profile_id": profile["_id"], "idempotency_key_hash": key_hash,
        })
        if existing:
            if existing.get("payload_hash") != payload_hash:
                raise HTTPException(status_code=409, detail="This Idempotency-Key was already used with different payment details")
            return _public(existing)

        case = None
        if body.case_id:
            case = await database.cases.find_one({"_id": _object_id(body.case_id), "profile_id": profile["_id"]})
            if not case:
                raise HTTPException(status_code=404, detail="Case not found")
        now = _now()
        payment = {
            "lawyer_id": owner_id,
            "profile_id": profile["_id"],
            "created_by": user["_id"],
            "invoice_id": None,
            "client_id": None,
            "case_id": case["_id"] if case else None,
            "case_name": case.get("case_name", "") if case else "",
            "payer_name": body.payer_name,
            "description": body.description,
            "amount_paise": body.amount_paise,
            "currency": "INR",
            "payment_method": body.payment_method,
            "payment_status": "paid",
            "direction": "received",
            "record_type": "manual_receipt",
            "provider": "manual",
            "verification_source": "lawyer_confirmed_receipt",
            "reference": body.reference,
            "notes": body.notes,
            "invoice_applied": False,
            "settlement_status": "not_applicable",
            "captured_at": body.received_at,
            "created_at": now,
            "updated_at": now,
            "idempotency_key_hash": key_hash,
            "payload_hash": payload_hash,
        }
        try:
            inserted = await database.payments.insert_one(payment)
            payment["_id"] = inserted.inserted_id
        except DuplicateKeyError:
            existing = await database.payments.find_one({
                "lawyer_id": owner_id, "profile_id": profile["_id"], "idempotency_key_hash": key_hash,
            })
            if not existing:
                raise HTTPException(status_code=409, detail="This payment record is being reconciled") from None
            if existing.get("payload_hash") != payload_hash:
                raise HTTPException(status_code=409, detail="This Idempotency-Key was already used with different payment details")
            return _public(existing)
        await _record_audit(database, owner_id, "manual_receipt_recorded", payment["_id"], {
            "amount_paise": body.amount_paise, "payment_method": body.payment_method,
            "actor_id": str(user["_id"]), "profile_id": str(profile["_id"]),
        })
        return _public(payment)

    @protected_router.get("/api/payments/summary")
    async def payment_summary(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, int]:
        if _is_admin(user, is_admin_user):
            owner = {}
        else:
            _, owner = await scoped_query(database, user)
        invoice_rows = await database.invoices.find(owner).to_list(length=5000)
        transaction_rows = await database.payments.find(owner).to_list(length=5000)
        expense_rows = await database.expenses.find({**owner, "voided_at": None}).to_list(length=5000)
        return {
            "incoming_recorded_paise": sum(int(item.get("amount_paid_paise", 0)) for item in invoice_rows)
            + sum(int(item.get("amount_paise", 0)) for item in transaction_rows if item.get("record_type") == "manual_receipt" and item.get("payment_status") == "paid"),
            "outstanding_paise": sum(int(item.get("outstanding_amount_paise", 0)) for item in invoice_rows),
            "expenses_paise": sum(int(item.get("amount_paise", 0)) for item in expense_rows),
            "refunds_confirmed_paise": sum(int(item.get("refunded_amount_paise", 0)) for item in transaction_rows),
            "captured_transaction_count": sum(item.get("payment_status") == "captured" for item in transaction_rows),
            "open_invoice_count": sum(int(item.get("outstanding_amount_paise", 0)) > 0 for item in invoice_rows),
        }

    @protected_router.get("/api/payments/transactions/{payment_id}/receipt")
    async def download_payment_receipt(
        payment_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> StreamingResponse:
        admin = _is_admin(user, is_admin_user)
        profile = None if admin else await profile_context(database, user)
        payment = await _get_payment(database, _object_id(payment_id), user, admin, profile)
        if payment.get("payment_status") not in {"captured", "paid"}:
            raise HTTPException(status_code=409, detail="A receipt is available only after payment is confirmed")
        if not payment.get("invoice_id"):
            raise HTTPException(status_code=404, detail="Receipt not found for this legacy payment record")
        invoice = await database.invoices.find_one({"_id": payment["invoice_id"], "lawyer_id": payment["lawyer_id"]})
        if not invoice:
            raise HTTPException(status_code=404, detail="Invoice not found")
        return _pdf_response(invoice, payment)

    @router.get("/api/public/invoices/{token}/receipt/{payment_id}")
    async def download_public_payment_receipt(
        token: str,
        payment_id: str,
        database: Any = database_dependency,
    ) -> StreamingResponse:
        invoice = await _lookup_public_invoice(database, token)
        payment = await database.payments.find_one({
            "_id": _object_id(payment_id), "invoice_id": invoice["_id"], "payment_status": {"$in": ["captured", "paid"]},
        })
        if not payment:
            raise HTTPException(status_code=404, detail="Receipt not found")
        return _pdf_response(invoice, payment)

    @protected_router.post("/api/payments/{payment_id}/refund", status_code=status.HTTP_201_CREATED)
    @protected_router.post("/api/payments/transactions/{payment_id}/refund", status_code=status.HTTP_201_CREATED)
    async def create_refund(
        payment_id: str,
        body: RefundCreate,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        profile = await profile_context(database, user, write=True)
        payment = await _get_payment(database, _object_id(payment_id), user, False, profile)
        if payment.get("payment_status") != "captured" or not payment.get("razorpay_payment_id"):
            raise HTTPException(status_code=409, detail="Only captured Razorpay payments can be refunded online")
        unresolved = await database.payment_refunds.find_one({"payment_id": payment["_id"], "refund_status": "needs_reconciliation"})
        if unresolved:
            raise HTTPException(status_code=409, detail="A previous refund request is awaiting provider reconciliation")
        remaining = int(payment.get("amount_paise", 0)) - int(payment.get("refunded_amount_paise", 0)) - int(payment.get("refund_pending_paise", 0))
        if body.amount_paise > remaining:
            raise HTTPException(status_code=422, detail="Refund amount exceeds the remaining captured balance")
        reserved = await database.payments.update_one(
            {"_id": payment["_id"], "payment_status": "captured", "refund_pending_paise": payment.get("refund_pending_paise", 0), "refunded_amount_paise": payment.get("refunded_amount_paise", 0)},
            {"$inc": {"refund_pending_paise": body.amount_paise}, "$set": {"updated_at": _now()}},
        )
        if not reserved.modified_count:
            raise HTTPException(status_code=409, detail="Payment balance changed. Refresh and retry the refund.")
        request_key = secrets.token_urlsafe(18)
        now = _now()
        refund_request = {
            "payment_id": payment["_id"], "invoice_id": payment["invoice_id"], "lawyer_id": payment["lawyer_id"],
            "request_key": request_key, "amount_paise": body.amount_paise, "refund_status": "requested",
            "reason": body.reason, "invoice_applied": False, "pending_reserved": True,
            "created_at": now, "updated_at": now,
        }
        request_result = await database.payment_refunds.insert_one(refund_request)
        refund_request["_id"] = request_result.inserted_id
        try:
            result = await _razorpay_request("POST", f"payments/{quote(payment['razorpay_payment_id'], safe='')}/refund", {
                "amount": body.amount_paise,
                "receipt": request_key,
                "notes": {"legalsmart_refund_request": request_key, "reason": body.reason[:250]},
            }, headers={"X-Refund-Idempotency": request_key})
            refund_id = result.get("id")
            if not isinstance(refund_id, str) or not refund_id.startswith("rfnd_"):
                raise HTTPException(status_code=502, detail="Razorpay returned an invalid refund reference")
            await database.payment_refunds.update_one(
                {"_id": request_result.inserted_id},
                {"$set": {"razorpay_refund_id": refund_id, "updated_at": _now()}},
            )
            await _process_refund_event(database, f"api:{request_key}", {
                "id": refund_id, "payment_id": payment["razorpay_payment_id"], "amount": result.get("amount", body.amount_paise),
                "status": result.get("status", "pending"), "notes": {"legalsmart_refund_request": request_key},
            })
        except Exception as error:
            await database.payment_refunds.update_one(
                {"_id": request_result.inserted_id},
                {"$set": {"refund_status": "needs_reconciliation", "error_type": type(error).__name__, "updated_at": _now()}},
            )
            logger.error("Razorpay refund request needs reconciliation exception_type=%s", type(error).__name__)
            raise
        refund = await database.payment_refunds.find_one({"razorpay_refund_id": refund_id})
        await _record_audit(database, payment["lawyer_id"], "razorpay_refund_requested", refund["_id"], {"payment_id": str(payment["_id"]), "amount_paise": body.amount_paise})
        return _public(refund)

    @protected_router.get("/api/payments/expenses")
    async def list_expenses(
        include_voided: bool = False,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> list[dict[str, Any]]:
        if _is_admin(user, is_admin_user):
            query = {}
        else:
            _, query = await scoped_query(database, user)
        if not include_voided:
            query["voided_at"] = None
        expenses = await database.expenses.find(query).sort("expense_date", DESCENDING).to_list(length=2000)
        return [_public(item) for item in expenses]

    @protected_router.post("/api/payments/expenses", status_code=status.HTTP_201_CREATED)
    async def create_expense(
        body: ExpenseCreate,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        profile = await profile_context(database, user, write=True)
        case = None
        if body.case_id:
            case = await database.cases.find_one({"_id": _object_id(body.case_id), "profile_id": profile["_id"]})
            if not case:
                raise HTTPException(status_code=404, detail="Case not found")
        expense = {
            "lawyer_id": profile["owner_id"], "profile_id": profile["_id"], "created_by": user["_id"],
            "case_id": case["_id"] if case else None,
            "case_name": case.get("case_name", "") if case else "", "description": body.description,
            "category": body.category, "amount_paise": body.amount_paise, "currency": "INR",
            "expense_date": body.expense_date, "recipient": body.recipient,
            "payment_method": body.payment_method, "reference": body.reference, "notes": body.notes,
            "payment_status": "recorded", "verification_source": "manual_record",
            "created_at": _now(), "updated_at": _now(), "voided_at": None,
        }
        result = await database.expenses.insert_one(expense)
        expense["_id"] = result.inserted_id
        await _record_audit(database, profile["owner_id"], "expense_created", result.inserted_id, {"amount_paise": body.amount_paise, "category": body.category, "actor_id": str(user["_id"]), "profile_id": str(profile["_id"])})
        return _public(expense)

    @protected_router.delete("/api/payments/expenses/{expense_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def void_expense(
        expense_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> None:
        profile, scope = await scoped_query(database, user, write=True)
        object_id = _object_id(expense_id)
        result = await database.expenses.update_one(
            {"$and": [{"_id": object_id}, scope, {"voided_at": None}]},
            {"$set": {"voided_at": _now(), "updated_at": _now()}},
        )
        if not result.modified_count:
            raise HTTPException(status_code=404, detail="Expense not found")
        await _record_audit(database, profile["owner_id"], "expense_voided", object_id, {"actor_id": str(user["_id"])})

    @protected_router.get("/api/payments/transactions/{payment_id}")
    async def get_payment(
        payment_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        admin = _is_admin(user, is_admin_user)
        profile = None if admin else await profile_context(database, user)
        payment = await _get_payment(database, _object_id(payment_id), user, admin, profile)
        return _public(payment)

    @router.post("/api/payments/webhooks/razorpay")
    @router.post("/api/payments/webhook")
    async def razorpay_webhook(request: Request, database: Any = database_dependency) -> dict[str, str]:
        if not RAZORPAY_WEBHOOK_SECRET:
            raise HTTPException(status_code=503, detail="Razorpay webhooks are not configured")
        raw_body = await request.body()
        if len(raw_body) > 2_000_000:
            raise HTTPException(status_code=413, detail="Webhook payload is too large")
        signature = request.headers.get("x-razorpay-signature", "")
        if not _webhook_signature_matches(raw_body, signature):
            raise HTTPException(status_code=400, detail="Webhook signature could not be verified")
        event_id = request.headers.get("x-razorpay-event-id", "").strip()
        if not event_id or len(event_id) > 120:
            raise HTTPException(status_code=400, detail="Webhook event reference is missing")
        body_hash = hashlib.sha256(raw_body).hexdigest()
        try:
            event = json.loads(raw_body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="Webhook body is not valid JSON") from None
        existing = await database.payment_webhook_events.find_one({"event_id": event_id})
        if existing:
            if existing.get("body_hash") != body_hash:
                raise HTTPException(status_code=400, detail="Webhook event reference was reused with different content")
            if existing.get("processing_status") in {"processed", "ignored"}:
                return {"status": "duplicate"}
            if existing.get("processing_status") == "processing":
                return {"status": "processing"}
            await database.payment_webhook_events.update_one(
                {"_id": existing["_id"], "processing_status": "failed"},
                {"$set": {"processing_status": "processing", "updated_at": _now()}},
            )
            event_record = existing
        else:
            event_record = {"event_id": event_id, "body_hash": body_hash, "event_type": event.get("event", ""), "processing_status": "processing", "created_at": _now(), "updated_at": _now()}
            try:
                inserted = await database.payment_webhook_events.insert_one(event_record)
                event_record["_id"] = inserted.inserted_id
            except DuplicateKeyError:
                return {"status": "processing"}
        try:
            if _webhook_event_supported(str(event.get("event", ""))):
                await _process_webhook_event(database, event_id, event)
                new_status = "processed"
            else:
                new_status = "ignored"
            await database.payment_webhook_events.update_one(
                {"_id": event_record["_id"]}, {"$set": {"processing_status": new_status, "updated_at": _now()}}
            )
            return {"status": new_status}
        except Exception as error:
            await database.payment_webhook_events.update_one(
                {"_id": event_record["_id"]}, {"$set": {"processing_status": "failed", "error_type": type(error).__name__, "updated_at": _now()}}
            )
            logger.error("Razorpay webhook processing failed exception_type=%s", type(error).__name__)
            raise HTTPException(status_code=500, detail="Verified Razorpay event needs retry or reconciliation") from None

    router.include_router(protected_router)
    return router

