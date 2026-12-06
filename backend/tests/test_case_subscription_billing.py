from __future__ import annotations

import asyncio
import hashlib
import hmac
from types import SimpleNamespace

from bson import ObjectId
from fastapi import HTTPException
import pytest

from backend import case_billing
from backend.subscription_access import require_feature_access


class PlanCollection:
    def __init__(self):
        self.document = None

    async def find_one(self, query):
        if self.document and self.document.get("plan_key") == query.get("plan_key"):
            return self.document
        return None

    async def insert_one(self, document):
        document["_id"] = ObjectId()
        self.document = document
        return SimpleNamespace(inserted_id=document["_id"])

    async def update_one(self, query, update):
        if not self.document or any(
            self.document.get(key) != value for key, value in query.items()
        ):
            return SimpleNamespace(modified_count=0)
        self.document.update(update.get("$set", {}))
        return SimpleNamespace(modified_count=1)


class MemoryCollection:
    def __init__(self, documents=None):
        self.documents = list(documents or [])

    async def find_one(self, query):
        return next((
            document for document in self.documents
            if all(document.get(key) == value for key, value in query.items())
        ), None)

    async def insert_one(self, document):
        saved = dict(document)
        saved.setdefault("_id", ObjectId())
        self.documents.append(saved)
        return SimpleNamespace(inserted_id=saved["_id"])

    async def update_one(self, query, update, upsert=False):
        document = await self.find_one(query)
        if not document and upsert:
            document = dict(query)
            self.documents.append(document)
            document.update(update.get("$setOnInsert", {}))
        if not document:
            return SimpleNamespace(modified_count=0)
        document.update(update.get("$set", {}))
        return SimpleNamespace(modified_count=1)

    async def count_documents(self, _query):
        return len(self.documents)


class MemoryCursor:
    def sort(self, *_args):
        return self

    async def to_list(self, length=None):
        return []


def test_subscription_checkout_signature_binds_payment_and_subscription(monkeypatch):
    monkeypatch.setattr(case_billing, "CASE_CREATION_RAZORPAY_KEY_SECRET", "test-secret")
    payment_id = "pay_test_12345678"
    subscription_id = "sub_test_12345678"
    signature = hmac.new(
        b"test-secret",
        f"{payment_id}|{subscription_id}".encode(),
        hashlib.sha256,
    ).hexdigest()

    assert case_billing._subscription_signature_matches(subscription_id, payment_id, signature)
    assert not case_billing._subscription_signature_matches(subscription_id, payment_id, "0" * 64)


def test_monthly_subscription_plan_is_created_once_and_reused(monkeypatch):
    plans = PlanCollection()
    database = SimpleNamespace(case_subscription_plans=plans)
    requests = []

    async def provider_request(method, path, payload=None):
        requests.append((method, path, payload))
        return {"id": "plan_test_12345678"}

    monkeypatch.setattr(case_billing, "CASE_SUBSCRIPTION_PLAN_ID", "")
    monkeypatch.setattr(case_billing, "_billing_provider_request", provider_request)

    first_plan_id = asyncio.run(case_billing._ensure_subscription_plan(database))
    second_plan_id = asyncio.run(case_billing._ensure_subscription_plan(database))

    assert first_plan_id == second_plan_id == "plan_test_12345678"
    assert len(requests) == 1
    assert requests[0][0:2] == ("POST", "plans")
    assert requests[0][2]["period"] == "monthly"
    assert requests[0][2]["item"]["amount"] == 59_900


def test_subscription_payment_records_must_match_the_monthly_plan_amount():
    database = SimpleNamespace(case_platform_payments=None)
    with pytest.raises(ValueError, match="invalid amount or currency"):
        asyncio.run(case_billing._record_subscription_payment(
            database,
            {},
            {
                "id": "pay_test_12345678",
                "status": "captured",
                "amount": case_billing.CASE_SUBSCRIPTION_PRICE_PAISE - 1,
                "currency": "INR",
            },
            "test",
        ))


def test_pro_upgrade_carries_used_and_reserved_go_case_quota():
    reservations = [{"idempotency_key_hash": "pending"}]
    usage = {
        "plan_name": "go",
        "plan_cases_used": 8,
        "plan_cases_remaining": 16,
        "plan_case_reservations": reservations,
    }

    used, remaining, carried_reservations = case_billing._plan_quota_after_purchase(
        usage, "pro", carry_forward_usage=True,
    )

    assert (used, remaining) == (8, 41)
    assert carried_reservations == reservations


def test_new_or_exhausted_plan_purchase_starts_a_fresh_quota():
    usage = {
        "plan_name": "go",
        "plan_cases_used": 25,
        "plan_cases_remaining": 0,
        "plan_case_reservations": [],
    }

    used, remaining, reservations = case_billing._plan_quota_after_purchase(
        usage, "pro", carry_forward_usage=False,
    )

    assert (used, remaining, reservations) == (0, 50, [])


def test_free_case_allowance_counts_cases_from_every_profile_for_account():
    user_id = ObjectId()
    cases = MemoryCollection([
        {"user_id": user_id, "profile_id": ObjectId()}
        for _ in range(3)
    ] + [
        {"user_id": user_id, "profile_id": ObjectId()}
        for _ in range(2)
    ])
    database = SimpleNamespace(cases=cases, case_usage=MemoryCollection())

    usage = asyncio.run(case_billing._ensure_usage(database, user_id))

    assert usage["free_cases_used"] == 5
    assert usage["free_cases_remaining"] == 0


def test_feature_access_requires_active_paid_quota():
    free = {"plan": "free", "paid_features_active": False}
    go = {"plan": "go", "paid_features_active": True}
    exhausted_go = {"plan": "go", "paid_features_active": False}

    assert case_billing.feature_is_available("payment_management", free) is False
    assert case_billing.feature_is_available("legal_dictionary", go) is True
    assert case_billing.feature_is_available("legal_knowledge_hub", go) is False
    assert case_billing.feature_is_available("legal_dictionary", exhausted_go) is False


def test_backend_feature_guard_returns_upgrade_details_for_free_user():
    user = {"_id": ObjectId()}
    database = SimpleNamespace(
        case_subscriptions=SimpleNamespace(find=lambda _query: MemoryCursor()),
        case_usage=MemoryCollection([{
            "user_id": user["_id"],
            "plan_name": "free",
            "free_case_limit": 5,
            "free_cases_used": 0,
            "free_cases_remaining": 5,
        }]),
    )

    async def check_access():
        await require_feature_access(database, user, "legal_dictionary")

    with pytest.raises(HTTPException) as error:
        asyncio.run(check_access())

    assert error.value.status_code == 402
    assert error.value.detail["code"] == "PLAN_FEATURE_REQUIRED"
    assert error.value.detail["upgrade_plans"] == ["go", "pro"]


def test_captured_plan_payment_activates_once_and_does_not_reactivate_old_order():
    user_id = ObjectId()
    go_order_id = ObjectId()
    pro_order_id = ObjectId()
    go_order = {
        "_id": go_order_id,
        "user_id": user_id,
        "plan": "go",
        "amount_paise": 37_500,
        "currency": "INR",
        "razorpay_order_id": "order_go_12345678",
        "status": "created",
        "carry_forward_usage": False,
    }
    pro_order = {
        "_id": pro_order_id,
        "user_id": user_id,
        "plan": "pro",
        "amount_paise": 70_000,
        "currency": "INR",
        "razorpay_order_id": "order_pro_12345678",
        "status": "created",
        "carry_forward_usage": True,
    }
    database = SimpleNamespace(
        cases=MemoryCollection(),
        case_usage=MemoryCollection(),
        case_platform_payments=MemoryCollection(),
        plan_purchase_orders=MemoryCollection([go_order, pro_order]),
    )

    go_result = asyncio.run(case_billing._apply_plan_payment(
        database, go_order,
        {
            "id": "pay_go_12345678",
            "order_id": go_order["razorpay_order_id"],
            "amount": go_order["amount_paise"],
            "currency": "INR",
            "status": "captured",
        },
        "test",
    ))
    database.case_usage.documents[0].update({
        "plan_cases_used": 8,
        "plan_cases_remaining": 16,
        "plan_case_reservations": [{"idempotency_key_hash": "pending"}],
    })
    pro_result = asyncio.run(case_billing._apply_plan_payment(
        database, pro_order,
        {
            "id": "pay_pro_12345678",
            "order_id": pro_order["razorpay_order_id"],
            "amount": pro_order["amount_paise"],
            "currency": "INR",
            "status": "captured",
        },
        "test",
    ))
    replay_result = asyncio.run(case_billing._apply_plan_payment(
        database, go_order,
        {
            "id": "pay_go_12345678",
            "order_id": go_order["razorpay_order_id"],
            "amount": go_order["amount_paise"],
            "currency": "INR",
            "status": "captured",
        },
        "test",
    ))

    assert go_result["plan_activated"] is True
    assert go_result["cases_remaining"] == 25
    assert pro_result["plan_activated"] is True
    assert pro_result["cases_remaining"] == 41
    assert replay_result["plan_activated"] is False
    assert len(database.case_platform_payments.documents) == 2
    assert database.case_usage.documents[0]["plan_name"] == "pro"
    assert database.case_usage.documents[0]["plan_purchase_payment_id"] == "pay_pro_12345678"


def test_authorized_plan_payment_does_not_activate_plan():
    order = {
        "_id": ObjectId(),
        "user_id": ObjectId(),
        "plan": "go",
        "amount_paise": 37_500,
        "currency": "INR",
        "razorpay_order_id": "order_go_87654321",
        "status": "created",
    }
    database = SimpleNamespace(
        plan_purchase_orders=MemoryCollection([order]),
        case_platform_payments=MemoryCollection(),
        case_usage=MemoryCollection(),
        cases=MemoryCollection(),
    )

    result = asyncio.run(case_billing._apply_plan_payment(
        database, order,
        {
            "id": "pay_go_87654321",
            "order_id": order["razorpay_order_id"],
            "amount": order["amount_paise"],
            "currency": "INR",
            "status": "authorized",
        },
        "test",
    ))

    assert result["plan_activated"] is False
    assert order["status"] == "authorized"
    assert database.case_usage.documents == []
    assert database.case_platform_payments.documents == []
