from __future__ import annotations

import asyncio
import hashlib
import hmac
from types import SimpleNamespace

from bson import ObjectId
import pytest

from backend import case_billing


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
