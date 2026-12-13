"""Permission-aware case summaries and PDF reports."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from pymongo import ASCENDING

from backend.datetime_utils import validate_iana_timezone
from backend.profiles import permission_level


Period = Literal["daily", "weekly", "monthly"]
DEFAULT_TIME_ZONE = "Asia/Kolkata"
PDF_FONT_PATH = Path(__file__).parent / "fonts" / "NotoSansDevanagari-Regular.ttf"


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _period_dates(period: Period, selected: str) -> tuple[date, date]:
    try:
        if period == "monthly":
            year, month = (int(part) for part in selected.split("-", 1))
            first = date(year, month, 1)
            following_month = date(year + (month == 12), month % 12 + 1, 1)
            return first, following_month
        selected_day = date.fromisoformat(selected)
    except (TypeError, ValueError):
        expected = "YYYY-MM" if period == "monthly" else "YYYY-MM-DD"
        raise HTTPException(422, f"The selected period must use {expected} format.") from None

    if period == "weekly":
        first = selected_day - timedelta(days=selected_day.weekday())
        return first, first + timedelta(days=7)
    return selected_day, selected_day + timedelta(days=1)


def _selected_timezone(preferences: dict[str, Any]) -> tuple[str, ZoneInfo]:
    value = preferences.get("language_preferences", {}).get("time_zone", DEFAULT_TIME_ZONE)
    try:
        name = validate_iana_timezone(value)
        return name, ZoneInfo(name)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        return DEFAULT_TIME_ZONE, ZoneInfo(DEFAULT_TIME_ZONE)


def _permission_from_mapping(mapping: Any, key: str) -> str | None:
    if not isinstance(mapping, dict):
        return None
    value = mapping.get(key)
    return value if isinstance(value, str) and value in {"no_access", "read_only", "read_write"} else None


async def case_access(
    database: Any,
    user: dict[str, Any],
    case: dict[str, Any],
    profile: dict[str, Any],
    *,
    memberships_by_profile: dict[ObjectId, dict[str, Any]],
    clients_by_profile: dict[ObjectId, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Resolve read/write rights from the existing profile and case access maps."""
    profile_id = profile["_id"]
    if profile.get("owner_id") == user["_id"]:
        return {"can_read": True, "can_edit": True, "access_type": "owner"}

    membership = memberships_by_profile.get(profile_id)
    if membership:
        permission = membership.get("case_permission", membership.get("permission", "read_only"))
        if not isinstance(permission, str):
            permission = "no_access"
        override = _permission_from_mapping(case.get("team_access"), str(user["_id"]))
        if override is not None:
            permission = override
        legacy_case_ids = membership.get("case_ids")
        if (
            "case_permission" not in membership
            and isinstance(legacy_case_ids, list)
            and legacy_case_ids
            and case.get("_id") not in legacy_case_ids
        ):
            permission = "no_access"
        level = permission_level(permission)
        return {
            "can_read": level >= 1,
            "can_edit": level >= 2,
            "access_type": "team",
        }

    client_ids = {
        str(client["_id"])
        for client in clients_by_profile.get(profile_id, [])
        if str(client.get("email", "")).strip().casefold()
        == str(user.get("email", "")).strip().casefold()
    }
    client_access = case.get("client_access")
    if isinstance(client_access, dict):
        levels = [
            permission_level(_permission_from_mapping(client_access, client_id))
            for client_id in client_ids
        ]
        level = max(levels, default=0)
        return {
            "can_read": level >= 1,
            "can_edit": level >= 2,
            "access_type": "client",
        }
    return {"can_read": False, "can_edit": False, "access_type": "none"}


async def _report_context(database: Any, user: dict[str, Any]) -> dict[str, Any]:
    email = str(user.get("email", "")).strip().casefold()
    owned_profiles = await database.profiles.find({
        "owner_id": user["_id"],
        "deleted_at": None,
    }).to_list(length=None)
    memberships = await database.profile_invitations.find({
        "$or": [{"user_id": user["_id"]}, {"email": email}],
        "status": {"$in": ["active", "accepted"]},
        "deleted_at": None,
    }).to_list(length=None)
    memberships_by_profile: dict[ObjectId, dict[str, Any]] = {}
    for membership in memberships:
        if membership.get("deleted_at") is not None:
            continue
        if membership.get("status") not in ("active", "accepted"):
            continue
        if (
            membership.get("user_id") == user["_id"]
            or str(membership.get("email", "")).strip().casefold() == email
        ):
            memberships_by_profile[membership["profile_id"]] = membership

    clients = await database.clients.find({
        "email": email,
        "deleted_at": None,
    }).to_list(length=None)
    clients_by_profile: dict[ObjectId, list[dict[str, Any]]] = defaultdict(list)
    for client in clients:
        if str(client.get("email", "")).strip().casefold() == email:
            profile_id = client.get("profile_id")
            if profile_id is not None:
                clients_by_profile[profile_id].append(client)

    profile_ids = {profile["_id"] for profile in owned_profiles}
    profile_ids.update(memberships_by_profile)
    profile_ids.update(clients_by_profile)
    profile_docs = await database.profiles.find({
        "_id": {"$in": list(profile_ids)},
        "deleted_at": None,
    }).to_list(length=None) if profile_ids else []
    profiles = {profile["_id"]: profile for profile in profile_docs}

    preferences = await database.user_preferences.find_one({"user_id": user["_id"]}) or {}
    timezone_name, tz = _selected_timezone(preferences)
    return {
        "profiles": profiles,
        "memberships": memberships_by_profile,
        "clients": clients_by_profile,
        "timezone_name": timezone_name,
        "timezone": tz,
    }


def _matches_text(value: Any, needle: str) -> bool:
    return not needle or needle.casefold() in str(value or "").casefold()


async def _build_report(
    database: Any,
    user: dict[str, Any],
    period: Period,
    selected: str,
    *,
    profile_id: str | None = None,
    client: str = "",
    report_status: str = "all",
    court: str = "",
    case_type: str = "all",
    search: str = "",
    hearing_date: str = "",
) -> dict[str, Any]:
    context = await _report_context(database, user)
    profiles = context["profiles"]
    memberships = context["memberships"]
    clients = context["clients"]
    tz = context["timezone"]
    timezone_name = context["timezone_name"]
    available_profiles = {
        pid: profile for pid, profile in profiles.items()
        if profile.get("owner_id") == user["_id"] or pid in memberships or pid in clients
    }

    if profile_id:
        try:
            selected_profile_id = ObjectId(profile_id)
        except Exception:
            raise HTTPException(404, "Profile not found") from None
        selected_profile = profiles.get(selected_profile_id)
        can_reach_profile = (
            selected_profile is not None
            and (
                selected_profile.get("owner_id") == user["_id"]
                or selected_profile_id in memberships
                or selected_profile_id in clients
            )
        )
        if not can_reach_profile:
            raise HTTPException(404, "Profile not found")
        report_profiles = {selected_profile_id: selected_profile}
    else:
        report_profiles = available_profiles

    first_day, following_day = _period_dates(period, selected)
    start_local = datetime.combine(first_day, time.min, tzinfo=tz)
    end_local = datetime.combine(following_day, time.min, tzinfo=tz)
    start_utc = start_local.astimezone(timezone.utc)
    end_utc = end_local.astimezone(timezone.utc)

    matching_cases: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    if report_profiles:
        candidates = await database.cases.find({
            "profile_id": {"$in": list(report_profiles)},
            "hearing_at": {"$gte": start_utc, "$lt": end_utc},
        }).sort([("hearing_at", ASCENDING), ("_id", ASCENDING)]).to_list(length=None)
        for case in candidates:
            profile = report_profiles.get(case.get("profile_id"))
            if profile is None:
                continue
            access = await case_access(
                database,
                user,
                case,
                profile,
                memberships_by_profile=memberships,
                clients_by_profile=clients,
            )
            if not access["can_read"]:
                continue

            status_value = str(case.get("status", "active")).casefold()
            type_value = str(case.get("case_type", "other")).casefold()
            if report_status != "all" and status_value != report_status.casefold():
                continue
            if case_type != "all" and type_value != case_type.casefold():
                continue
            if not _matches_text(case.get("client_name"), client):
                continue
            if not _matches_text(case.get("court_name"), court):
                continue
            if search and not any(_matches_text(case.get(field), search) for field in (
                "case_name", "case_number", "client_name", "case_type", "case_type_other", "court_name", "status", "notes",
            )):
                continue

            hearing_at = _aware_utc(case["hearing_at"])
            # Keep the half-open boundary explicit; this also protects callers
            # when a lightweight Mongo test double does not combine operators.
            if not start_utc <= hearing_at < end_utc:
                continue
            local_hearing = hearing_at.astimezone(tz)
            local_date = local_hearing.date().isoformat()
            if hearing_date and local_date != hearing_date:
                continue
            matching_cases.append((case, profile, access))

    items = []
    attachment_case_ids = [case["_id"] for case, _profile, _access in matching_cases]
    attachment_docs = await database.attachments.find({
        "case_id": {"$in": attachment_case_ids},
    }).to_list(length=None) if attachment_case_ids else []
    attachments_by_case: dict[ObjectId, list[dict[str, Any]]] = defaultdict(list)
    for attachment in attachment_docs:
        attachments_by_case[attachment["case_id"]].append({
            "id": str(attachment["_id"]),
            "filename": attachment.get("original_filename", "file"),
            "content_type": attachment.get("content_type", "application/octet-stream"),
        })

    for case, profile, access in matching_cases:
        hearing_at = _aware_utc(case["hearing_at"])
        local_hearing = hearing_at.astimezone(tz)
        item = {
            "id": str(case["_id"]),
            "profile_id": str(profile["_id"]),
            "profile_name": profile.get("name", ""),
            "case_name": case.get("case_name", ""),
            "case_number": case.get("case_number", ""),
            "client_name": case.get("client_name", ""),
            "case_type": case.get("case_type", "other"),
            "case_type_other": case.get("case_type_other", ""),
            "court_name": case.get("court_name", ""),
            "status": case.get("status", "active"),
            "hearing_at": hearing_at.isoformat(),
            "hearing_history": [
                {
                    "hearing_at": _aware_utc(entry["hearing_at"]).isoformat(),
                    "note": entry.get("note", ""),
                    "hearing_timezone": entry.get("hearing_timezone", timezone_name),
                }
                for entry in case.get("hearing_history", [])
            ],
            "local_hearing_date": local_hearing.date().isoformat(),
            "local_hearing_time": local_hearing.strftime("%H:%M"),
            "hearing_timezone": timezone_name,
            "entered_hearing_timezone": case.get("hearing_timezone", timezone_name),
            "notes": case.get("notes", ""),
            "created_at": _aware_utc(case["created_at"]).isoformat() if case.get("created_at") else None,
            "updated_at": _aware_utc(case["updated_at"]).isoformat() if case.get("updated_at") else None,
            "attachments": attachments_by_case.get(case["_id"], []),
            "can_edit": access["can_edit"],
        }
        if access["access_type"] == "owner":
            item["team_access"] = case.get("team_access", {})
        items.append(item)

    groups_by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        groups_by_date[item["local_hearing_date"]].append(item)
    groups = [{"date": key, "items": value} for key, value in sorted(groups_by_date.items())]
    status_counts = dict(Counter(str(item["status"]).casefold() for item in items))
    current_utc = datetime.now(timezone.utc)
    upcoming_count = sum(
        1 for item in items
        if str(item["status"]).casefold() != "closed"
        and datetime.fromisoformat(item["hearing_at"]) >= current_utc
    )
    last_day = following_day - timedelta(days=1)
    title = {"daily": "Daily Case Hearing Report", "weekly": "Weekly Case Hearing Report", "monthly": "Monthly Case Hearing Report"}[period]
    return {
        "period": period,
        "title": title,
        "range": {
            "start_date": first_day.isoformat(),
            "end_date": last_day.isoformat(),
            "start_utc": start_utc.isoformat(),
            "end_utc_exclusive": end_utc.isoformat(),
            "timezone": timezone_name,
        },
        "profile_id": profile_id,
        "profile_name": report_profiles[ObjectId(profile_id)].get("name", "") if profile_id else "All Profiles",
        "available_profiles": [
            {"id": str(pid), "name": doc.get("name", "")}
            for pid, doc in sorted(available_profiles.items(), key=lambda entry: str(entry[1].get("name", "")).casefold())
        ],
        "filters": {
            "client": client,
            "status": report_status,
            "court": court,
            "case_type": case_type,
            "search": search,
            "hearing_date": hearing_date,
        },
        "summary": {
            "total_cases": len(items),
            "upcoming_hearings": upcoming_count,
            "status_counts": status_counts,
        },
        "groups": groups,
        "items": items,
    }


def _select_report_cases(report: dict[str, Any], case_ids: list[str] | None) -> dict[str, Any]:
    if case_ids is None:
        return report
    selected = set(case_ids)
    visible = {item["id"] for item in report["items"]}
    if not selected:
        raise HTTPException(422, "Select at least one case for the PDF report.")
    if not selected <= visible:
        raise HTTPException(404, "One or more selected cases are unavailable for this report.")

    items = [item for item in report["items"] if item["id"] in selected]
    groups_by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        groups_by_date[item["local_hearing_date"]].append(item)
    status_counts = dict(Counter(str(item["status"]).casefold() for item in items))
    now = datetime.now(timezone.utc)
    upcoming_count = sum(
        1 for item in items
        if str(item["status"]).casefold() != "closed"
        and datetime.fromisoformat(item["hearing_at"]) >= now
    )
    return {
        **report,
        "items": items,
        "groups": [{"date": day, "items": day_items} for day, day_items in sorted(groups_by_date.items())],
        "summary": {
            "total_cases": len(items),
            "upcoming_hearings": upcoming_count,
            "status_counts": status_counts,
        },
    }


def _pdf_bytes(report: dict[str, Any], generated_at: datetime) -> bytes:
    try:
        import fitz
    except ImportError:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "PDF support is unavailable.") from None

    document = fitz.open()
    page = document.new_page()
    margin = 48
    font_file = str(PDF_FONT_PATH) if PDF_FONT_PATH.is_file() else None
    latin_font = fitz.Font("helv")
    devanagari_font = fitz.Font(fontfile=font_file) if font_file else latin_font

    def runs_for(text: str) -> list[tuple[str, str, Any]]:
        runs: list[tuple[str, str, Any]] = []
        current_name = ""
        current_font: Any = None
        current_text: list[str] = []
        for character in text:
            codepoint = ord(character)
            if latin_font.has_glyph(codepoint):
                font_name, font = "helv", latin_font
            elif font_file and devanagari_font.has_glyph(codepoint):
                font_name, font = "NotoSansDevanagari", devanagari_font
            else:
                font_name, font, character = "helv", latin_font, "?"
            if current_name and font_name != current_name:
                runs.append((current_name, "".join(current_text), current_font))
                current_text = []
            current_name, current_font = font_name, font
            current_text.append(character)
        if current_text:
            runs.append((current_name, "".join(current_text), current_font))
        return runs

    def text_width(text: str, fontsize: float) -> float:
        return sum(font.text_length(run, fontsize=fontsize) for _, run, font in runs_for(text))

    def wrap_text(text: str, width: float, fontsize: float) -> list[str]:
        result: list[str] = []
        for paragraph in text.splitlines() or [""]:
            if not paragraph.split():
                result.append("")
                continue
            current = ""
            for word in paragraph.split():
                chunks = [word]
                if text_width(word, fontsize) > width:
                    chunks = []
                    chunk = ""
                    for character in word:
                        if chunk and text_width(chunk + character, fontsize) > width:
                            chunks.append(chunk)
                            chunk = character
                        else:
                            chunk += character
                    if chunk:
                        chunks.append(chunk)
                for chunk in chunks:
                    candidate = f"{current} {chunk}".strip()
                    if current and text_width(candidate, fontsize) > width:
                        result.append(current)
                        current = chunk
                    else:
                        current = candidate
            if current:
                result.append(current)
        return result

    def write_lines(lines: list[str], y: float, fontsize: float, *, color: tuple[float, float, float]) -> float:
        nonlocal page
        line_height = fontsize * 1.45
        for line in lines:
            if y + line_height > page.rect.height - 60:
                page = document.new_page()
                y = write_header(page, first=False)
            x = margin
            for font_name, run, font in runs_for(line):
                page.insert_text(
                    (x, y + fontsize),
                    run,
                    fontname=font_name,
                    fontfile=font_file if font_name == "NotoSansDevanagari" else None,
                    fontsize=fontsize,
                    color=color,
                )
                x += font.text_length(run, fontsize=fontsize)
            y += line_height
        return y

    def write_header(target_page: Any, *, first: bool) -> float:
        top = 55
        target_page.insert_text((margin, top), "LegalSmart", fontsize=17, fontname="hebo", color=(0.16, 0.20, 0.22))
        target_page.insert_text((margin, top + 24), report["title"], fontsize=14, fontname="hebo", color=(0.62, 0.43, 0.22))
        if first:
            range_info = report["range"]
            generated_local = generated_at.astimezone(ZoneInfo(range_info["timezone"]))
            if report.get("document_type") == "case":
                details = [
                    f"Profile: {report['profile_name']}",
                    f"Generated: {generated_local.strftime('%d %b %Y %H:%M %Z')}",
                ]
            else:
                date_range = range_info["start_date"] if range_info["start_date"] == range_info["end_date"] else f"{range_info['start_date']} to {range_info['end_date']}"
                details = [
                    f"Report period: {date_range} ({range_info['timezone']})",
                    f"Profile: {report['profile_name']}",
                    f"Generated: {generated_local.strftime('%d %b %Y %H:%M %Z')}",
                    f"Total relevant cases: {report['summary']['total_cases']}",
                ]
                client = report.get("filters", {}).get("client")
                if client:
                    details.insert(2, f"Client: {client}")
            detail_lines = [line for detail in details for line in wrap_text(detail, target_page.rect.width - 2 * margin, 9)]
            y = write_lines(detail_lines, top + 35, 9, color=(0.28, 0.31, 0.32))
            page.draw_line(fitz.Point(margin, y + 4), fitz.Point(page.rect.width - margin, y + 4), color=(0.78, 0.77, 0.73), width=0.6)
            return y + 15
        return top + 40

    y = write_header(page, first=True)
    for index, case in enumerate(report["items"], start=1):
        if y + 30 > page.rect.height - 65:
            page = document.new_page()
            y = write_header(page, first=False)
        heading = wrap_text(f"MATTER {index:02d}: {case['case_name']}", page.rect.width - 2 * margin, 12)
        y = write_lines(heading, y, 12, color=(0.62, 0.43, 0.22)) + 2
        fields = [
            f"Client: {case['client_name']}",
            f"Profile: {case['profile_name']}",
            f"Case type: {case.get('case_type_other') or case['case_type']}",
            f"Status: {case['status']}",
            f"Court: {case['court_name'] or 'Not specified'}",
            f"Hearing date and time: {case['local_hearing_date']} at {case['local_hearing_time']} {case['hearing_timezone']}",
            f"Timezone entered for hearing: {case.get('entered_hearing_timezone') or case['hearing_timezone']}",
            "CASE SUMMARY / NOTES:",
            case.get("notes", "").strip() or "No case notes recorded.",
        ]
        if case["case_number"]:
            fields.insert(2, f"Case number: {case['case_number']}")
        hearing_history = (case.get("hearing_history") or []) if report.get("document_type") == "case" else []
        hearing_lines = []
        current_hearing = _aware_utc(datetime.fromisoformat(case["hearing_at"]))
        current_hearing_note = ""
        for entry in hearing_history:
            hearing_at = datetime.fromisoformat(entry["hearing_at"])
            note = str(entry.get("note") or "").strip()
            if _aware_utc(hearing_at) == current_hearing:
                current_hearing_note = note or current_hearing_note
                continue
            hearing_timezone = entry.get("hearing_timezone") or case["hearing_timezone"]
            try:
                local_hearing = hearing_at.astimezone(ZoneInfo(hearing_timezone))
            except (TypeError, ValueError, ZoneInfoNotFoundError):
                local_hearing = hearing_at.astimezone(ZoneInfo(report["range"]["timezone"]))
            hearing_line = f"{local_hearing.strftime('%d %b %Y %H:%M %Z')}"
            if note:
                hearing_line += f" — Note: {note}"
            hearing_lines.append(hearing_line)
        if current_hearing_note:
            fields.append(f"Current hearing note: {current_hearing_note}")
        if hearing_lines:
            fields.extend(["HEARING DATES AND NOTES:", *hearing_lines])
        filenames = [attachment.get("filename", "file") for attachment in case.get("attachments", [])]
        if filenames:
            fields.extend(["ATTACHED DOCUMENTS:", *filenames])
        for key, label in (("created_at", "Record created"), ("updated_at", "Last updated")):
            value = case.get(key)
            if value:
                timestamp = datetime.fromisoformat(value)
                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(tzinfo=timezone.utc)
                fields.append(f"{label}: {timestamp.astimezone(ZoneInfo(report['range']['timezone'])).strftime('%d %b %Y %H:%M %Z')}")
        lines = [line for field in fields for line in wrap_text(field, page.rect.width - 2 * margin, 9.5)]
        if y + 50 > page.rect.height - 65:
            page = document.new_page()
            y = write_header(page, first=False)
        y = write_lines(lines, y, 9.5, color=(0.12, 0.15, 0.16)) + 8
        page.draw_line(
            fitz.Point(margin, y - 3),
            fitz.Point(page.rect.width - margin, y - 3),
            color=(0.88, 0.87, 0.83), width=0.5,
        )

    if not report["items"]:
        write_lines(["No cases matched this report and its filters."], y + 10, 10, color=(0.35, 0.38, 0.39))

    page_count = document.page_count
    for page_number, target_page in enumerate(document, start=1):
        if report.get("document_type") == "case":
            target_page.insert_text(
                (target_page.rect.width / 2 - 57, target_page.rect.height / 2),
                "LegalSmart",
                fontsize=25,
                fontname="hebo",
                color=(0.94, 0.93, 0.91),
                overlay=False,
            )
        target_page.draw_line(
            fitz.Point(margin, target_page.rect.height - 43),
            fitz.Point(target_page.rect.width - margin, target_page.rect.height - 43),
            color=(0.78, 0.77, 0.73), width=0.6,
        )
        target_page.insert_text(
            (target_page.rect.width - margin - 55, target_page.rect.height - 26),
            f"Page {page_number} of {page_count}", fontsize=8, fontname="helv", color=(0.35, 0.38, 0.39),
        )

    result = document.tobytes(garbage=4, deflate=True)
    document.close()
    return result


def _case_pdf_bytes(
    case: dict[str, Any],
    profile_name: str,
    attachments: list[dict[str, Any]],
    timezone_name: str,
    generated_at: datetime,
) -> bytes:
    """Create a branded PDF copy of one case using the shared report layout."""
    def parse_datetime(value: Any) -> datetime | None:
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return None
        return _aware_utc(value) if isinstance(value, datetime) else None

    try:
        timezone_info = ZoneInfo(timezone_name)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        timezone_name = DEFAULT_TIME_ZONE
        timezone_info = ZoneInfo(timezone_name)

    hearing_timezone = str(case.get("hearing_timezone") or timezone_name)
    try:
        hearing_zone = ZoneInfo(hearing_timezone)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        hearing_timezone = timezone_name
        hearing_zone = timezone_info

    hearings: dict[datetime, dict[str, str]] = {}
    for entry in case.get("hearing_history", []) or []:
        if not isinstance(entry, dict):
            continue
        hearing_at = parse_datetime(entry.get("hearing_at"))
        if hearing_at is not None:
            hearings[hearing_at] = {
                "hearing_at": hearing_at.isoformat(),
                "note": str(entry.get("note") or "").strip(),
                "hearing_timezone": str(entry.get("hearing_timezone") or hearing_timezone),
            }

    next_hearing = parse_datetime(case.get("next_hearing_at"))
    if next_hearing is not None:
        next_note = str(case.get("next_hearing_note") or "").strip()
        if next_hearing not in hearings or next_note:
            hearings[next_hearing] = {
                "hearing_at": next_hearing.isoformat(),
                "note": next_note or hearings.get(next_hearing, {}).get("note", ""),
                "hearing_timezone": hearing_timezone,
            }

    current_hearing = parse_datetime(case.get("hearing_at"))
    if current_hearing is not None and current_hearing not in hearings:
        hearings[current_hearing] = {
            "hearing_at": current_hearing.isoformat(),
            "note": str(case.get("next_hearing_note") or "").strip(),
            "hearing_timezone": hearing_timezone,
        }
    elif current_hearing is not None and not hearings[current_hearing].get("note") and case.get("next_hearing_note"):
        hearings[current_hearing]["note"] = str(case["next_hearing_note"]).strip()
    if current_hearing is None:
        current_hearing = datetime.now(timezone.utc)

    local_hearing = current_hearing.astimezone(hearing_zone)
    created_at = parse_datetime(case.get("created_at"))
    updated_at = parse_datetime(case.get("updated_at"))
    report_case = {
        "case_name": case.get("case_name") or "Case record",
        "case_number": case.get("case_number") or "",
        "client_name": case.get("client_name") or "Not specified",
        "profile_name": profile_name or "Not specified",
        "case_type": case.get("case_type") or "other",
        "case_type_other": case.get("case_type_other") or "",
        "court_name": case.get("court_name") or "",
        "status": case.get("status") or "active",
        "hearing_at": current_hearing.isoformat(),
        "local_hearing_date": local_hearing.strftime("%d %b %Y"),
        "local_hearing_time": local_hearing.strftime("%H:%M"),
        "hearing_timezone": hearing_timezone,
        "entered_hearing_timezone": str(case.get("hearing_timezone") or hearing_timezone),
        "hearing_history": [hearings[key] for key in sorted(hearings)],
        "notes": str(case.get("notes") or ""),
        "created_at": created_at.isoformat() if created_at else None,
        "updated_at": updated_at.isoformat() if updated_at else None,
        "attachments": [{"filename": item.get("original_filename") or "file"} for item in attachments],
    }
    generated_local_date = generated_at.astimezone(timezone_info).date().isoformat()
    report = {
        "document_type": "case",
        "title": "Case Record",
        "range": {
            "start_date": generated_local_date,
            "end_date": generated_local_date,
            "timezone": timezone_name,
        },
        "profile_name": profile_name or "Not specified",
        "summary": {"total_cases": 1},
        "items": [report_case],
    }
    return _pdf_bytes(report, generated_at)


def create_case_reports_router(get_database: Any, current_user: Any) -> APIRouter:
    router = APIRouter(tags=["Case Reports"])

    async def report_data(
        period: Period,
        selected: str,
        profile_id: str | None,
        client: str,
        report_status: str,
        court: str,
        case_type: str,
        search: str,
        hearing_date: str,
        database: Any,
        user: dict[str, Any],
    ) -> dict[str, Any]:
        return await _build_report(
            database, user, period, selected,
            profile_id=profile_id,
            client=client,
            report_status=report_status,
            court=court,
            case_type=case_type,
            search=search,
            hearing_date=hearing_date,
        )

    @router.get("/api/cases/{case_id}/pdf")
    async def download_case_pdf(
        case_id: str,
        database: Any = Depends(get_database),
        user: dict[str, Any] = Depends(current_user),
    ) -> Response:
        try:
            case_oid = ObjectId(case_id)
        except Exception:
            raise HTTPException(404, "Case not found") from None

        case = await database.cases.find_one({"_id": case_oid})
        if not case:
            raise HTTPException(404, "Case not found")

        context = await _report_context(database, user)
        profile = context["profiles"].get(case.get("profile_id"))
        if profile is None:
            raise HTTPException(404, "Case not found")
        access = await case_access(
            database,
            user,
            case,
            profile,
            memberships_by_profile=context["memberships"],
            clients_by_profile=context["clients"],
        )
        if not access["can_read"]:
            raise HTTPException(404, "Case not found")

        attachments = await database.attachments.find({"case_id": case_oid}).to_list(length=None)
        content = _case_pdf_bytes(
            case,
            str(profile.get("name") or ""),
            attachments,
            context["timezone_name"],
            datetime.now(timezone.utc),
        )
        return Response(
            content=content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="legalsmart-case-{str(case_oid)[:8]}.pdf"',
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.get("/api/cases/reports/{period}")
    async def get_case_report(
        period: Period,
        selected: str = Query(min_length=7, max_length=10),
        profile_id: str | None = None,
        client: str = Query(default="", max_length=100),
        report_status: str = Query(default="all", alias="status", pattern=r"^(all|active|pending|closed)$"),
        court: str = Query(default="", max_length=160),
        case_type: str = Query(default="all", pattern=r"^(all|criminal|civil|family|corporate|property|labor|consumer|other)$"),
        search: str = Query(default="", max_length=200),
        hearing_date: str = Query(default="", max_length=10),
        database: Any = Depends(get_database),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        return await report_data(
            period, selected, profile_id, client, report_status, court,
            case_type, search, hearing_date, database, user,
        )

    @router.get("/api/cases/reports/{period}/pdf")
    async def download_case_report(
        period: Period,
        selected: str = Query(min_length=7, max_length=10),
        profile_id: str | None = None,
        client: str = Query(default="", max_length=100),
        report_status: str = Query(default="all", alias="status", pattern=r"^(all|active|pending|closed)$"),
        court: str = Query(default="", max_length=160),
        case_type: str = Query(default="all", pattern=r"^(all|criminal|civil|family|corporate|property|labor|consumer|other)$"),
        search: str = Query(default="", max_length=200),
        hearing_date: str = Query(default="", max_length=10),
        case_ids: list[str] | None = Query(default=None),
        database: Any = Depends(get_database),
        user: dict[str, Any] = Depends(current_user),
    ) -> Response:
        report = await report_data(
            period, selected, profile_id, client, report_status, court,
            case_type, search, hearing_date, database, user,
        )
        report = _select_report_cases(report, case_ids)
        content = _pdf_bytes(report, datetime.now(timezone.utc))
        suffix = selected.replace("-", "")
        filename = f"legalsmart-{period}-{suffix}.pdf"
        return Response(
            content=content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return router
