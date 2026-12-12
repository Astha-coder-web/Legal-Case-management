from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from bson import ObjectId


def _account(client, email: str, name: str = "Report User") -> dict:
    signup = client.post("/api/auth/signup", json={
        "name": name,
        "email": email,
        "password": "correct-horse-battery",
    })
    assert signup.status_code in (200, 201)
    login = client.post("/api/auth/login", json={
        "email": email,
        "password": "correct-horse-battery",
    })
    assert login.status_code == 200
    return login.json()


def _profile(database, owner_id: ObjectId, name: str = "Main practice") -> ObjectId:
    profile_id = ObjectId()
    database.profiles.documents.append({
        "_id": profile_id,
        "owner_id": owner_id,
        "name": name,
        "deleted_at": None,
    })
    return profile_id


def _case(
    database,
    profile_id: ObjectId,
    owner_id: ObjectId,
    hearing_at: datetime,
    *,
    name: str = "Matter",
    status: str = "active",
    team_access: dict | None = None,
    client_access: dict | None = None,
) -> ObjectId:
    case_id = ObjectId()
    database.cases.documents.append({
        "_id": case_id,
        "user_id": owner_id,
        "owner_id": owner_id,
        "profile_id": profile_id,
        "case_name": name,
        "case_number": "LS-2026-1",
        "client_name": "Jordan Client",
        "case_type": "civil",
        "court_name": "District Court",
        "status": status,
        "hearing_at": hearing_at,
        "hearing_timezone": "Asia/Kolkata",
        "notes": "Bring the signed filing.",
        "team_access": team_access or {},
        "client_access": client_access or {},
        "payment_access": {},
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    })
    return case_id


def test_daily_report_uses_full_configured_local_day_and_pdf(api):
    import fitz

    client, database, _reminders, _bucket = api
    user = _account(client, "daily-report@example.com")
    owner_id = ObjectId(user["id"])
    profile_id = _profile(database, owner_id)
    asyncio.run(database.user_preferences.insert_one({
        "user_id": owner_id,
        "language_preferences": {"time_zone": "Asia/Kolkata"},
    }))

    _case(database, profile_id, owner_id, datetime(2026, 5, 31, 18, 29, 59, tzinfo=timezone.utc), name="Before midnight")
    _case(database, profile_id, owner_id, datetime(2026, 5, 31, 18, 30, tzinfo=timezone.utc), name="At local midnight")
    _case(database, profile_id, owner_id, datetime(2026, 6, 1, 18, 29, 59, 999999, tzinfo=timezone.utc), name="End of local day", status="pending")
    _case(database, profile_id, owner_id, datetime(2026, 6, 1, 18, 30, tzinfo=timezone.utc), name="Next local midnight")

    response = client.get("/api/cases/reports/daily?selected=2026-06-01")
    assert response.status_code == 200
    report = response.json()
    assert [item["case_name"] for item in report["items"]] == ["At local midnight", "End of local day"]
    assert report["range"]["timezone"] == "Asia/Kolkata"
    assert report["range"]["start_utc"] == "2026-05-31T18:30:00+00:00"
    assert report["range"]["end_utc_exclusive"] == "2026-06-01T18:30:00+00:00"
    assert report["summary"]["total_cases"] == 2
    assert report["summary"]["status_counts"] == {"active": 1, "pending": 1}
    assert report["groups"][0]["date"] == "2026-06-01"

    pdf = client.get("/api/cases/reports/daily/pdf?selected=2026-06-01")
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF-")
    document = fitz.open(stream=pdf.content, filetype="pdf")
    pdf_text = "\n".join(page.get_text() for page in document)
    assert "LegalSmart" in pdf_text
    assert "At local midnight" in pdf_text
    assert "Total relevant cases: 2" in pdf_text
    assert "Bring the signed filing" in pdf_text


def test_weekly_monthly_empty_reports_and_filters(api):
    client, database, _reminders, _bucket = api
    user = _account(client, "range-report@example.com")
    owner_id = ObjectId(user["id"])
    profile_id = _profile(database, owner_id)
    _case(database, profile_id, owner_id, datetime(2026, 8, 3, 9, tzinfo=timezone.utc), name="Contract hearing")
    _case(database, profile_id, owner_id, datetime(2026, 8, 7, 9, tzinfo=timezone.utc), name="Other hearing", status="closed")

    weekly = client.get("/api/cases/reports/weekly?selected=2026-08-05")
    assert weekly.status_code == 200
    assert weekly.json()["range"]["start_date"] == "2026-08-03"
    assert weekly.json()["range"]["end_date"] == "2026-08-09"
    assert weekly.json()["summary"]["total_cases"] == 2
    assert len(weekly.json()["groups"]) == 2

    filtered = client.get("/api/cases/reports/monthly?selected=2026-08&status=active&search=contract")
    assert filtered.status_code == 200
    assert [item["case_name"] for item in filtered.json()["items"]] == ["Contract hearing"]
    assert filtered.json()["range"]["start_date"] == "2026-08-01"
    assert filtered.json()["range"]["end_date"] == "2026-08-31"

    empty = client.get("/api/cases/reports/daily?selected=2026-08-20")
    assert empty.status_code == 200
    assert empty.json()["items"] == []
    assert empty.json()["summary"]["total_cases"] == 0
    empty_pdf = client.get("/api/cases/reports/daily/pdf?selected=2026-08-20")
    assert empty_pdf.status_code == 200
    assert empty_pdf.content.startswith(b"%PDF-")


def test_team_and_client_read_write_permissions_are_enforced(api):
    client, database, _reminders, _bucket = api
    owner = _account(client, "profile-owner@example.com")
    owner_id = ObjectId(owner["id"])
    profile_id = _profile(database, owner_id, "Shared practice")
    case_id = _case(database, profile_id, owner_id, datetime(2026, 9, 2, 12, tzinfo=timezone.utc), name="Shared case")

    client.post("/api/auth/logout")
    reader = _account(client, "read-only@example.com", "Read Only")
    reader_id = ObjectId(reader["id"])
    database.profile_invitations.documents.append({
        "_id": ObjectId(), "profile_id": profile_id, "owner_id": owner_id,
        "user_id": reader_id, "email": reader["email"], "status": "active",
        "case_permission": "read_only", "deleted_at": None,
    })
    readonly_report = client.get("/api/cases/reports/daily?selected=2026-09-02")
    assert readonly_report.status_code == 200
    assert readonly_report.json()["items"][0]["can_edit"] is False
    forbidden = client.put(f"/api/cases/{case_id}", json={
        "case_name": "Unauthorized edit", "client_name": "Jordan Client", "hearing_at": "2026-09-02T12:00:00Z",
    })
    assert forbidden.status_code == 403

    client.post("/api/auth/logout")
    case_writer = _account(client, "case-writer@example.com", "Case Writer")
    writer_id = ObjectId(case_writer["id"])
    database.profile_invitations.documents.append({
        "_id": ObjectId(), "profile_id": profile_id, "owner_id": owner_id,
        "user_id": writer_id, "email": case_writer["email"], "status": "active",
        "case_permission": "read_write", "deleted_at": None,
    })
    writer_report = client.get("/api/cases/reports/daily?selected=2026-09-02")
    assert writer_report.status_code == 200
    assert writer_report.json()["items"][0]["can_edit"] is True
    updated = client.put(f"/api/cases/{case_id}", json={
        "case_name": "Updated by team", "client_name": "Jordan Client", "hearing_at": "2026-09-02T12:00:00Z",
        "hearing_timezone": "UTC", "status": "active", "case_type": "civil", "court_name": "District Court",
        "notes": "Updated notes.",
    })
    assert updated.status_code == 200
    assert updated.json()["case_name"] == "Updated by team"

    client.post("/api/auth/logout")
    external_client = _account(client, "jordan.client@example.com", "Jordan Client")
    external_client_id = ObjectId()
    database.clients.documents.append({
        "_id": external_client_id, "user_id": owner_id, "profile_id": profile_id,
        "name": "Jordan Client", "email": external_client["email"], "deleted_at": None,
    })
    stored_case = next(item for item in database.cases.documents if item["_id"] == case_id)
    stored_case["client_access"] = {str(external_client_id): "read_only"}

    client_report = client.get("/api/cases/reports/daily?selected=2026-09-02")
    assert client_report.status_code == 200
    assert client_report.json()["items"][0]["can_edit"] is False
    client_readonly_update = client.put(f"/api/cases/{case_id}", json={
        "case_name": "Unauthorized client edit", "client_name": "Jordan Client", "hearing_at": "2026-09-02T12:00:00Z",
    })
    assert client_readonly_update.status_code == 403

    stored_case["client_access"][str(external_client_id)] = "read_write"
    client_report = client.get("/api/cases/reports/daily?selected=2026-09-02")
    assert client_report.status_code == 200
    assert client_report.json()["items"][0]["can_edit"] is True
    client_update = client.put(f"/api/cases/{case_id}", json={
        "case_name": "Updated by client", "client_name": "Jordan Client", "hearing_at": "2026-09-02T12:00:00Z",
        "hearing_timezone": "UTC", "status": "active", "case_type": "civil", "court_name": "District Court",
        "notes": "Client update.", "team_access": {str(writer_id): "read_only"},
        "client_access": {}, "payment_access": {},
    })
    assert client_update.status_code == 200
    assert client_update.json()["case_name"] == "Updated by client"
    assert "team_access" not in client_update.json()
    assert "client_access" not in client_update.json()
    assert "payment_access" not in client_update.json()
    assert stored_case["client_access"] == {str(external_client_id): "read_write"}
    assert stored_case["team_access"] == {}


def test_report_does_not_reveal_cases_without_profile_or_case_access(api):
    client, database, _reminders, _bucket = api
    owner = _account(client, "private-owner@example.com")
    owner_id = ObjectId(owner["id"])
    profile_id = _profile(database, owner_id, "Private profile")
    _case(database, profile_id, owner_id, datetime(2026, 10, 4, 10, tzinfo=timezone.utc))

    client.post("/api/auth/logout")
    unauthorized = _account(client, "unrelated@example.com", "Unrelated User")
    response = client.get(f"/api/cases/reports/daily?selected=2026-10-04&profile_id={profile_id}")
    assert response.status_code == 404
    all_profiles = client.get("/api/cases/reports/daily?selected=2026-10-04")
    assert all_profiles.status_code == 200
    assert all_profiles.json()["items"] == []
    private_case_id = database.cases.documents[0]["_id"]
    direct_update = client.put(f"/api/cases/{private_case_id}", json={
        "case_name": "Unauthorized", "client_name": "Jordan Client", "hearing_at": "2026-10-04T10:00:00Z",
    })
    assert direct_update.status_code == 404


def test_all_profiles_report_aggregates_authorized_profiles_once(api):
    client, database, _reminders, _bucket = api
    user = _account(client, "multiple-profiles@example.com")
    owner_id = ObjectId(user["id"])
    first_profile = _profile(database, owner_id, "North practice")
    second_profile = _profile(database, owner_id, "South practice")
    _case(database, first_profile, owner_id, datetime(2026, 11, 9, 10, tzinfo=timezone.utc), name="North case")
    _case(database, second_profile, owner_id, datetime(2026, 11, 9, 11, tzinfo=timezone.utc), name="South case")

    all_profiles = client.get("/api/cases/reports/daily?selected=2026-11-09")
    assert all_profiles.status_code == 200
    items = all_profiles.json()["items"]
    assert {item["case_name"] for item in items} == {"North case", "South case"}
    assert {item["profile_name"] for item in items} == {"North practice", "South practice"}
    assert len({item["id"] for item in items}) == 2

    selected = client.get(
        f"/api/cases/reports/daily?selected=2026-11-09&profile_id={first_profile}"
    )
    assert selected.status_code == 200
    assert [item["case_name"] for item in selected.json()["items"]] == ["North case"]
    assert {item["name"] for item in selected.json()["available_profiles"]} == {
        "North practice", "South practice",
    }
