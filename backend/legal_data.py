from __future__ import annotations

import hashlib
import logging
import re
from datetime import date, datetime, time, timezone
from typing import Any, Literal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from bson import ObjectId
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator
from pymongo import ASCENDING, DESCENDING, TEXT

logger = logging.getLogger(__name__)

LEGAL_CATEGORIES = (
    "constitution",
    "criminal-law",
    "civil-law",
    "family-law",
    "property-law",
    "cyber-law",
    "consumer-protection",
    "corporate-law",
    "employment-labour-law",
    "taxation",
    "banking-finance",
    "environmental-law",
    "intellectual-property",
    "other",
)

DATASET_ATTRIBUTION = {
    "name": "Open India Law",
    "publisher": "Vaquill AI",
    "url": "https://github.com/Vaquill-AI/open-india-law",
    "license": "CC BY 4.0",
    "license_url": "https://creativecommons.org/licenses/by/4.0/",
    "notice": (
        "Open India Law is an independent dataset, not a Government of India API. "
        "Verify operative wording against the official source."
    ),
}

_LEGAL_DATE_FIELDS = (
    "bill_introduction_date", "bill_passage_date", "assent_date", "enactment_date",
    "gazette_publication_date", "commencement_date", "commencement_notification_date",
    "effective_from", "effective_to",
)


class LegalDataRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SectionChange(LegalDataRequest):
    section_id: str | None = Field(default=None, max_length=240)
    section_number: str = Field(default="", max_length=80)
    chapter: str = Field(default="", max_length=120)
    section_title: str = Field(default="", max_length=300)
    previous_text: str = Field(default="", max_length=100_000)
    proposed_text: str = Field(default="", max_length=100_000)
    previous_section_text: str | None = Field(default=None, max_length=100_000)
    amended_section_text: str | None = Field(default=None, max_length=100_000)
    current_section_text: str | None = Field(default=None, max_length=100_000)
    section_action: Literal["amended", "added", "replaced", "repealed"] = "amended"
    original_section_text: str | None = Field(default=None, max_length=100_000)
    section_before_amendment: str | None = Field(default=None, max_length=100_000)
    section_after_amendment: str | None = Field(default=None, max_length=100_000)
    change_description: str = Field(default="", max_length=2000)
    context_excerpt: str | None = Field(default=None, max_length=12_000)
    version_number: int | None = Field(default=None, ge=1)
    bill_introduction_date: date | None = None
    bill_passage_date: date | None = None
    assent_date: date | None = None
    enactment_date: date | None = None
    gazette_publication_date: date | None = None
    commencement_date: date | None = None
    commencement_notification_date: date | None = None
    effective_from: date | None = None
    effective_to: date | None = None

    @field_validator("section_number")
    @classmethod
    def clean_section_number(cls, value: str) -> str:
        return value.strip()


class CandidateEditRequest(LegalDataRequest):
    act_id: str | None = Field(default=None, max_length=160)
    act_title: str | None = Field(default=None, max_length=500)
    gazette_number: str | None = Field(default=None, max_length=160)
    amendment_act: str | None = Field(default=None, max_length=500)
    amendment_act_title: str | None = Field(default=None, max_length=500)
    amendment_act_number: str | None = Field(default=None, max_length=120)
    amendment_act_year: int | None = Field(default=None, ge=1700, le=2200)
    related_amendment_act: str | None = Field(default=None, max_length=500)
    bill_introduction_date: date | None = None
    bill_passage_date: date | None = None
    assent_date: date | None = None
    enactment_date: date | None = None
    gazette_publication_date: date | None = None
    commencement_notification_date: date | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    notification_title: str | None = Field(default=None, max_length=500)
    notification_number: str | None = Field(default=None, max_length=160)
    publication_date: date | None = None
    commencement_date: date | None = None
    gazette_part: str | None = Field(default=None, max_length=120)
    gazette_section: str | None = Field(default=None, max_length=120)
    source_url: HttpUrl | None = None
    official_notification_url: HttpUrl | None = None
    official_pdf_url: HttpUrl | None = None
    source_publisher: str | None = Field(default=None, max_length=200)
    source_document_hash: str | None = Field(default=None, max_length=128)
    scheduled_publication_date: datetime | None = None
    affected_sections: list[SectionChange] = Field(default_factory=list, max_length=100)
    review_note: str = Field(default="", max_length=4000)


class CandidateRejectionRequest(LegalDataRequest):
    reason: str = Field(min_length=3, max_length=2000)


class PublicationRequest(LegalDataRequest):
    scheduled_publication_date: datetime | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _legal_today() -> date:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


def _text_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _safe_official_url(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = urlparse(value)
    except ValueError:
        return None
    hostname = (parsed.hostname or "").casefold().rstrip(".")
    is_official = (
        hostname in {"indiacode.gov.in", "egazette.gov.in", "legislative.gov.in"}
        or hostname.endswith(".gov.in")
        or hostname.endswith(".nic.in")
    )
    return value if parsed.scheme == "https" and is_official else None


def _serialise(value: Any) -> Any:
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _serialise(item) for key, item in value.items() if key != "_id"}
    if isinstance(value, list):
        return [_serialise(item) for item in value]
    return value


def _public_law(document: dict[str, Any]) -> dict[str, Any]:
    allowed = (
        "act_id", "title", "short_title", "year", "act_number", "jurisdiction",
        "jurisdiction_type", "state", "ministry", "act_status", "enactment_date",
        "bill_introduction_date", "bill_passage_date", "assent_date",
        "gazette_publication_date", "commencement_date", "commencement_notification_date",
        "effective_from", "effective_to", "publication_date", "last_imported_at",
        "source_url", "source_publisher", "mirror_url", "amendment_count",
        "dataset_version", "last_verified_at", "categories", "category_source",
        "section_count", "record_type", "educational_summary",
    )
    result = {key: _serialise(document[key]) for key in allowed if key in document}
    result["source_is_official"] = bool(_safe_official_url(document.get("source_url")))
    result["id"] = str(document.get("_id", ""))
    return result


def _public_section(document: dict[str, Any]) -> dict[str, Any]:
    allowed = (
        "section_id", "act_id", "chapter", "section_number", "provision_number", "section_title",
        "original_text", "current_text", "original_section_text", "current_section_text", "section_status", "original_section_status", "source_url",
        "source_updated_at", "effective_from", "version", "content_hash",
        "effective_to", "original_effective_from", "original_effective_to", "current_version", "dataset_version", "last_imported_at",
        "last_verified_at", "language_code", "as_of", "historical_snapshot_limit",
        *_LEGAL_DATE_FIELDS,
    )
    result = {key: _serialise(document[key]) for key in allowed if key in document}
    result["source_is_official"] = bool(_safe_official_url(document.get("source_url")))
    result["id"] = str(document.get("_id", ""))
    return result


def _public_version(document: dict[str, Any]) -> dict[str, Any]:
    allowed = (
        "version_key", "act_id", "act_title", "section_id", "section_number",
        "chapter", "section_title", "original_section_text", "previous_section_text",
        "amended_section_text", "current_section_text", "previous_text", "updated_text",
        "section_before_amendment", "section_after_amendment", "previous_hash", "new_hash",
        "change_description", "amendment_description", "amendment_act", "amendment_act_title",
        "amendment_act_number", "amendment_act_year", "related_amendment_act",
        "gazette_number", "gazette_part", "gazette_section", "notification_title",
        "notification_number", "official_notification_url", "official_pdf_url",
        "source_document_hash", "publication_date", "gazette_publication_date",
        "bill_introduction_date", "bill_passage_date", "assent_date", "enactment_date",
        "commencement_date", "commencement_notification_date", "effective_from", "effective_to",
        "version_number", "source_url", "source_publisher", "verification_status",
        "verified_at", "verification_source", "verification_notes",
        "publication_status", "approved_at", "published_at",
        "scheduled_publication_date", "scheduled_by", "scheduled_at", "withdrawn_at", "withdrawal_reason", "activated_at", "version_kind",
        "section_action", "activation_status",
    )
    return {key: _serialise(document[key]) for key in allowed if key in document}


def _admin_version(document: dict[str, Any]) -> dict[str, Any]:
    result = _public_version(document)
    for key in ("verified_by", "approved_by", "published_by", "withdrawn_by"):
        if key in document:
            result[key] = _serialise(document[key])
    return result


def _candidate_for_admin(document: dict[str, Any]) -> dict[str, Any]:
    allowed = (
        "candidate_key", "source_type", "source_url", "source_document_id",
        "act_id", "act_title", "affected_sections", "notification_title", "notification_number",
        "gazette_number", "gazette_part", "gazette_section", "publication_date",
        "gazette_publication_date", "bill_introduction_date", "bill_passage_date",
        "assent_date", "enactment_date", "commencement_date", "commencement_notification_date",
        "effective_from", "effective_to", "amendment_act", "amendment_act_title",
        "amendment_act_number", "amendment_act_year", "related_amendment_act",
        "official_notification_url", "official_pdf_url", "source_publisher", "source_document_hash",
        "verification_status", "verified_by", "verified_at", "verification_source", "verification_notes",
        "publication_status", "approved_by", "approved_at", "published_by", "published_at",
        "scheduled_publication_date", "previous_hash",
        "scheduled_by", "scheduled_at", "withdrawn_by", "withdrawn_at", "withdrawal_reason",
        "new_hash", "extracted_changes", "detection_confidence", "review_status",
        "detected_at", "document_title", "document_text_excerpt", "review_note",
        "reviewed_by", "reviewed_at", "rejection_reason", "dataset_version",
        "proposed_law", "legal_stage_flags", "document_description",
    )
    result = {key: _serialise(document[key]) for key in allowed if key in document}
    result["id"] = str(document.get("_id", ""))
    return result


def _page_meta(total: int, limit: int, offset: int) -> dict[str, int]:
    return {"total": total, "limit": limit, "offset": offset}


async def ensure_legal_data_indexes(database: Any) -> None:
    await database.laws.create_index([("act_id", ASCENDING)], unique=True, name="unique_law_act_id")
    await database.laws.create_index([("jurisdiction_type", ASCENDING), ("state", ASCENDING), ("title", ASCENDING)], name="law_jurisdiction_title")
    await database.laws.create_index([("year", ASCENDING), ("act_number", ASCENDING)], name="law_year_number")
    await database.laws.create_index([("categories", ASCENDING), ("title", ASCENDING)], name="law_categories")
    await database.laws.create_index([("title", TEXT), ("short_title", TEXT), ("search_text", TEXT)], name="law_full_text")

    await database.law_sections.create_index([("section_id", ASCENDING)], unique=True, name="unique_law_section_id")
    await database.law_sections.create_index([("act_id", ASCENDING), ("chapter", ASCENDING), ("section_number", ASCENDING)], name="law_section_navigation")
    await database.law_sections.create_index([("act_id", ASCENDING), ("section_number", ASCENDING)], name="law_section_lookup")
    await database.law_sections.create_index([("section_title", TEXT), ("current_text", TEXT), ("search_text", TEXT)], name="law_section_full_text")

    await database.law_versions.create_index([("version_key", ASCENDING)], unique=True, name="unique_law_version_key")
    await database.law_versions.create_index([("act_id", ASCENDING), ("section_number", ASCENDING), ("effective_from", DESCENDING)], name="law_version_history")
    await database.law_versions.create_index([("verification_status", ASCENDING), ("publication_status", ASCENDING), ("effective_from", ASCENDING)], name="legal_version_publication_queue")
    await database.law_versions.create_index([("act_id", ASCENDING), ("section_number", ASCENDING), ("version_number", ASCENDING)], name="law_version_sequence")

    await database.legal_update_candidates.create_index([("candidate_key", ASCENDING)], unique=True, name="unique_legal_update_candidate")
    await database.legal_update_candidates.create_index([("review_status", ASCENDING), ("detected_at", DESCENDING)], name="legal_update_review_queue")
    await database.legal_update_candidates.create_index([("verification_status", ASCENDING), ("publication_status", ASCENDING), ("detected_at", DESCENDING)], name="legal_update_publication_queue")
    await database.legal_update_candidates.create_index([("act_id", ASCENDING), ("detected_at", DESCENDING)], name="legal_update_by_act")

    await database.legal_update_runs.create_index([("source_name", ASCENDING), ("started_at", DESCENDING)], name="legal_update_run_history")
    await database.legal_update_runs.create_index([("status", ASCENDING), ("started_at", DESCENDING)], name="legal_update_run_status")
    await database.legal_source_state.create_index([("source_name", ASCENDING), ("region", ASCENDING)], unique=True, name="unique_legal_source_region")
    await database.legal_import_runs.create_index([("run_id", ASCENDING)], unique=True, name="unique_legal_import_run")

    # Backfill nullable legal dates and separate statuses without changing source wording.
    for collection in (database.laws, database.law_sections, database.legal_update_candidates, database.law_versions):
        if hasattr(collection, "update_many"):
            for field in _LEGAL_DATE_FIELDS:
                await collection.update_many({field: {"$exists": False}}, {"$set": {field: None}})
    if hasattr(database.law_sections, "update_many"):
        for field in ("original_effective_from", "original_effective_to"):
            await database.law_sections.update_many({field: {"$exists": False}}, {"$set": {field: None}})
    if hasattr(database.legal_update_candidates, "update_many"):
        for review, verification, publication in (
            ("pending", "pending_verification", "pending_approval"),
            ("manual_review", "needs_manual_review", "pending_approval"),
            ("operative", "verified", "published"),
            ("approved_pending_effective", "verified", "approved"),
            ("rejected", "rejected", "rejected"),
        ):
            await database.legal_update_candidates.update_many(
                {"review_status": review, "verification_status": {"$exists": False}},
                {"$set": {"verification_status": verification, "publication_status": publication}},
            )
    if hasattr(database.law_versions, "update_many"):
        for legacy, verification, publication, activation in (
            ("operative", "verified", "published", "operative"),
            ("approved_pending_effective", "verified", "approved", "pending_effective"),
        ):
            await database.law_versions.update_many(
                {"status": legacy, "verification_status": {"$exists": False}},
                {"$set": {"verification_status": verification, "publication_status": publication, "activation_status": activation}},
            )
    nullable_metadata = (
        "notification_title", "notification_number", "gazette_number", "gazette_part", "gazette_section",
        "official_notification_url", "official_pdf_url", "source_publisher", "source_document_hash",
        "related_amendment_act", "amendment_act_title", "amendment_act_number", "amendment_act_year",
        "verification_source", "verification_notes", "approved_by", "approved_at", "published_by", "published_at",
        "scheduled_publication_date", "scheduled_by", "scheduled_at",
    )
    for collection in (database.legal_update_candidates, database.law_versions):
        if hasattr(collection, "update_many"):
            for field in nullable_metadata:
                await collection.update_many({field: {"$exists": False}}, {"$set": {field: None}})

    # Copy the imported baseline and legacy wording aliases into explicit history fields.
    if hasattr(database.law_sections, "find"):
        missing_originals = await database.law_sections.find({"original_section_text": {"$exists": False}}).to_list(length=1_000_000)
        for section in missing_originals:
            await database.law_sections.update_one({"_id": section["_id"]}, {"$set": {"original_section_text": section.get("original_text")}})
        missing_current_aliases = await database.law_sections.find({"current_section_text": {"$exists": False}}).to_list(length=1_000_000)
        for section in missing_current_aliases:
            await database.law_sections.update_one({"_id": section["_id"]}, {"$set": {"current_section_text": section.get("current_text")}})
        missing_original_status = await database.law_sections.find({"original_section_status": {"$exists": False}}).to_list(length=1_000_000)
        for section in missing_original_status:
            await database.law_sections.update_one({"_id": section["_id"]}, {"$set": {"original_section_status": section.get("section_status")}})
    if hasattr(database.law_versions, "find"):
        legacy_versions = await database.law_versions.find({"previous_section_text": {"$exists": False}}).to_list(length=100_000)
        for version in legacy_versions:
            section = await database.law_sections.find_one({"section_id": version.get("section_id")})
            previous_text = version.get("previous_text", "")
            amended_text = version.get("updated_text", "")
            legacy_status = version.get("status")
            source_url = version.get("source_url")
            parsed_source = urlparse(source_url or "")
            prior_count = await database.law_versions.count_documents({
                "act_id": version.get("act_id"), "section_id": version.get("section_id"),
                "effective_from": {"$lt": version.get("effective_from")},
            }) if version.get("effective_from") else 0
            legacy_fields = {
                "original_section_text": (section or {}).get("original_section_text", (section or {}).get("original_text", previous_text)),
                "previous_section_text": previous_text,
                "amended_section_text": amended_text,
                "current_section_text": amended_text,
                "section_before_amendment": previous_text,
                "section_after_amendment": amended_text,
                "amendment_description": version.get("change_description", ""),
                "amendment_act_title": version.get("amendment_act"),
                "related_amendment_act": version.get("amendment_act"),
                "official_notification_url": source_url,
                "official_pdf_url": source_url if parsed_source.path.casefold().endswith(".pdf") else None,
                "version_number": prior_count + 2,
                "version_kind": "amendment",
                "verified_by": version.get("verified_by"),
                "approved_by": version.get("verified_by"),
                "approved_at": version.get("verified_at"),
                "published_by": version.get("verified_by") if legacy_status == "operative" else None,
                "published_at": version.get("activated_at") if legacy_status == "operative" else None,
                "activation_status": "operative" if legacy_status == "operative" else "pending_effective",
            }
            await database.law_versions.update_one({"_id": version["_id"]}, {"$set": legacy_fields})


def _apply_public_filters(
    *,
    q: str,
    jurisdiction: str | None,
    state: str | None,
    category: str | None,
    year_from: int | None,
    year_to: int | None,
    act_status: str | None,
) -> dict[str, Any]:
    clauses: list[dict[str, Any]] = []
    if q.strip():
        terms = list(dict.fromkeys(re.findall(r"[\w]+", q.casefold(), flags=re.UNICODE)))
        if terms:
            # Mongo text search returns documents containing any search term.
            # Use its index to anchor candidates, then require every query term
            # so common words such as "Act" do not flood the result list.
            clauses.append({"$text": {"$search": max(terms, key=len)}})
            for term in terms:
                pattern = rf"\b{re.escape(term)}\b"
                clauses.append({"$or": [
                    {"title": {"$regex": pattern, "$options": "i"}},
                    {"short_title": {"$regex": pattern, "$options": "i"}},
                    {"search_text": {"$regex": pattern, "$options": "i"}},
                ]})
    if jurisdiction:
        clauses.append({"jurisdiction_type": jurisdiction})
    if state:
        clauses.append({"state": {"$regex": f"^{re.escape(state.strip())}$", "$options": "i"}})
    if category:
        clauses.append({"categories": category})
    if year_from is not None or year_to is not None:
        bounds: dict[str, int] = {}
        if year_from is not None:
            bounds["$gte"] = year_from
        if year_to is not None:
            bounds["$lte"] = year_to
        clauses.append({"year": bounds})
    if act_status:
        clauses.append({"act_status": act_status})
    if not clauses:
        return {}
    return clauses[0] if len(clauses) == 1 else {"$and": clauses}


async def _query_public_laws(
    database: Any,
    *,
    q: str,
    jurisdiction: str | None,
    state: str | None,
    category: str | None,
    year_from: int | None,
    year_to: int | None,
    act_status: str | None,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    law_query = _apply_public_filters(
        q=q, jurisdiction=jurisdiction, state=state, category=category,
        year_from=year_from, year_to=year_to, act_status=act_status,
    )
    if not q.strip():
        total = await database.laws.count_documents(law_query)
        records = await database.laws.find(law_query).sort("title", ASCENDING).skip(offset).limit(limit).to_list(length=limit)
        return records, total

    terms = list(dict.fromkeys(re.findall(r"[\w]+", q.casefold(), flags=re.UNICODE)))
    if not terms:
        return [], 0
    metadata_filters = _apply_public_filters(
        q="", jurisdiction=jurisdiction, state=state, category=category,
        year_from=year_from, year_to=year_to, act_status=act_status,
    )
    title_clauses: list[dict[str, Any]] = []
    if terms:
        title_clauses.append({"$text": {"$search": max(terms, key=len)}})
        for term in terms:
            pattern = rf"\b{re.escape(term)}\b"
            title_clauses.append({"$or": [
                {"title": {"$regex": pattern, "$options": "i"}},
                {"short_title": {"$regex": pattern, "$options": "i"}},
            ]})
    if metadata_filters:
        title_clauses.append(metadata_filters)
    title_query = title_clauses[0] if len(title_clauses) == 1 else {"$and": title_clauses}
    title_matches = await database.laws.find(title_query).sort("title", ASCENDING).to_list(length=100_000)
    has_enactment_year = any(term.isdigit() and len(term) == 4 and 1700 <= int(term) <= 2200 for term in terms)
    is_act_name_query = has_enactment_year and any(term in {"act", "acts", "rules", "regulations", "sanhita", "code"} for term in terms)
    if is_act_name_query:
        return title_matches[offset:offset + limit], len(title_matches)

    metadata_matches = await database.laws.find(law_query).sort("title", ASCENDING).to_list(length=100_000)

    section_search_clauses: list[dict[str, Any]] = [{"$text": {"$search": max(terms, key=len)}}] if terms else []
    for term in terms:
        pattern = rf"\b{re.escape(term)}\b"
        section_search_clauses.append({"$or": [
            {"search_text": {"$regex": pattern, "$options": "i"}},
            {"current_text": {"$regex": pattern, "$options": "i"}},
            {"section_title": {"$regex": pattern, "$options": "i"}},
            {"section_number": {"$regex": pattern, "$options": "i"}},
        ]})
    section_search_query = section_search_clauses[0] if len(section_search_clauses) == 1 else {"$and": section_search_clauses}
    matching_act_ids = await database.law_sections.distinct("act_id", section_search_query)
    section_matches: list[dict[str, Any]] = []
    if matching_act_ids:
        section_law_filter = {"act_id": {"$in": matching_act_ids}}
        section_law_query = {"$and": [section_law_filter, metadata_filters]} if metadata_filters else section_law_filter
        section_matches = await database.laws.find(section_law_query).to_list(length=100_000)
    merged: dict[str, tuple[int, dict[str, Any]]] = {}
    for rank, matches in enumerate((title_matches, metadata_matches, section_matches)):
        for law in matches:
            merged.setdefault(law["act_id"], (rank, law))
    records = [
        law
        for _, law in sorted(merged.values(), key=lambda item: (item[0], str(item[1].get("title", "")).casefold()))
    ]
    return records[offset:offset + limit], len(records)


async def _section_snapshot_for_date(database: Any, section: dict[str, Any], as_of: date, *, historical: bool = True) -> dict[str, Any]:
    as_of_at = _date_as_utc(as_of)
    published_candidates = await database.legal_update_candidates.find({"publication_status": "published"}).to_list(length=100_000)
    published_candidate_ids = [item["_id"] for item in published_candidates]
    if not published_candidate_ids:
        versions = []
    else:
        versions = await database.law_versions.find({
            "act_id": section["act_id"], "section_id": section["section_id"],
            "candidate_id": {"$in": published_candidate_ids},
            "verification_status": "verified", "publication_status": "published",
            "effective_from": {"$lte": as_of_at},
        }).sort("effective_from", DESCENDING).limit(1).to_list(length=1)
    section["as_of"] = as_of
    if not versions:
        original_start = _parse_optional_date(section.get("original_effective_from"))
        original_end = _parse_optional_date(section.get("original_effective_to"))
        before_original_start = original_start is not None and as_of_at < original_start
        after_original_end = original_end is not None and as_of_at >= original_end
        section["current_text"] = "" if before_original_start or after_original_end else section.get("original_section_text", section.get("original_text", ""))
        section["current_section_text"] = section["current_text"]
        section["current_version"] = None
        section["effective_from"] = original_start
        section["effective_to"] = original_end
        if before_original_start or after_original_end:
            section["section_status"] = "not_in_force"
        else:
            section["section_status"] = section.get("original_section_status") or "status_unverified"
        if historical:
            section["historical_snapshot_limit"] = "No amendment version is recorded as effective on this date; the imported original is a snapshot, not a complete historical consolidation."
        return section
    version = versions[0]
    expired = version.get("effective_to") is not None and version["effective_to"] <= as_of_at
    section["current_text"] = "" if expired else version.get("amended_section_text", version.get("updated_text", ""))
    section["current_section_text"] = section["current_text"]
    section["current_version"] = version.get("version_key")
    section["effective_from"] = version.get("effective_from")
    section["effective_to"] = version.get("effective_to")
    action = version.get("section_action", "amended")
    section["section_status"] = "not_in_force" if expired else ("repealed" if action == "repealed" else "in_force")
    return section


def create_legal_data_router(
    get_database: Any,
    require_admin: Any,
    require_feature: Any | None = None,
) -> APIRouter:
    dependencies = [Depends(require_feature("all_laws"))] if require_feature else []
    router = APIRouter(tags=["Indian legislation"], dependencies=dependencies)
    database_dependency = Depends(get_database)
    admin_dependency = Depends(require_admin)

    @router.get("/api/laws/categories")
    async def list_law_categories() -> dict[str, Any]:
        return {"items": list(LEGAL_CATEGORIES)}

    @router.get("/api/laws")
    async def list_laws(
        response: Response,
        q: str = Query(default="", max_length=160),
        jurisdiction: Literal["central", "state", "union-territory", "regulator"] | None = None,
        state: str | None = Query(default=None, max_length=80),
        category: str | None = Query(default=None, max_length=60),
        year_from: int | None = Query(default=None, ge=1700, le=2200),
        year_to: int | None = Query(default=None, ge=1700, le=2200),
        act_status: str | None = Query(default=None, max_length=40),
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=100_000),
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        if year_from and year_to and year_from > year_to:
            raise HTTPException(status_code=422, detail="year_from must not be after year_to")
        if category and category not in LEGAL_CATEGORIES:
            raise HTTPException(status_code=422, detail="Unknown legal category")
        response.headers["Cache-Control"] = "private, no-store"
        records, total = await _query_public_laws(
            database,
            q=q,
            jurisdiction=jurisdiction,
            state=state,
            category=category,
            year_from=year_from,
            year_to=year_to,
            act_status=act_status,
            limit=limit,
            offset=offset,
        )
        return {"items": [_public_law(item) for item in records], **_page_meta(total, limit, offset)}

    @router.get("/api/laws/search")
    async def search_laws(
        response: Response,
        q: str = Query(min_length=2, max_length=160),
        jurisdiction: Literal["central", "state", "union-territory", "regulator"] | None = None,
        state: str | None = Query(default=None, max_length=80),
        category: str | None = Query(default=None, max_length=60),
        year_from: int | None = Query(default=None, ge=1700, le=2200),
        year_to: int | None = Query(default=None, ge=1700, le=2200),
        act_status: str | None = Query(default=None, max_length=40),
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=100_000),
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        if year_from and year_to and year_from > year_to:
            raise HTTPException(status_code=422, detail="year_from must not be after year_to")
        if category and category not in LEGAL_CATEGORIES:
            raise HTTPException(status_code=422, detail="Unknown legal category")
        records, total = await _query_public_laws(
            database,
            q=q,
            jurisdiction=jurisdiction,
            state=state,
            category=category,
            year_from=year_from,
            year_to=year_to,
            act_status=act_status,
            limit=limit,
            offset=offset,
        )
        return {"items": [_public_law(item) for item in records], **_page_meta(total, limit, offset)}

    @router.get("/api/laws/central")
    async def list_central_laws(
        response: Response,
        q: str = Query(default="", max_length=160),
        category: str | None = Query(default=None, max_length=60),
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=100_000),
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        records, total = await _query_public_laws(database, q=q, jurisdiction="central", state=None, category=category, year_from=None, year_to=None, act_status=None, limit=limit, offset=offset)
        return {"items": [_public_law(item) for item in records], **_page_meta(total, limit, offset)}

    @router.get("/api/laws/states")
    async def list_state_laws(
        response: Response,
        state: str | None = Query(default=None, max_length=80),
        q: str = Query(default="", max_length=160),
        category: str | None = Query(default=None, max_length=60),
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=100_000),
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        records, total = await _query_public_laws(database, q=q, jurisdiction="state", state=state, category=category, year_from=None, year_to=None, act_status=None, limit=limit, offset=offset)
        return {"items": [_public_law(item) for item in records], **_page_meta(total, limit, offset)}

    @router.get("/api/laws/{act_id}")
    async def get_law(
        act_id: str,
        response: Response,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        law = await database.laws.find_one({"act_id": act_id})
        if not law:
            raise HTTPException(status_code=404, detail="Act not found in the imported legislation library")
        return _public_law(law)

    @router.get("/api/laws/{act_id}/sections")
    async def list_sections(
        act_id: str,
        response: Response,
        q: str = Query(default="", max_length=160),
        chapter: str | None = Query(default=None, max_length=120),
        as_of: date | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0, le=100_000),
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        if not await database.laws.find_one({"act_id": act_id}, {"_id": 1}):
            raise HTTPException(status_code=404, detail="Act not found in the imported legislation library")
        clauses: list[dict[str, Any]] = [{"act_id": act_id}]
        if q.strip():
            clauses.append({"$text": {"$search": q.strip()}})
        if chapter:
            clauses.append({"chapter": chapter})
        query = clauses[0] if len(clauses) == 1 else {"$and": clauses}
        total = await database.law_sections.count_documents(query)
        records = await database.law_sections.find(query).sort([("chapter", ASCENDING), ("section_number", ASCENDING)]).skip(offset).limit(limit).to_list(length=limit)
        snapshot_date = as_of or _legal_today()
        records = [await _section_snapshot_for_date(database, record, snapshot_date, historical=as_of is not None) for record in records]
        if as_of is None:
            for record in records:
                record.pop("as_of", None)
        return {"items": [_public_section(item) for item in records], **_page_meta(total, limit, offset)}

    @router.get("/api/laws/{act_id}/sections/{section_number}")
    async def get_section(
        act_id: str,
        section_number: str,
        response: Response,
        as_of: date | None = Query(default=None),
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        records = await database.law_sections.find({"act_id": act_id, "section_number": section_number}).sort("chapter", ASCENDING).limit(20).to_list(length=20)
        snapshot_date = as_of or _legal_today()
        if not records:
            published_candidates = await database.legal_update_candidates.find({"act_id": act_id, "publication_status": "published"}).to_list(length=100_000)
            if published_candidates:
                added_versions = await database.law_versions.find({
                    "act_id": act_id, "section_number": section_number,
                    "candidate_id": {"$in": [item["_id"] for item in published_candidates]},
                    "verification_status": "verified", "publication_status": "published",
                    "new_section": True, "effective_from": {"$lte": _date_as_utc(snapshot_date)},
                }).sort("effective_from", DESCENDING).limit(1).to_list(length=1)
                if added_versions:
                    version = added_versions[0]
                    records = [{
                        "section_id": version["section_id"], "act_id": act_id,
                        "chapter": version.get("chapter", ""), "section_number": section_number,
                        "section_title": version.get("section_title", ""),
                        "original_text": version.get("original_section_text") or version.get("amended_section_text", ""),
                        "original_section_text": version.get("original_section_text"),
                        "current_text": version.get("amended_section_text", ""),
                        "current_section_text": version.get("amended_section_text", ""),
                        "section_status": "repealed" if version.get("section_action") == "repealed" else "in_force",
                        "effective_from": version.get("effective_from"), "effective_to": version.get("effective_to"),
                        "current_version": version.get("version_key"), "as_of": as_of,
                        "source_url": version.get("source_url"), "source_publisher": version.get("source_publisher"),
                    }]
        if not records:
            raise HTTPException(status_code=404, detail="Section not found")
        records = [await _section_snapshot_for_date(database, section, snapshot_date, historical=as_of is not None) for section in records]
        if as_of is None:
            for record in records:
                record.pop("as_of", None)
        return {"items": [_public_section(item) for item in records], "total": len(records)}

    @router.get("/api/laws/{act_id}/chapters")
    async def list_chapters(
        act_id: str,
        response: Response,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        if not await database.laws.find_one({"act_id": act_id}, {"_id": 1}):
            raise HTTPException(status_code=404, detail="Act not found in the imported legislation library")
        chapters = await database.law_sections.distinct("chapter", {"act_id": act_id})
        chapters = sorted({item for item in chapters if isinstance(item, str) and item.strip()}, key=str.casefold)
        return {"items": chapters, "total": len(chapters)}

    @router.get("/api/laws/{act_id}/history")
    async def get_law_history(
        act_id: str,
        response: Response,
        limit: int = Query(default=50, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=100_000),
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        if not await database.laws.find_one({"act_id": act_id}, {"_id": 1}):
            raise HTTPException(status_code=404, detail="Act not found in the imported legislation library")
        published_candidates = await database.legal_update_candidates.find({"act_id": act_id, "publication_status": "published"}).to_list(length=100_000)
        query = {"act_id": act_id, "candidate_id": {"$in": [item["_id"] for item in published_candidates]}, "verification_status": "verified", "publication_status": "published"}
        total = await database.law_versions.count_documents(query)
        versions = await database.law_versions.find(query).sort("effective_from", DESCENDING).skip(offset).limit(limit).to_list(length=limit)
        return {"items": [_public_version(item) for item in versions], **_page_meta(total, limit, offset)}

    @router.get("/api/law-updates/recent")
    async def recent_law_updates(
        response: Response,
        limit: int = Query(default=20, ge=1, le=100),
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        published_candidates = await database.legal_update_candidates.find({"publication_status": "published"}).to_list(length=100_000)
        versions = await database.law_versions.find({"candidate_id": {"$in": [item["_id"] for item in published_candidates]}, "verification_status": "verified", "publication_status": "published"}).sort("published_at", DESCENDING).limit(limit).to_list(length=limit)
        return {"items": [_public_version(item) for item in versions], "total": len(versions)}

    @router.get("/api/law-updates/status")
    async def law_update_status(
        response: Response,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        states = await database.legal_source_state.find({}).to_list(length=100)
        meta = await database.legal_data_meta.find_one({"key": "dataset"}) or {}
        last_runs = []
        for source_name in ("egazette", "indiacode", "open-india-law"):
            run = await database.legal_update_runs.find_one({"source_name": source_name}, sort=[("started_at", DESCENDING)])
            last_runs.append(_serialise(run) if run else {"source_name": source_name, "status": "not-run"})
        return {
            "attribution": DATASET_ATTRIBUTION,
            "dataset_version": meta.get("version"),
            "dataset_imported_at": _serialise(meta.get("imported_at")),
            "counts": {
                "acts": await database.laws.count_documents({}),
                "sections": await database.law_sections.count_documents({}),
                "pending_candidates": await database.legal_update_candidates.count_documents({"verification_status": {"$in": ["detected", "extracted", "pending_verification", "needs_manual_review"]}}),
                "approved_updates": await database.legal_update_candidates.count_documents({"verification_status": "verified"}),
                "pending_publication_approval": await database.legal_update_candidates.count_documents({"verification_status": "verified", "publication_status": "pending_approval"}),
                "published_updates": await database.legal_update_candidates.count_documents({"publication_status": "published"}),
                "rejected_candidates": await database.legal_update_candidates.count_documents({"verification_status": "rejected"}),
                "failed_runs": await database.legal_update_runs.count_documents({"status": {"$in": ["failed", "partial"]}}),
            },
            "sources": [_serialise(item) for item in states],
            "last_runs": last_runs,
        }

    @router.get("/api/admin/law-updates")
    async def admin_list_candidates(
        review_status: str | None = Query(default=None, max_length=40),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0, le=100_000),
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        query = {"review_status": review_status} if review_status else {}
        total = await database.legal_update_candidates.count_documents(query)
        candidates = await database.legal_update_candidates.find(query).sort("detected_at", DESCENDING).skip(offset).limit(limit).to_list(length=limit)
        return {"items": [_candidate_for_admin(item) for item in candidates], **_page_meta(total, limit, offset)}

    @router.get("/api/admin/law-update-runs")
    async def admin_list_runs(
        limit: int = Query(default=50, ge=1, le=200),
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        runs = await database.legal_update_runs.find({}).sort("started_at", DESCENDING).limit(limit).to_list(length=limit)
        return {"items": [_serialise(item) for item in runs], "total": len(runs)}

    @router.get("/api/admin/laws/{act_id}/amendments")
    async def admin_list_act_amendments(
        act_id: str,
        database: Any = database_dependency,
        user: dict[str, Any] = admin_dependency,
    ) -> dict[str, Any]:
        candidates = await database.legal_update_candidates.find({"act_id": act_id, "verification_status": "verified"}).sort("verified_at", DESCENDING).to_list(length=1000)
        versions = await database.law_versions.find({"act_id": act_id}).sort("effective_from", DESCENDING).to_list(length=5000)
        return {
            "candidates": [_candidate_for_admin(item) for item in candidates],
            "versions": [_admin_version(item) for item in versions],
            "total": len(candidates) + len(versions),
        }

    @router.put("/api/admin/law-updates/{candidate_id}")
    async def edit_candidate(
        candidate_id: str,
        body: CandidateEditRequest,
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        candidate = await _find_candidate(database, candidate_id)
        if candidate.get("verification_status") == "verified" or candidate.get("publication_status") in {"scheduled", "published", "withdrawn"} or candidate.get("review_status") in {"rejected", "operative"}:
            raise HTTPException(status_code=409, detail="Verified or published candidates are immutable")
        fields = body.model_dump(exclude_unset=True)
        for url_field in ("source_url", "official_notification_url", "official_pdf_url"):
            if url_field in fields:
                raw_url = str(fields[url_field]) if fields[url_field] else None
                if raw_url and not _safe_official_url(raw_url):
                    raise HTTPException(status_code=422, detail="Source document URLs must use HTTPS on a Government or NIC domain")
                fields[url_field] = raw_url
        for date_field in _LEGAL_DATE_FIELDS + ("publication_date", "commencement_date", "scheduled_publication_date"):
            if isinstance(fields.get(date_field), (date, datetime)):
                fields[date_field] = _date_as_utc(fields[date_field])
        if "affected_sections" in fields:
            fields["affected_sections"] = [_normalise_change_dates(change.model_dump() if isinstance(change, SectionChange) else change) for change in body.affected_sections]
        fields.update({"review_status": "manual_review", "review_note": body.review_note, "reviewed_by": str(user["_id"]), "reviewed_at": _now()})
        if candidate.get("verification_status") == "needs_manual_review" and candidate.get("publication_status") == "approved":
            fields.update({"publication_status": "pending_approval", "approved_by": None, "approved_at": None})
        await database.legal_update_candidates.update_one({"_id": candidate["_id"]}, {"$set": fields})
        candidate.update(fields)
        return _candidate_for_admin(candidate)

    @router.post("/api/admin/law-updates/{candidate_id}/retry-extraction")
    async def retry_candidate_extraction(
        candidate_id: str,
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        candidate = await _find_candidate(database, candidate_id)
        if candidate.get("verification_status") == "verified" or candidate.get("publication_status") in {"scheduled", "published", "withdrawn"}:
            raise HTTPException(status_code=409, detail="A verified or published candidate cannot be re-extracted")
        from backend.legal_sources import extract_candidate_text, fetch_indiacode_document

        document_text = candidate.get("document_text", "")
        document_hash = candidate.get("new_hash")
        source_url = _safe_official_url(candidate.get("source_url"))
        extraction_error = None
        if not document_text and source_url:
            try:
                import httpx

                async with httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=15.0), follow_redirects=True, headers={"User-Agent": "LegalSmart-LegislationReview/1.0"}) as client:
                    document_text, document_hash, resolved_url = await fetch_indiacode_document(client, source_url)
                source_url = _safe_official_url(resolved_url) or source_url
            except Exception as error:
                extraction_error = f"{type(error).__name__}: {str(error)[:300]}"
        extracted = extract_candidate_text(document_text)
        update = {
            "source_url": source_url,
            "document_text": document_text,
            "new_hash": document_hash,
            "document_text_excerpt": extracted["excerpt"],
            "extracted_changes": extracted["changes"],
            "affected_sections": extracted["affected_sections"],
            "review_status": "manual_review",
            "verification_status": "extracted",
            "legal_stage_flags": extracted["legal_stage_flags"],
            "review_note": f"Source fetch failed: {extraction_error}. Open the official link and verify manually." if extraction_error else "Source text extraction was retried. Verify every proposed change against the original document.",
            "reviewed_by": str(user["_id"]),
            "reviewed_at": _now(),
        }
        await database.legal_update_candidates.update_one({"_id": candidate["_id"]}, {"$set": update})
        candidate.update(update)
        return _candidate_for_admin(candidate)

    @router.post("/api/admin/law-updates/{candidate_id}/manual-verification")
    async def mark_candidate_for_manual_verification(
        candidate_id: str,
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        candidate = await _find_candidate(database, candidate_id)
        if candidate.get("verification_status") == "verified" or candidate.get("publication_status") in {"scheduled", "published", "withdrawn"}:
            raise HTTPException(status_code=409, detail="A verified or published candidate cannot return to manual detection")
        update = {"review_status": "manual_review", "verification_status": "needs_manual_review", "reviewed_by": str(user["_id"]), "reviewed_at": _now()}
        await database.legal_update_candidates.update_one({"_id": candidate["_id"]}, {"$set": update})
        candidate.update(update)
        return _candidate_for_admin(candidate)

    @router.post("/api/admin/law-updates/{candidate_id}/approve")
    async def approve_candidate(
        candidate_id: str,
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        """Verify a candidate; publication remains a separate administrator action."""
        candidate = await _find_candidate(database, candidate_id)
        if candidate.get("verification_status") == "verified" or candidate.get("publication_status") in {"scheduled", "published", "rejected", "withdrawn"}:
            raise HTTPException(status_code=409, detail="Candidate is already verified or closed")
        act_id = candidate.get("act_id")
        source_url = _safe_official_url(candidate.get("official_notification_url") or candidate.get("official_pdf_url") or candidate.get("source_url"))
        changes = candidate.get("affected_sections") or []
        if not act_id or not source_url or not changes:
            raise HTTPException(status_code=422, detail="Assign the Act, official HTTPS source, and complete affected section text before verification")
        verified_changes: list[dict[str, Any]] = []
        for change in changes:
            section_number = str(change.get("section_number", "")).strip()
            proposed_text = str(change.get("proposed_text", change.get("amended_section_text", "")))
            action = change.get("section_action", "amended")
            if not section_number or (not proposed_text and action != "repealed"):
                raise HTTPException(status_code=422, detail="Each verified change needs a section number and complete amended wording")
            section = await database.law_sections.find_one({"act_id": act_id, "section_number": section_number})
            previous_text = str(change.get("previous_text", change.get("previous_section_text", "")))
            if section is None and (previous_text or action != "added"):
                raise HTTPException(status_code=409, detail=f"Section {section_number} is missing from the imported Act")
            if section is not None and action == "added":
                raise HTTPException(status_code=409, detail=f"Section {section_number} already exists; an added provision cannot replace it")
            actual_text = str(section.get("current_text", section.get("original_text", ""))) if section else ""
            if _text_hash(actual_text) != _text_hash(previous_text):
                update = {"review_status": "manual_review", "verification_status": "needs_manual_review", "review_note": f"Section {section_number} changed since this candidate was prepared. Refresh the prior wording before verification."}
                await database.legal_update_candidates.update_one({"_id": candidate["_id"]}, {"$set": update})
                raise HTTPException(status_code=409, detail=f"Section {section_number} no longer matches the candidate's previous wording")
            if _text_hash(actual_text) == _text_hash(proposed_text):
                raise HTTPException(status_code=422, detail=f"Section {section_number} proposed wording is identical to current wording")
            verified_change = dict(change)
            verified_change.update({
                "original_section_text": (section or {}).get("original_section_text", (section or {}).get("original_text")) if section else change.get("original_section_text"),
                "previous_section_text": actual_text,
                "amended_section_text": proposed_text,
                "current_section_text": actual_text,
                "section_before_amendment": actual_text,
                "section_after_amendment": proposed_text,
                "section_action": action,
            })
            verified_changes.append(_normalise_change_dates(verified_change))
        now = _now()
        update = {
            "source_url": source_url, "verification_status": "verified", "verified_by": str(user["_id"]),
            "affected_sections": verified_changes,
            "verified_at": now, "verification_source": candidate.get("official_notification_url") or candidate.get("official_pdf_url") or source_url,
            "verification_notes": candidate.get("review_note", ""),
            "publication_status": candidate.get("publication_status") or "pending_approval", "review_status": "verified",
            "reviewed_by": str(user["_id"]), "reviewed_at": now,
        }
        await database.legal_update_candidates.update_one({"_id": candidate["_id"]}, {"$set": update})
        candidate.update(update)
        return _candidate_for_admin(candidate)

    @router.post("/api/admin/law-updates/{candidate_id}/approve-publication")
    async def approve_candidate_publication(
        candidate_id: str,
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        candidate = await _find_candidate(database, candidate_id)
        if candidate.get("verification_status") != "verified":
            raise HTTPException(status_code=409, detail="Verify the amendment before approving publication")
        if candidate.get("publication_status") != "pending_approval":
            raise HTTPException(status_code=409, detail="Only publication-pending amendments can be approved")
        update = {
            "publication_status": "approved", "approved_by": str(user["_id"]),
            "approved_at": _now(), "review_status": "approved",
        }
        await database.legal_update_candidates.update_one({"_id": candidate["_id"]}, {"$set": update})
        candidate.update(update)
        return _candidate_for_admin(candidate)

    @router.post("/api/admin/law-updates/{candidate_id}/publish")
    async def publish_candidate(
        candidate_id: str,
        body: PublicationRequest,
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        candidate = await _find_candidate(database, candidate_id)
        if candidate.get("verification_status") != "verified":
            raise HTTPException(status_code=409, detail="Only independently verified amendments can be published")
        if candidate.get("publication_status") != "approved":
            raise HTTPException(status_code=409, detail="Candidate must be approved and not already scheduled or published")
        act_id = candidate.get("act_id")
        changes = candidate.get("affected_sections") or []
        source_url = _safe_official_url(candidate.get("official_pdf_url") or candidate.get("source_url"))
        if not act_id or not changes or not source_url:
            raise HTTPException(status_code=422, detail="An Act, affected provisions, and official HTTPS source document are required")
        law = await database.laws.find_one({"act_id": act_id})
        proposed_law = candidate.get("proposed_law") or {}
        if not law and candidate.get("act_title"):
            proposed_law = {**proposed_law, "title": candidate["act_title"]}
        if not law and not proposed_law.get("title"):
            raise HTTPException(status_code=422, detail="Parent Act is missing and no Act title was supplied")
        now = _now()
        scheduled_value = body.scheduled_publication_date or candidate.get("scheduled_publication_date")
        schedule_at = _parse_optional_date(scheduled_value)
        pub_status = "scheduled" if schedule_at and schedule_at > now else "published"
        prepared = []
        for change in changes:
            section_number = str(change.get("section_number", "")).strip()
            proposed_text = str(change.get("proposed_text", change.get("amended_section_text", "")))
            action = change.get("section_action", "amended")
            if not section_number or (not proposed_text and action != "repealed"):
                raise HTTPException(status_code=422, detail="Each version needs a section number and complete amended wording")
            effective_at = _parse_optional_date(change.get("effective_from") or candidate.get("effective_from"))
            if not effective_at:
                note = f"Section {section_number} has no unambiguous, source-supported effective_from date. Do not infer it from assent, Gazette publication, or another legal date."
                await database.legal_update_candidates.update_one({"_id": candidate["_id"]}, {"$set": {"verification_status": "needs_manual_review", "verification_notes": note, "review_status": "manual_review"}})
                raise HTTPException(status_code=422, detail=note)
            effective_to = _parse_optional_date(change.get("effective_to") or candidate.get("effective_to"))
            if effective_to and effective_to <= effective_at:
                note = f"Section {section_number} has an ambiguous effective date interval; legal administrator verification is required."
                await database.legal_update_candidates.update_one({"_id": candidate["_id"]}, {"$set": {"verification_status": "needs_manual_review", "verification_notes": note, "review_status": "manual_review"}})
                raise HTTPException(status_code=422, detail=note)
            section = await database.law_sections.find_one({"act_id": act_id, "section_number": section_number})
            previous_text = str(change.get("previous_text", change.get("previous_section_text", "")))
            new_section = section is None and not previous_text and action == "added"
            if section is None and not new_section:
                raise HTTPException(status_code=409, detail=f"Section {section_number} no longer exists")
            if section is not None and action == "added":
                raise HTTPException(status_code=409, detail=f"Section {section_number} already exists")
            actual = str(section.get("current_text", section.get("original_text", ""))) if section else ""
            if _text_hash(actual) != _text_hash(previous_text):
                raise HTTPException(status_code=409, detail=f"Section {section_number} changed after verification; re-verify before publication")
            if _text_hash(actual) == _text_hash(proposed_text):
                raise HTTPException(status_code=422, detail=f"Section {section_number} amended wording is unchanged")
            section_id = (section or {}).get("section_id") or str(change.get("section_id") or hashlib.sha256(f"{act_id}\0{change.get('chapter', '')}\0{section_number}".encode()).hexdigest())
            prior_count = await database.law_versions.count_documents({"act_id": act_id, "section_id": section_id})
            version_number = 1 if new_section else max(int((section or {}).get("version") or 1), prior_count + 1) + 1
            prepared.append((change, section or {}, section_id, section_number, previous_text, proposed_text, new_section, effective_at, effective_to, version_number))

        version_keys = []
        for change, section, section_id, section_number, previous_text, proposed_text, new_section, effective_at, effective_to, version_number in prepared:
            version_key = f"{candidate['candidate_key']}:{section_id}:{_text_hash(proposed_text)}"
            dates = {field: _to_storage_date(change.get(field) if change.get(field) is not None else candidate.get(field)) for field in _LEGAL_DATE_FIELDS}
            version = {
                "version_key": version_key, "candidate_id": candidate["_id"], "candidate_key": candidate["candidate_key"],
                "act_id": act_id, "act_title": candidate.get("act_title") or (law or {}).get("title") or proposed_law.get("title"),
                "section_id": section_id, "section_number": section_number,
                "chapter": section.get("chapter", change.get("chapter", "")), "section_title": change.get("section_title") or section.get("section_title", ""),
                "original_section_text": section.get("original_section_text", section.get("original_text")) if section else change.get("original_section_text"),
                "previous_section_text": previous_text, "amended_section_text": proposed_text, "current_section_text": proposed_text,
                "previous_text": previous_text, "updated_text": proposed_text,
                "section_before_amendment": previous_text,
                "section_after_amendment": proposed_text,
                "previous_hash": _text_hash(previous_text), "new_hash": _text_hash(proposed_text),
                "change_description": change.get("change_description", ""), "amendment_description": change.get("change_description", ""),
                "amendment_act": candidate.get("amendment_act_title") or candidate.get("amendment_act") or "",
                "amendment_act_title": candidate.get("amendment_act_title") or candidate.get("amendment_act"),
                "amendment_act_number": candidate.get("amendment_act_number"), "amendment_act_year": candidate.get("amendment_act_year"),
                "related_amendment_act": candidate.get("related_amendment_act") or candidate.get("amendment_act_title") or candidate.get("amendment_act"),
                "notification_title": candidate.get("notification_title"), "notification_number": candidate.get("notification_number"),
                "gazette_number": candidate.get("gazette_number"), "gazette_part": candidate.get("gazette_part"), "gazette_section": candidate.get("gazette_section"),
                "official_notification_url": candidate.get("official_notification_url") or source_url, "official_pdf_url": candidate.get("official_pdf_url"),
                "source_document_hash": candidate.get("source_document_hash"),
                "publication_date": _to_storage_date(candidate.get("publication_date")), "source_url": source_url,
                "source_publisher": candidate.get("source_publisher") or _official_publisher(source_url), **dates,
                "effective_from": effective_at, "effective_to": effective_to, "version_number": version_number, "version_kind": "amendment",
                "new_section": new_section, "section_action": change.get("section_action", "amended"),
                "new_law": law is None, "proposed_law": proposed_law if law is None else None,
                "verification_status": "verified", "verified_by": candidate.get("verified_by"), "verified_at": candidate.get("verified_at"),
                "verification_source": candidate.get("verification_source"), "verification_notes": candidate.get("verification_notes"),
                "publication_status": "draft", "approved_by": candidate.get("approved_by"), "approved_at": candidate.get("approved_at"),
                "published_by": None, "published_at": None,
                "scheduled_publication_date": schedule_at, "activation_status": "pending_effective", "created_at": now,
                "scheduled_by": str(user["_id"]) if pub_status == "scheduled" else None,
                "scheduled_at": now if pub_status == "scheduled" else None,
            }
            await database.law_versions.update_one({"version_key": version_key}, {"$setOnInsert": version}, upsert=True)
            version_keys.append(version_key)
        for version_key in version_keys:
            await database.law_versions.update_one({"version_key": version_key}, {"$set": {
                "publication_status": pub_status,
                "published_by": str(user["_id"]) if pub_status == "published" else None,
                "published_at": now if pub_status == "published" else None,
                "scheduled_by": str(user["_id"]) if pub_status == "scheduled" else None,
                "scheduled_at": now if pub_status == "scheduled" else None,
            }})
        update = {
            "publication_status": pub_status, "approved_by": candidate.get("approved_by") or str(user["_id"]),
            "approved_at": candidate.get("approved_at") or now, "published_by": str(user["_id"]) if pub_status == "published" else None,
            "published_at": now if pub_status == "published" else None, "scheduled_publication_date": schedule_at,
            "scheduled_by": str(user["_id"]) if pub_status == "scheduled" else None,
            "scheduled_at": now if pub_status == "scheduled" else None,
            "approved_version_keys": version_keys, "review_status": pub_status,
        }
        await database.legal_update_candidates.update_one({"_id": candidate["_id"]}, {"$set": update})
        activation = await activate_due_law_versions(database, now=now) if pub_status == "published" else None
        return {"id": str(candidate["_id"]), **update, "version_keys": version_keys, "activation": activation}

    @router.post("/api/admin/law-updates/{candidate_id}/reject")
    async def reject_candidate(
        candidate_id: str,
        body: CandidateRejectionRequest,
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        candidate = await _find_candidate(database, candidate_id)
        if candidate.get("publication_status") in {"published", "withdrawn"}:
            raise HTTPException(status_code=409, detail="A published record must be withdrawn through its separate legal record process")
        if candidate.get("verification_status") == "verified" and candidate.get("publication_status") != "pending_approval":
            raise HTTPException(status_code=409, detail="A publication-approved amendment must use the withdrawal action")
        update = {
            "review_status": "rejected", "publication_status": "rejected",
            "rejection_reason": body.reason.strip(), "reviewed_by": str(user["_id"]), "reviewed_at": _now(),
        }
        if candidate.get("verification_status") != "verified":
            update["verification_status"] = "rejected"
        await database.legal_update_candidates.update_one({"_id": candidate["_id"]}, {"$set": update})
        return {"id": str(candidate["_id"]), "review_status": "rejected"}

    @router.post("/api/admin/law-updates/{candidate_id}/withdraw")
    async def withdraw_candidate(
        candidate_id: str,
        body: CandidateRejectionRequest,
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        candidate = await _find_candidate(database, candidate_id)
        if candidate.get("publication_status") not in {"approved", "scheduled", "published"}:
            raise HTTPException(status_code=409, detail="Only publication-approved amendments can be withdrawn")
        versions = await database.law_versions.find({"candidate_id": candidate["_id"]}).to_list(length=1000)
        now = _now()
        if any(version.get("activation_status") == "operative" or (version.get("effective_from") and version["effective_from"] <= now and version.get("publication_status") == "published") for version in versions):
            raise HTTPException(status_code=409, detail="An already effective amendment needs a new legal instrument to change operative wording")
        update = {
            "publication_status": "withdrawn", "review_status": "withdrawn",
            "withdrawn_by": str(user["_id"]), "withdrawn_at": now,
            "withdrawal_reason": body.reason.strip(),
        }
        await database.legal_update_candidates.update_one({"_id": candidate["_id"]}, {"$set": update})
        for version in versions:
            await database.law_versions.update_one({"_id": version["_id"]}, {"$set": update})
        return {"id": str(candidate["_id"]), **update}

    @router.post("/api/admin/law-updates/run-check", status_code=status.HTTP_202_ACCEPTED)
    async def admin_run_source_check(
        background_tasks: BackgroundTasks,
        source: Literal["egazette", "indiacode", "dataset"] = "egazette",
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, str]:
        from backend.jobs.dispatch import run_source_check

        background_tasks.add_task(run_source_check, database, source)
        return {"status": "queued", "source": source}

    return router


def _date_as_utc(value: date | datetime) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return datetime.combine(value, time.min, tzinfo=timezone.utc)


def _parse_optional_date(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _date_as_utc(value)
    if isinstance(value, date):
        return _date_as_utc(value)
    if isinstance(value, str):
        if "T" in value or " " in value:
            try:
                return _date_as_utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
            except ValueError:
                return None
        try:
            parsed = date.fromisoformat(value[:10])
        except ValueError:
            return None
        return _date_as_utc(parsed)
    return None


def _to_storage_date(value: Any) -> datetime | None:
    return _parse_optional_date(value)


def _normalise_change_dates(change: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(change)
    for field in _LEGAL_DATE_FIELDS:
        normalized[field] = _to_storage_date(normalized.get(field))
    return normalized


def _official_publisher(url: str) -> str:
    host = urlparse(url).hostname or "official Government source"
    labels = host.split(".")
    return " ".join(labels[:-2]).replace("-", " ").title() or host


async def _find_candidate(database: Any, candidate_id: str) -> dict[str, Any]:
    try:
        object_id = ObjectId(candidate_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Legal update candidate not found") from None
    candidate = await database.legal_update_candidates.find_one({"_id": object_id})
    if not candidate:
        raise HTTPException(status_code=404, detail="Legal update candidate not found")
    return candidate


async def activate_due_law_versions(database: Any, *, now: datetime | None = None) -> dict[str, int]:
    """Publish scheduled records, then materialize versions whose legal effective date arrived."""
    now = now or _now()
    scheduled_candidates = await database.legal_update_candidates.find({"publication_status": "scheduled"}).to_list(length=100_000)
    scheduled_candidate_ids = [item["_id"] for item in scheduled_candidates]
    scheduled = await database.law_versions.find({"candidate_id": {"$in": scheduled_candidate_ids}, "publication_status": "scheduled", "scheduled_publication_date": {"$lte": now}}).to_list(length=10_000)
    published_candidates: set[Any] = set()
    for version in scheduled:
        await database.law_versions.update_one({"_id": version["_id"]}, {"$set": {
            "publication_status": "published", "published_by": version.get("scheduled_by") or version.get("approved_by"), "published_at": now,
        }})
        published_candidates.add(version.get("candidate_id"))
    for candidate_id in published_candidates:
        if candidate_id:
            await database.legal_update_candidates.update_one({"_id": candidate_id}, {"$set": {
                "publication_status": "published", "published_by": next((item.get("scheduled_by") or item.get("approved_by") for item in scheduled if item.get("candidate_id") == candidate_id), None), "published_at": now, "review_status": "published",
            }})

    published_candidates = await database.legal_update_candidates.find({"publication_status": "published"}).to_list(length=100_000)
    published_candidate_ids = [item["_id"] for item in published_candidates]
    versions = await database.law_versions.find({
        "candidate_id": {"$in": published_candidate_ids},
        "verification_status": "verified", "publication_status": "published",
        "activation_status": "pending_effective", "effective_from": {"$lte": now},
    }).sort("effective_from", ASCENDING).to_list(length=10_000)
    activated = 0
    manual_review = 0
    for version in versions:
        section = await database.law_sections.find_one({"section_id": version["section_id"]})
        if not section and not version.get("new_section"):
            await database.law_versions.update_one({"_id": version["_id"]}, {"$set": {"activation_status": "needs_manual_review", "activation_error": "section missing at effective date"}})
            manual_review += 1
            continue
        current_text = str(section.get("current_text", section.get("original_text", ""))) if section else ""
        if _text_hash(current_text) != version["previous_hash"]:
            await database.law_versions.update_one({"_id": version["_id"]}, {"$set": {"activation_status": "needs_manual_review", "activation_error": "operative wording changed before effective date"}})
            await database.legal_update_candidates.update_one({"_id": version["candidate_id"]}, {"$set": {"activation_note": "Published version no longer matches current wording. Legal administrator review is required."}})
            manual_review += 1
            continue
        if version.get("new_law"):
            proposed_law = version.get("proposed_law") or {}
            law_doc = {
                **proposed_law, "act_id": version["act_id"], "title": version["act_title"],
                "categories": proposed_law.get("categories") or ["other"],
                "category_source": proposed_law.get("category_source") or "administrator verified",
                "section_count": 0, "last_verified_at": now,
            }
            await database.laws.update_one({"act_id": version["act_id"]}, {"$setOnInsert": law_doc}, upsert=True)
        new_text = version.get("amended_section_text", version.get("updated_text", ""))
        action = version.get("section_action", "amended")
        if version.get("new_section"):
            section_doc = {
                "section_id": version["section_id"], "act_id": version["act_id"],
                "chapter": version.get("chapter", ""), "section_number": version["section_number"],
                "section_title": version.get("section_title", ""), "original_text": new_text,
                "original_section_text": new_text, "current_text": new_text,
                "current_section_text": new_text,
                "section_status": "in_force", "original_section_status": "in_force", "source_url": version["source_url"],
                "source_publisher": version["source_publisher"], "effective_from": version["effective_from"],
                "original_effective_from": version["effective_from"], "original_effective_to": version.get("effective_to"),
                "version": version["version_number"], "current_version": version["version_key"],
                "content_hash": version["new_hash"], "last_verified_at": now,
            }
            result = await database.law_sections.update_one({"section_id": version["section_id"]}, {"$setOnInsert": section_doc}, upsert=True)
            if result.upserted_id:
                await database.laws.update_one({"act_id": version["act_id"]}, {"$inc": {"section_count": 1}})
        else:
            # Close the prior legal interval without changing any stored wording.
            prior_versions = await database.law_versions.find({
                "act_id": version["act_id"], "section_id": version["section_id"],
                "verification_status": "verified", "publication_status": "published",
                "effective_from": {"$lt": version["effective_from"]},
            }).to_list(length=10_000)
            for prior in prior_versions:
                prior_end = prior.get("effective_to")
                if prior_end is None or prior_end > version["effective_from"]:
                    await database.law_versions.update_one({"_id": prior["_id"]}, {"$set": {"effective_to": version["effective_from"]}})
            section_update = {
                "current_text": new_text, "current_version": version["version_key"],
                "current_section_text": new_text,
                "effective_from": version["effective_from"], "effective_to": version.get("effective_to"),
                "section_status": "repealed" if action == "repealed" else "in_force",
                "last_verified_at": now, "content_hash": version["new_hash"], "version": version["version_number"],
            }
            result = await database.law_sections.update_one(
                {"_id": section["_id"], "current_text": current_text}, {"$set": section_update},
            )
            if not result.modified_count:
                await database.law_versions.update_one({"_id": version["_id"]}, {"$set": {"activation_status": "needs_manual_review", "activation_error": "section changed during activation"}})
                manual_review += 1
                continue
        await database.law_versions.update_one({"_id": version["_id"]}, {"$set": {"activation_status": "operative", "activated_at": now}})
        await database.laws.update_one({"act_id": version["act_id"]}, {"$set": {"last_verified_at": now}})
        activated += 1
    expired_sections = await database.law_sections.find({"section_status": "in_force", "effective_to": {"$lte": now}}).to_list(length=10_000)
    for section in expired_sections:
        await database.law_sections.update_one({"_id": section["_id"]}, {"$set": {"section_status": "not_in_force"}})
    return {"activated": activated, "published_scheduled": len(scheduled), "manual_review": manual_review}
