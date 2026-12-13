from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bson import ObjectId

from backend.tests.conftest import signup_and_login


def _add_case(database, profile_id: ObjectId, owner_id: ObjectId, name: str) -> ObjectId:
    case_id = ObjectId()
    database.cases.documents.append({
        "_id": case_id,
        "user_id": owner_id,
        "owner_id": owner_id,
        "profile_id": profile_id,
        "case_name": name,
        "case_number": "LS-2026-TEAM",
        "client_name": "Case Client",
        "case_type": "civil",
        "status": "active",
        "hearing_at": datetime.now(timezone.utc) + timedelta(days=30),
        "hearing_timezone": "UTC",
        "hearing_history": [],
        "notes": "",
        "created_at": datetime.now(timezone.utc),
    })
    return case_id


def test_team_members_are_added_directly_and_kept_profile_scoped(api):
    client, database, _reminders, _bucket = api
    owner = signup_and_login(client, "team-owner@example.com", "Senior Lawyer")
    owner_id = ObjectId(owner["id"])

    profiles = client.get("/api/profiles").json()["items"]
    first_profile_id = next(item["id"] for item in profiles if item["owner_id"] == owner["id"])
    second_profile = client.post("/api/profiles", json={
        "name": "Corporate practice",
        "description": "",
        "category": "Corporate",
        "image_url": "",
    })
    assert second_profile.status_code == 201
    second_profile_id = second_profile.json()["id"]

    client.post("/api/auth/logout")
    junior = signup_and_login(client, "junior@example.com", "Junior Lawyer")
    junior_id = ObjectId(junior["id"])
    owner = client.post("/api/auth/login", json={
        "email": "team-owner@example.com",
        "password": "correct-horse-battery",
    }).json()

    search = client.get("/api/profiles/users/search", params={
        "q": "junior",
        "profile_id": first_profile_id,
    })
    assert search.status_code == 200
    assert [item["id"] for item in search.json()["items"]] == [junior["id"]]

    first_add = client.post(f"/api/profiles/{first_profile_id}/members", json={
        "user_id": junior["id"],
    })
    assert first_add.status_code == 201
    first_membership = first_add.json()
    assert first_membership["status"] == "active"
    assert first_membership["case_permission"] == "no_access"
    assert first_membership["payment_permission"] == "no_access"

    stored_first = next(
        item for item in database.profile_invitations.documents
        if item.get("_id") == ObjectId(first_membership["id"])
    )
    assert stored_first["profile_id"] == ObjectId(first_profile_id)
    assert stored_first["owner_id"] == owner_id
    assert stored_first["user_id"] == junior_id
    assert stored_first["created_at"] and stored_first["updated_at"]

    duplicate = client.post(f"/api/profiles/{first_profile_id}/members", json={
        "user_id": junior["id"],
    })
    assert duplicate.status_code == 409
    assert client.get("/api/profiles/users/search", params={
        "q": "junior",
        "profile_id": first_profile_id,
    }).json()["items"] == []

    second_add = client.post(f"/api/profiles/{second_profile_id}/members", json={
        "user_id": junior["id"],
        "case_permission": "read_only",
        "payment_permission": "read_only",
    })
    assert second_add.status_code == 201
    assert second_add.json()["case_permission"] == "read_only"
    assert second_add.json()["payment_permission"] == "read_only"

    # Both profiles are visible to the junior, and shared ownership is clear.
    junior_login = client.post("/api/auth/login", json={
        "email": "junior@example.com",
        "password": "correct-horse-battery",
    })
    assert junior_login.status_code == 200
    junior_profiles = client.get("/api/profiles").json()["items"]
    shared = {item["id"]: item for item in junior_profiles if item["owner_id"] == owner["id"]}
    assert shared[first_profile_id]["owner_name"] == "Senior Lawyer"
    assert shared[second_profile_id]["owner_name"] == "Senior Lawyer"

    # Shared users cannot list or manage the owner's team through direct API calls.
    assert client.get(f"/api/profiles/{first_profile_id}/members").status_code == 404
    assert client.get("/api/profiles/users/search", params={
        "q": "junior",
        "profile_id": first_profile_id,
    }).status_code == 403
    assert client.post(f"/api/profiles/{first_profile_id}/members", json={
        "user_id": junior["id"],
    }).status_code == 404
    assert client.put(
        f"/api/profiles/{first_profile_id}/team-members/{first_membership['id']}",
        json={"case_permission": "read_write"},
    ).status_code == 403
    assert client.delete(
        f"/api/profiles/{first_profile_id}/team-members/{first_membership['id']}"
    ).status_code == 403


def test_profile_permissions_gate_cases_and_manual_payments(api):
    client, database, _reminders, _bucket = api
    owner = signup_and_login(client, "access-owner@example.com", "Profile Owner")
    owner_id = ObjectId(owner["id"])
    first_profile = client.get("/api/profiles").json()["active_profile_id"]
    second_profile = client.post("/api/profiles", json={
        "name": "Shared practice",
        "description": "",
        "category": "Civil",
        "image_url": "",
    }).json()["id"]

    client.post("/api/auth/logout")
    junior = signup_and_login(client, "access-junior@example.com", "Access Junior")
    junior_id = ObjectId(junior["id"])
    first_case = _add_case(database, ObjectId(first_profile), owner_id, "Hidden case")
    second_case = _add_case(database, ObjectId(second_profile), owner_id, "Read only case")

    client.post("/api/auth/login", json={
        "email": "access-owner@example.com",
        "password": "correct-horse-battery",
    })
    client.post(f"/api/profiles/{first_profile}/members", json={
        "user_id": junior["id"],
        "case_permission": "no_access",
        "payment_permission": "no_access",
    }).json()
    second_member = client.post(f"/api/profiles/{second_profile}/members", json={
        "user_id": junior["id"],
        "case_permission": "read_only",
        "payment_permission": "read_only",
    }).json()

    # Admin exemption here only bypasses the paid-plan gate; profile permissions
    # continue to decide what this user can see and change.
    next(item for item in database.users.documents if item["_id"] == junior_id)["is_admin"] = True
    client.post("/api/auth/login", json={
        "email": "access-junior@example.com",
        "password": "correct-horse-battery",
    })
    all_cases = client.get("/api/cases", params={"all_profiles": "true"})
    assert all_cases.status_code == 200
    assert {item["id"] for item in all_cases.json()["items"]} == {str(second_case)}
    assert all_cases.json()["items"][0]["can_edit"] is False
    assert str(first_case) not in {item["id"] for item in all_cases.json()["items"]}

    assert client.post(f"/api/profiles/{first_profile}/switch").status_code == 200
    assert client.get("/api/payments").status_code == 403
    assert client.post(f"/api/profiles/{second_profile}/switch").status_code == 200
    assert client.get("/api/payments").status_code == 200
    denied_payment = client.post("/api/payments", json={
        "description": "Unauthorized payment",
        "amount_cents": 1000,
    })
    assert denied_payment.status_code == 403

    # The profile owner can independently grant case and payment write access.
    client.post("/api/auth/login", json={
        "email": "access-owner@example.com",
        "password": "correct-horse-battery",
    })
    update = client.put(
        f"/api/profiles/{second_profile}/team-members/{second_member['id']}",
        json={"case_permission": "read_write", "payment_permission": "read_write"},
    )
    assert update.status_code == 200

    client.post("/api/auth/login", json={
        "email": "access-junior@example.com",
        "password": "correct-horse-battery",
    })
    created_payment = client.post("/api/payments", json={
        "description": "Authorized manual payment",
        "amount_cents": 2500,
    })
    assert created_payment.status_code == 201
    assert created_payment.json()["profile_id"] == second_profile

    edited_case = client.put(f"/api/cases/{second_case}", json={
        "case_name": "Updated by team",
        "client_name": "Case Client",
        "case_number": "LS-2026-TEAM",
        "case_type": "civil",
        "court_name": "District Court",
        "status": "active",
        "hearing_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
        "hearing_timezone": "UTC",
        "notes": "",
    })
    assert edited_case.status_code == 200
    assert edited_case.json()["case_name"] == "Updated by team"

    # Permission revocation blocks the next protected request immediately.
    client.post("/api/auth/login", json={
        "email": "access-owner@example.com",
        "password": "correct-horse-battery",
    })
    revoke = client.delete(
        f"/api/profiles/{second_profile}/team-members/{second_member['id']}"
    )
    assert revoke.status_code == 204
    client.post("/api/auth/login", json={
        "email": "access-junior@example.com",
        "password": "correct-horse-battery",
    })
    revoked_cases = client.get("/api/cases", params={"all_profiles": "true"})
    assert revoked_cases.status_code == 200
    assert str(second_case) not in {item["id"] for item in revoked_cases.json()["items"]}
    assert client.post(f"/api/profiles/{second_profile}/switch").status_code == 404
