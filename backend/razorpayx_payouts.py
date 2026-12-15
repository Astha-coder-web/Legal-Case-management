from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import quote

import httpx
from bson import ObjectId
from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pymongo import ASCENDING, DESCENDING
from pymongo.errors import DuplicateKeyError
from backend.payment_access import get_payment_profile, payment_record_query

logger = logging.getLogger(__name__)
PAYOUTS_URL = "https://api.razorpay.com/v1"
MAX_PAYOUT_PAISE = 100_000_000
MAX_TEST_PAYOUT_PAISE = 1_000_000
PAYOUT_STATUSES = {
    "queued", "pending", "rejected", "processing", "processed", "cancelled", "reversed", "failed",
}
TERMINAL_PAYOUT_STATUSES = {"rejected", "processed", "cancelled", "reversed", "failed"}


class PayoutModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PayoutCreate(PayoutModel):
    payee_name: str = Field(min_length=1, max_length=160)
    description: str = Field(min_length=1, max_length=300)
    amount_paise: int = Field(ge=100, le=MAX_PAYOUT_PAISE)
    destination_type: Literal["bank_account", "vpa"]
    environment: Literal["test", "live"] = "test"
    bank_account_number: SecretStr | None = None
    bank_ifsc: str | None = Field(default=None, max_length=11)
    vpa_address: str | None = Field(default=None, max_length=255)
    payment_mode: Literal["IMPS", "NEFT", "RTGS", "UPI"]
    email: str = Field(default="", max_length=254)
    phone: str = Field(default="", max_length=20)
    case_id: str | None = Field(default=None, min_length=24, max_length=24)
    purpose: Literal["payout", "vendor bill", "utility bill", "salary", "refund", "cashback"] = "vendor bill"
    reference: str = Field(default="", max_length=40)
    notes: str = Field(default="", max_length=500)
    confirm_payout: bool
    confirm_live_payout: bool = False

    @field_validator("case_id")
    @classmethod
    def validate_case_id(cls, value: str | None) -> str | None:
        if value is not None and not ObjectId.is_valid(value):
            raise ValueError("Choose a valid case")
        return value

    @field_validator("payee_name", "description", "email", "phone", "bank_ifsc", "vpa_address", "reference", "notes")
    @classmethod
    def trim_fields(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else value

    @field_validator("payee_name", "description")
    @classmethod
    def require_text(cls, value: str) -> str:
        if not value:
            raise ValueError("Payee and payment details are required")
        return value

    @model_validator(mode="after")
    def validate_destination_and_confirmation(self):
        if not self.confirm_payout:
            raise ValueError("Confirm that you authorize this payout")
        if self.destination_type == "bank_account":
            account_number = self.bank_account_number.get_secret_value() if self.bank_account_number else ""
            if not re.fullmatch(r"[0-9]{6,24}", account_number):
                raise ValueError("Enter a valid bank account number")
            if not self.bank_ifsc or not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", self.bank_ifsc.upper()):
                raise ValueError("Enter a valid IFSC code")
            if self.payment_mode not in {"IMPS", "NEFT", "RTGS"}:
                raise ValueError("Choose IMPS, NEFT, or RTGS for a bank account")
        else:
            if self.payment_mode != "UPI":
                raise ValueError("Choose UPI for a VPA payment")
            if not self.vpa_address or not re.fullmatch(r"[^\s@]{2,100}@[^\s@]{2,100}", self.vpa_address):
                raise ValueError("Enter a valid UPI ID")
        if not re.fullmatch(r"[A-Za-z0-9 .@_-]*", self.reference):
            raise ValueError("Reference can only contain letters, numbers, spaces, dots, @, underscores, and hyphens")
        if self.email and ("@" not in self.email or len(self.email) > 254):
            raise ValueError("Enter a valid payee email address")
        if self.phone and not re.fullmatch(r"\+?[0-9]{8,15}", self.phone):
            raise ValueError("Enter a valid payee phone number")
        return self


class PayoutAccountInput(PayoutModel):
    key_id: str = Field(min_length=12, max_length=80)
    key_secret: SecretStr
    account_number: SecretStr
    webhook_secret: SecretStr


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _fernet():
    key = os.getenv("RAZORPAYX_CREDENTIAL_ENCRYPTION_KEY", "").strip()
    if not key:
        raise HTTPException(status_code=503, detail="RazorpayX secure credential storage is not configured on the backend")
    try:
        from cryptography.fernet import Fernet

        return Fernet(key.encode("ascii"))
    except (ImportError, ValueError, UnicodeEncodeError):
        raise HTTPException(status_code=503, detail="RazorpayX secure credential storage is not configured correctly") from None


def _secure_storage_ready() -> bool:
    try:
        _fernet()
        return True
    except HTTPException:
        return False


def _encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def _decrypt(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except HTTPException:
        raise
    except Exception:
        logger.error("RazorpayX encrypted setting could not be decrypted")
        raise HTTPException(status_code=503, detail="RazorpayX credentials need administrator recovery") from None


def _safe_account(account: dict[str, Any] | None) -> dict[str, Any]:
    if not account:
        return {"connected": False, "environment": None, "account_number_masked": None, "webhook_configured": False}
    return {
        "connected": True,
        "environment": account.get("environment", "test"),
        "account_number_masked": account.get("account_number_masked", "Configured"),
        "webhook_configured": bool(account.get("webhook_secret_encrypted")),
        "connected_at": account.get("connected_at"),
    }


def _account_for_user(database: Any, user_id: ObjectId, environment: str | None = None):
    query: dict[str, Any] = {"lawyer_id": user_id}
    if environment:
        query["environment"] = environment
    return database.razorpayx_accounts.find_one(query)


def _public_payout(document: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "payee_name", "description", "amount_paise", "currency", "destination_type", "destination_masked",
        "payment_mode", "purpose", "reference", "notes", "case_id", "case_name", "gateway_status",
        "environment", "razorpay_payout_id", "razorpay_fund_account_id", "utr", "fees_paise", "tax_paise", "created_at",
        "updated_at", "failure_code",
    )
    result = {key: document[key] for key in keys if key in document}
    if result.get("case_id") is not None:
        result["case_id"] = str(result["case_id"])
    result["id"] = str(document.get("_id", ""))
    result["retry_available"] = document.get("gateway_status") in {"needs_reconciliation", "submitting"} and bool(document.get("provider_payload_encrypted"))
    return result


async def _razorpayx_request(
    method: str,
    path: str,
    key_id: str,
    key_secret: str,
    payload: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    headers = {"Content-Type": "application/json"}
    if idempotency_key:
        headers["X-Payout-Idempotency"] = idempotency_key
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=5.0)) as client:
            response = await client.request(
                method,
                f"{PAYOUTS_URL}/{path.lstrip('/')}",
                auth=(key_id, key_secret),
                json=payload,
                headers=headers,
            )
        if response.is_error:
            logger.warning("RazorpayX request failed status=%s operation=%s", response.status_code, method.upper())
            raise httpx.HTTPStatusError("RazorpayX rejected the request", request=response.request, response=response)
        parsed = response.json()
        if not isinstance(parsed, dict):
            raise ValueError("Unexpected RazorpayX response")
        return parsed
    except httpx.HTTPStatusError:
        raise
    except (httpx.HTTPError, ValueError):
        logger.warning("RazorpayX request did not complete operation=%s", method.upper())
        raise


async def _verify_api_credentials(key_id: str, key_secret: str) -> bool:
    try:
        await _razorpayx_request("GET", "payouts?count=1", key_id, key_secret)
        return True
    except httpx.HTTPStatusError as error:
        if error.response.status_code in {401, 403}:
            return False
        raise HTTPException(
            status_code=502,
            detail="RazorpayX could not verify payout access. Check that the account and Payouts API are active.",
        ) from None
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="RazorpayX could not verify the account right now") from None


def _masked_destination(body: PayoutCreate) -> str:
    if body.destination_type == "bank_account":
        account = body.bank_account_number.get_secret_value() if body.bank_account_number else ""
        return f"Bank account ending {account[-4:]}"
    value = body.vpa_address or ""
    local, _, provider = value.partition("@")
    return f"{local[:1]}***@{provider}"


def _request_hash_key() -> bytes:
    key = os.getenv("RAZORPAYX_CREDENTIAL_ENCRYPTION_KEY", "").strip()
    if not key:
        raise HTTPException(status_code=503, detail="RazorpayX secure credential storage is not configured on the backend")
    return hashlib.sha256(key.encode("ascii", errors="ignore")).digest()


def _payout_fingerprint(body: PayoutCreate, user_id: ObjectId) -> str:
    payload = body.model_dump(exclude={"bank_account_number"})
    payload["bank_account_number"] = body.bank_account_number.get_secret_value() if body.bank_account_number else None
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hmac.new(_request_hash_key(), f"{user_id}:{canonical}".encode("utf-8"), hashlib.sha256).hexdigest()


def _provider_payload(body: PayoutCreate, payout_id: ObjectId, customer_identifier: str) -> dict[str, Any]:
    contact: dict[str, Any] = {"name": body.payee_name, "type": "vendor"}
    if body.email:
        contact["email"] = body.email
    if body.phone:
        contact["contact"] = body.phone
    fund_account: dict[str, Any] = {"account_type": body.destination_type, "contact": contact}
    if body.destination_type == "bank_account":
        fund_account["bank_account"] = {
            "name": body.payee_name,
            "ifsc": (body.bank_ifsc or "").upper(),
            "account_number": body.bank_account_number.get_secret_value() if body.bank_account_number else "",
        }
    else:
        fund_account["vpa"] = {"address": body.vpa_address}
    return {
        "account_number": customer_identifier,
        "amount": body.amount_paise,
        "currency": "INR",
        "mode": body.payment_mode,
        "purpose": body.purpose,
        "fund_account": fund_account,
        "queue_if_low_balance": True,
        "reference_id": str(payout_id),
        "narration": "Legal services payment",
        "notes": {"legalsmart_payout_id": str(payout_id)},
    }


def _provider_state(response: dict[str, Any]) -> str:
    value = str(response.get("status", "processing")).lower()
    return value if value in PAYOUT_STATUSES else "processing"


async def _apply_provider_state(database: Any, payout: dict[str, Any], response: dict[str, Any]) -> dict[str, Any]:
    provider_id = response.get("id")
    if provider_id and (not isinstance(provider_id, str) or not provider_id.startswith("pout_")):
        raise HTTPException(status_code=502, detail="RazorpayX returned an invalid payout reference")
    next_state = _provider_state(response)
    current_state = payout.get("gateway_status")
    if current_state in TERMINAL_PAYOUT_STATUSES and next_state not in TERMINAL_PAYOUT_STATUSES:
        next_state = current_state
    updates: dict[str, Any] = {
        "gateway_status": next_state,
        "updated_at": _now(),
        "fees_paise": response.get("fees") if isinstance(response.get("fees"), int) else None,
        "tax_paise": response.get("tax") if isinstance(response.get("tax"), int) else None,
        "utr": str(response.get("utr") or "")[:80],
        "razorpay_fund_account_id": str(response.get("fund_account_id") or "")[:80],
    }
    if provider_id:
        updates["razorpay_payout_id"] = provider_id
    updates.pop("fees_paise", None) if updates["fees_paise"] is None else None
    updates.pop("tax_paise", None) if updates["tax_paise"] is None else None
    await database.razorpayx_payouts.update_one({"_id": payout["_id"]}, {"$set": updates, "$unset": {"provider_payload_encrypted": ""}})
    refreshed = await database.razorpayx_payouts.find_one({"_id": payout["_id"]})
    return refreshed or {**payout, **updates}


async def _submit_payout(database: Any, payout: dict[str, Any], account: dict[str, Any]) -> dict[str, Any]:
    if payout.get("razorpay_payout_id"):
        return payout
    encrypted_payload = payout.get("provider_payload_encrypted")
    if not encrypted_payload:
        raise HTTPException(status_code=409, detail="Payout request details are no longer available for a safe retry")
    payload = json.loads(_decrypt(encrypted_payload))
    key_secret = _decrypt(account["api_secret_encrypted"])
    try:
        response = await _razorpayx_request(
            "POST", "payouts", account["key_id"], key_secret, payload,
            idempotency_key=payout["provider_idempotency_key"],
        )
    except httpx.HTTPStatusError as error:
        if error.response.status_code < 500 and error.response.status_code not in {408, 429}:
            await database.razorpayx_payouts.update_one(
                {"_id": payout["_id"]},
                {"$set": {"gateway_status": "failed", "failure_code": f"HTTP_{error.response.status_code}", "updated_at": _now()}, "$unset": {"provider_payload_encrypted": ""}},
            )
        else:
            await database.razorpayx_payouts.update_one(
                {"_id": payout["_id"]},
                {"$set": {"gateway_status": "needs_reconciliation", "updated_at": _now()}},
            )
        return await database.razorpayx_payouts.find_one({"_id": payout["_id"]})
    except (httpx.HTTPError, ValueError):
        await database.razorpayx_payouts.update_one(
            {"_id": payout["_id"]},
            {"$set": {"gateway_status": "needs_reconciliation", "updated_at": _now()}},
        )
        return await database.razorpayx_payouts.find_one({"_id": payout["_id"]})
    if not isinstance(response.get("id"), str) or not response["id"].startswith("pout_"):
        await database.razorpayx_payouts.update_one(
            {"_id": payout["_id"]}, {"$set": {"gateway_status": "needs_reconciliation", "updated_at": _now()}},
        )
        return await database.razorpayx_payouts.find_one({"_id": payout["_id"]})
    return await _apply_provider_state(database, payout, response)


async def ensure_razorpayx_indexes(database: Any) -> None:
    # Backfill existing connected accounts before replacing the old one-account-per-lawyer
    # index. Existing keys were only accepted when prefixed rzp_test_ or rzp_live_.
    legacy_accounts = await database.razorpayx_accounts.find({"environment": {"$exists": False}}).to_list(length=None)
    for account in legacy_accounts:
        key_id = str(account.get("key_id", ""))
        environment = "test" if key_id.startswith("rzp_test_") else "live" if key_id.startswith("rzp_live_") else None
        if environment:
            await database.razorpayx_accounts.update_one(
                {"_id": account["_id"]}, {"$set": {"environment": environment}},
            )

    legacy_payouts = await database.razorpayx_payouts.find({"environment": {"$exists": False}}).to_list(length=None)
    for payout in legacy_payouts:
        account = await database.razorpayx_accounts.find_one({"lawyer_id": payout["lawyer_id"]})
        environment = account.get("environment", "test") if account else "test"
        await database.razorpayx_payouts.update_one(
            {"_id": payout["_id"]}, {"$set": {"environment": environment}},
        )

    # Replace previous payout indexes whose unique keys did not include environment.
    # This keeps test and live mode records separate without deleting account or payout data.
    for collection, old_names in (
        (database.razorpayx_accounts, ("unique_lawyer_razorpayx_account",)),
        (database.razorpayx_payouts, ("unique_razorpayx_payout_id",)),
        (database.razorpayx_webhook_events, ("unique_lawyer_razorpayx_event",)),
    ):
        index_cursor = await collection.list_indexes()
        existing_indexes = await index_cursor.to_list(length=None)
        for old_name in old_names:
            if any(index.get("name") == old_name for index in existing_indexes):
                await collection.drop_index(old_name)

    await database.razorpayx_accounts.create_index(
        [("lawyer_id", ASCENDING), ("environment", ASCENDING)], unique=True, name="unique_lawyer_razorpayx_environment_account",
    )
    await database.razorpayx_payouts.create_index(
        [("lawyer_id", ASCENDING), ("idempotency_key_hash", ASCENDING)],
        unique=True, name="unique_lawyer_razorpayx_payout_idempotency",
    )
    await database.razorpayx_payouts.create_index(
        [("lawyer_id", ASCENDING), ("environment", ASCENDING), ("razorpay_payout_id", ASCENDING)],
        unique=True, partialFilterExpression={"razorpay_payout_id": {"$type": "string"}},
        name="unique_lawyer_razorpayx_payout_id",
    )
    await database.razorpayx_payouts.create_index(
        [("lawyer_id", ASCENDING), ("created_at", DESCENDING)], name="lawyer_razorpayx_payouts_created",
    )
    await database.razorpayx_payouts.create_index(
        [("lawyer_id", ASCENDING), ("profile_id", ASCENDING), ("created_at", DESCENDING)], name="profile_razorpayx_payouts_created",
    )
    await database.razorpayx_webhook_events.create_index(
        [("lawyer_id", ASCENDING), ("environment", ASCENDING), ("event_id", ASCENDING)],
        unique=True, name="unique_lawyer_razorpayx_event",
    )


def create_razorpayx_payout_router(get_database: Any, current_user: Any) -> APIRouter:
    router = APIRouter(tags=["RazorpayX payouts"])
    database_dependency = Depends(get_database)
    user_dependency = Depends(current_user)

    @router.get("/api/payments/payout-status")
    async def payout_status(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        profile = await get_payment_profile(database, user)
        owner_id = profile["owner_id"]
        test_account = await _account_for_user(database, owner_id, "test")
        live_account = await _account_for_user(database, owner_id, "live")
        primary_account = test_account or live_account
        return {
            "provider": "razorpayx",
            **_safe_account(primary_account),
            "accounts": {
                "test": _safe_account(test_account),
                "live": _safe_account(live_account),
            },
            "available_environments": [
                environment for environment, account in (("test", test_account), ("live", live_account)) if account
            ],
            "secure_storage_configured": _secure_storage_ready(),
        }

    @router.put("/api/payments/payout-account")
    async def connect_payout_account(
        body: PayoutAccountInput,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        profile = await get_payment_profile(database, user, write=True)
        owner_id = profile["owner_id"]
        key_id = body.key_id.strip()
        environment = "test" if key_id.startswith("rzp_test_") else "live" if key_id.startswith("rzp_live_") else ""
        if not environment:
            raise HTTPException(status_code=422, detail="Use the Key ID from your RazorpayX test or live account")
        account_number = body.account_number.get_secret_value().strip()
        if not re.fullmatch(r"[0-9]{8,32}", account_number):
            raise HTTPException(status_code=422, detail="Enter the customer identifier shown in your RazorpayX Dashboard")
        if not body.key_secret.get_secret_value() or not body.webhook_secret.get_secret_value():
            raise HTTPException(status_code=422, detail="RazorpayX API and webhook secrets are required")
        fernet = _fernet()
        if not await _verify_api_credentials(key_id, body.key_secret.get_secret_value()):
            raise HTTPException(status_code=422, detail="RazorpayX could not authenticate these API credentials")
        now = _now()
        account = {
            "lawyer_id": owner_id,
            "key_id": key_id,
            "environment": environment,
            "account_number_encrypted": fernet.encrypt(account_number.encode()).decode("ascii"),
            "account_number_masked": f"Ending {account_number[-4:]}",
            "api_secret_encrypted": fernet.encrypt(body.key_secret.get_secret_value().encode()).decode("ascii"),
            "webhook_secret_encrypted": fernet.encrypt(body.webhook_secret.get_secret_value().encode()).decode("ascii"),
            "connected_at": now,
            "updated_at": now,
        }
        await database.razorpayx_accounts.update_one(
            {"lawyer_id": owner_id, "environment": environment}, {"$set": account}, upsert=True,
        )
        logger.info("RazorpayX payout account connected lawyer_id=%s environment=%s", str(owner_id), environment)
        return {"provider": "razorpayx", **_safe_account(account)}

    @router.get("/api/payments/payouts")
    async def list_payouts(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> list[dict[str, Any]]:
        profile = await get_payment_profile(database, user)
        scope = await payment_record_query(database, profile, "lawyer_id")
        rows = await database.razorpayx_payouts.find(scope).sort("created_at", DESCENDING).to_list(length=2000)
        return [_public_payout(item) for item in rows]

    @router.post("/api/payments/payouts", status_code=status.HTTP_201_CREATED)
    async def create_payout(
        body: PayoutCreate,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        key = (idempotency_key or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{4,36}", key):
            raise HTTPException(status_code=400, detail="A 4 to 36 character payout idempotency key is required")
        profile = await get_payment_profile(database, user, write=True)
        owner_id = profile["owner_id"]
        account = await _account_for_user(database, owner_id, body.environment)
        if not account:
            raise HTTPException(status_code=409, detail=f"Connect your RazorpayX {body.environment} account before making this payout")
        if body.environment == "live" and not body.confirm_live_payout:
            raise HTTPException(status_code=422, detail="Confirm that this live payout should be sent")
        if body.environment == "test" and body.confirm_live_payout:
            raise HTTPException(status_code=422, detail="This payout account is in test mode")
        if body.environment == "test" and body.amount_paise > MAX_TEST_PAYOUT_PAISE:
            raise HTTPException(status_code=422, detail="RazorpayX test payouts are limited to ₹10,000")
        fingerprint = _payout_fingerprint(body, profile["_id"])
        key_hash = hashlib.sha256(f"{profile['_id']}:{user['_id']}:{key}".encode()).hexdigest()
        existing = await database.razorpayx_payouts.find_one({
            "lawyer_id": owner_id, "profile_id": profile["_id"], "idempotency_key_hash": key_hash,
        })
        if existing:
            if existing.get("payload_fingerprint") != fingerprint:
                raise HTTPException(status_code=409, detail="This payout key was already used with different payment details")
            if existing.get("razorpay_payout_id"):
                return _public_payout(existing)
            if not existing.get("provider_payload_encrypted"):
                return _public_payout(existing)
            return _public_payout(await _submit_payout(database, existing, account))

        case = None
        if body.case_id:
            case = await database.cases.find_one({"_id": ObjectId(body.case_id), "profile_id": profile["_id"]})
            if not case:
                raise HTTPException(status_code=404, detail="Case not found")
        local_id = ObjectId()
        customer_identifier = _decrypt(account["account_number_encrypted"])
        provider_payload = _provider_payload(body, local_id, customer_identifier)
        now = _now()
        payout = {
            "_id": local_id,
            "lawyer_id": owner_id,
            "profile_id": profile["_id"],
            "created_by": user["_id"],
            "idempotency_key_hash": key_hash,
            "payload_fingerprint": fingerprint,
            "provider_idempotency_key": secrets.token_urlsafe(24)[:32],
            "provider_payload_encrypted": _encrypt(json.dumps(provider_payload, sort_keys=True, separators=(",", ":"))),
            "payee_name": body.payee_name,
            "description": body.description,
            "amount_paise": body.amount_paise,
            "currency": "INR",
            "destination_type": body.destination_type,
            "destination_masked": _masked_destination(body),
            "payment_mode": body.payment_mode,
            "purpose": body.purpose,
            "reference": body.reference,
            "notes": body.notes,
            "case_id": ObjectId(body.case_id) if body.case_id else None,
            "case_name": case.get("case_name", "") if case else "",
            "environment": body.environment,
            "gateway_status": "submitting",
            "created_at": now,
            "updated_at": now,
        }
        try:
            await database.razorpayx_payouts.insert_one(payout)
        except DuplicateKeyError:
            existing = await database.razorpayx_payouts.find_one({"lawyer_id": owner_id, "profile_id": profile["_id"], "idempotency_key_hash": key_hash})
            if not existing:
                raise HTTPException(status_code=409, detail="Payout request is being reconciled") from None
            if existing.get("payload_fingerprint") != fingerprint:
                raise HTTPException(status_code=409, detail="This payout key was already used with different payment details")
            if existing.get("razorpay_payout_id"):
                return _public_payout(existing)
            return _public_payout(await _submit_payout(database, existing, account))
        await database.payment_audit.insert_one({
            "lawyer_id": owner_id, "actor_id": user["_id"], "event": "razorpayx_payout_requested",
            "entity_id": str(local_id), "details": {"amount_paise": body.amount_paise, "environment": body.environment, "profile_id": str(profile["_id"])},
            "created_at": now,
        })
        result = await _submit_payout(database, payout, account)
        return _public_payout(result)

    @router.get("/api/payments/payouts/{payout_id}/refresh")
    async def refresh_payout(
        payout_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        try:
            local_id = ObjectId(payout_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=404, detail="Payout record not found") from None
        profile = await get_payment_profile(database, user)
        scope = await payment_record_query(database, profile, "lawyer_id")
        payout = await database.razorpayx_payouts.find_one({"$and": [{"_id": local_id}, scope]})
        if not payout:
            raise HTTPException(status_code=404, detail="Payout record not found")
        if not payout.get("razorpay_payout_id"):
            return _public_payout(payout)
        account = await _account_for_user(database, profile["owner_id"], payout.get("environment", "test"))
        if not account:
            raise HTTPException(status_code=409, detail="Reconnect the RazorpayX account to refresh payout status")
        response = await _razorpayx_request(
            "GET", f"payouts/{quote(payout['razorpay_payout_id'], safe='')}", account["key_id"],
            _decrypt(account["api_secret_encrypted"]),
        )
        return _public_payout(await _apply_provider_state(database, payout, response))

    @router.post("/api/payments/payouts/{payout_id}/retry")
    async def retry_payout(
        payout_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        profile = await get_payment_profile(database, user, write=True)
        scope = await payment_record_query(database, profile, "lawyer_id")
        try:
            local_id = ObjectId(payout_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=404, detail="Payout record not found") from None
        payout = await database.razorpayx_payouts.find_one({"$and": [{"_id": local_id}, scope]})
        if not payout or payout.get("gateway_status") not in {"needs_reconciliation", "submitting"} or not payout.get("provider_payload_encrypted"):
            raise HTTPException(status_code=409, detail="This payout is not eligible for a safe retry")
        account = await _account_for_user(database, profile["owner_id"], payout.get("environment", "test"))
        if not account:
            raise HTTPException(status_code=409, detail="Reconnect the RazorpayX account before retrying")
        claimed = await database.razorpayx_payouts.update_one(
            {"_id": local_id, "gateway_status": {"$in": ["needs_reconciliation", "submitting"]}},
            {"$set": {"gateway_status": "submitting", "updated_at": _now()}},
        )
        if not claimed.modified_count:
            return _public_payout(await database.razorpayx_payouts.find_one({"_id": local_id}))
        payout["gateway_status"] = "submitting"
        return _public_payout(await _submit_payout(database, payout, account))

    @router.post("/api/payments/razorpayx/webhook")
    async def payout_webhook(request: Request, database: Any = database_dependency) -> dict[str, str]:
        raw_body = await request.body()
        if len(raw_body) > 1_000_000:
            raise HTTPException(status_code=413, detail="Webhook payload is too large")
        event_id = request.headers.get("x-razorpay-event-id", "").strip()
        signature = request.headers.get("x-razorpay-signature", "").strip()
        if not event_id or len(event_id) > 120:
            raise HTTPException(status_code=400, detail="Webhook event reference is missing")
        try:
            event = json.loads(raw_body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="Webhook body is not valid JSON") from None
        entity = ((event.get("payload") or {}).get("payout") or {}).get("entity") or {}
        provider_id = entity.get("id")
        if event.get("event") not in {"payout.pending", "payout.rejected", "payout.queued", "payout.initiated", "payout.processed", "payout.reversed", "payout.failed", "payout.updated"} or not isinstance(provider_id, str):
            return {"status": "ignored"}
        candidates = await database.razorpayx_payouts.find({"razorpay_payout_id": provider_id}).to_list(length=50)
        if not candidates:
            return {"status": "ignored"}
        payout = None
        for candidate in candidates:
            account = await _account_for_user(database, candidate["lawyer_id"], candidate.get("environment", "test"))
            if not account or not account.get("webhook_secret_encrypted"):
                continue
            webhook_secret = _decrypt(account["webhook_secret_encrypted"])
            expected = hmac.new(webhook_secret.encode(), raw_body, hashlib.sha256).hexdigest()
            if hmac.compare_digest(expected, signature):
                payout = candidate
                break
        if not payout:
            raise HTTPException(status_code=400, detail="RazorpayX webhook signature could not be verified")
        try:
            await database.razorpayx_webhook_events.insert_one({
                "lawyer_id": payout["lawyer_id"], "environment": payout.get("environment", "test"), "event_id": event_id,
                "body_hash": hashlib.sha256(raw_body).hexdigest(), "created_at": _now(),
            })
        except DuplicateKeyError:
            existing = await database.razorpayx_webhook_events.find_one({"lawyer_id": payout["lawyer_id"], "event_id": event_id})
            if existing and existing.get("body_hash") == hashlib.sha256(raw_body).hexdigest():
                return {"status": "duplicate"}
            raise HTTPException(status_code=400, detail="RazorpayX webhook event reference was reused") from None
        new_state = _provider_state(entity)
        if payout.get("gateway_status") in TERMINAL_PAYOUT_STATUSES and new_state not in TERMINAL_PAYOUT_STATUSES:
            return {"status": "ignored"}
        await database.razorpayx_payouts.update_one(
            {"_id": payout["_id"]},
            {"$set": {
                "gateway_status": new_state,
                "utr": str(entity.get("utr") or payout.get("utr") or "")[:80],
                "fees_paise": entity.get("fees") if isinstance(entity.get("fees"), int) else payout.get("fees_paise"),
                "tax_paise": entity.get("tax") if isinstance(entity.get("tax"), int) else payout.get("tax_paise"),
                "updated_at": _now(),
            }},
        )
        return {"status": "processed"}

    return router
