from __future__ import annotations

from datetime import datetime, timezone

from bson import ObjectId

from backend.main import app
from backend.tests.conftest import signup_and_login


def _record(**values):
    return {
        "payment_type": "received",
        "person_name": "Asha Client",
        "amount_paise": 500000,
        "date": "2026-12-01",
        "payment_method": "cash",
        "description": "Consultation fee",
        **values,
    }


def test_payment_records_can_be_added_searched_edited_and_deleted(api):
    client, database, _reminders, _bucket = api
    signup_and_login(client, "diary@example.com", "Diary Lawyer")

    created = client.post("/api/payment-records", json=_record())
    assert created.status_code == 201
    record = created.json()
    assert record["person_name"] == "Asha Client"
    assert record["amount_paise"] == 500000
    assert len(database.payment_records.documents) == 1
    assert database.payment_records.documents[0]["source"] == "manual"
    assert "razorpay_payment_id" not in database.payment_records.documents[0]

    later = client.post("/api/payment-records", json=_record(
        person_name="Junior Lawyer", date="2026-12-03", payment_type="paid",
    ))
    first_page = client.get("/api/payment-records", params={"limit": 1}).json()
    second_page = client.get("/api/payment-records", params={
        "limit": 1, "cursor": first_page["next_cursor"],
    }).json()
    assert first_page["has_more"] is True
    assert first_page["items"][0]["id"] == later.json()["id"]
    assert second_page["items"][0]["id"] == record["id"]

    assert client.get("/api/payment-records", params={"q": "asha"}).json()["items"][0]["id"] == record["id"]
    assert client.get("/api/payment-records", params={"q": "not found"}).json()["items"] == []

    updated = client.put(f"/api/payment-records/{record['id']}", json=_record(
        payment_type="paid", person_name="Junior Lawyer", description="Court filing expense",
    ))
    assert updated.status_code == 200
    assert updated.json()["person_name"] == "Junior Lawyer"
    assert updated.json()["payment_type"] == "paid"

    deleted = client.delete(f"/api/payment-records/{record['id']}")
    assert deleted.status_code == 204
    remaining = client.get("/api/payment-records").json()["items"]
    assert [item["id"] for item in remaining] == [later.json()["id"]]


def test_manual_invoice_is_saved_scoped_and_downloads_pdf(api):
    client, database, _reminders, _bucket = api
    signup_and_login(client, "invoice-diary@example.com", "Invoice Lawyer")
    body = {
        "lawyer_name": "Invoice Law Office",
        "client_name": "Asha Client",
        "invoice_number": "MANUAL-2026-01",
        "date": "2026-12-02",
        "description": "Legal consultation",
        "amount_paise": 250000,
        "notes": "Thank you for your instructions.",
    }
    response = client.post("/api/payment-records/invoices", json=body)
    assert response.status_code == 201
    invoice = response.json()
    assert invoice["record_source"] == "manual"
    assert invoice["invoice_number"] == "MANUAL-2026-01"
    assert database.invoices.documents[0]["invoice_source"] == "manual_record"
    assert "payment_link_token_hash" not in database.invoices.documents[0]

    legacy_id = ObjectId()
    database.invoices.documents.append({
        "_id": legacy_id,
        "lawyer_id": database.profiles.documents[0]["owner_id"],
        "profile_id": database.profiles.documents[0]["_id"],
        "invoice_number": "OLD-2025-01",
        "client_name": "Legacy Client",
        "description": "Previous legal service",
        "total_amount_paise": 90000,
        "created_at": datetime.now(timezone.utc),
        "payment_link_token_hash": "private-historical-hash",
    })
    legacy_item = client.get("/api/payment-records/invoices", params={"q": "Legacy"}).json()["items"][0]
    assert legacy_item["record_source"] == "legacy"
    assert "payment_link_token_hash" not in legacy_item

    history = client.get("/api/payment-records/invoices", params={"q": "asha"})
    assert [item["id"] for item in history.json()["items"]] == [invoice["id"]]
    duplicate = client.post("/api/payment-records/invoices", json=body)
    assert duplicate.status_code == 409

    pdf = client.get(f"/api/payment-records/invoices/{invoice['id']}/pdf")
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF-")


def test_payment_records_are_profile_scoped_and_follow_payment_permissions(api):
    client, database, _reminders, _bucket = api
    owner = signup_and_login(client, "record-owner@example.com", "Record Owner")
    first_profile = client.get("/api/profiles").json()["active_profile_id"]
    second_profile = client.post("/api/profiles", json={
        "name": "Second practice", "description": "", "category": "General", "image_url": "",
    }).json()["id"]
    assert client.post(f"/api/profiles/{second_profile}/switch").status_code == 200
    in_second = client.post("/api/payment-records", json=_record(person_name="Second client"))
    assert in_second.status_code == 201
    invoice = client.post("/api/payment-records/invoices", json={
        "lawyer_name": "Record Owner",
        "client_name": "Second client",
        "date": "2026-12-15",
        "description": "Second profile consultation",
        "amount_paise": 10000,
    })
    assert invoice.status_code == 201
    assert client.get("/api/payment-records/invoices").json()["items"][0]["id"] == invoice.json()["id"]
    assert client.get("/api/payment-records").json()["items"][0]["person_name"] == "Second client"
    assert client.post(f"/api/profiles/{first_profile}/switch").status_code == 200
    assert client.get("/api/payment-records").json()["items"] == []
    assert client.get("/api/payment-records/invoices").json()["items"] == []

    client.post("/api/auth/logout")
    junior = signup_and_login(client, "record-junior@example.com", "Junior Lawyer")
    owner_id = ObjectId(owner["id"])
    member_id = ObjectId(junior["id"])
    database.profile_invitations.documents.append({
        "_id": ObjectId(),
        "profile_id": ObjectId(second_profile),
        "owner_id": owner_id,
        "user_id": member_id,
        "status": "active",
        "payment_permission": "read_only",
        "client_permission": "no_access",
        "case_permission": "no_access",
        "role": "member",
        "deleted_at": None,
    })
    assert client.post(f"/api/profiles/{second_profile}/switch").status_code == 200
    assert client.get("/api/payment-records").status_code == 200
    assert client.get("/api/payment-records/invoices").json()["items"][0]["id"] == invoice.json()["id"]
    assert client.post("/api/payment-records", json=_record()).status_code == 403
    assert client.delete(f"/api/payment-records/{in_second.json()['id']}").status_code == 403
    assert client.post("/api/payment-records/invoices", json={
        "lawyer_name": "Record Owner",
        "client_name": "Client",
        "date": "2026-12-15",
        "description": "Consultation",
        "amount_paise": 10000,
    }).status_code == 403


def test_professional_payment_routes_are_removed_but_plan_checkout_remains():
    routes = {route.path for route in app.routes}
    assert "/api/payments/transactions" not in routes
    assert "/api/payments/razorpay/verify" not in routes
    assert "/api/payments/payouts" not in routes
    assert "/api/public/invoices/{token}/order" not in routes
    assert "/api/billing/plans/create-order" in routes
    assert "/api/billing/plans/verify" in routes
