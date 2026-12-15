from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
import sys
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv
from pymongo import AsyncMongoClient, UpdateOne

from backend.legal_data import DATASET_ATTRIBUTION, ensure_legal_data_indexes

load_dotenv(Path(__file__).with_name(".env"))
logger = logging.getLogger("legal_import")
UPSTREAM_INDEX_URL = "https://oss-data-in.vaquill.ai/index.json"
UPSTREAM_BASE = "https://oss-data-in.vaquill.ai"
DEFAULT_CACHE = Path(__file__).with_name("data") / "open-india-law"
DEFAULT_REPORT_DIR = Path(__file__).with_name("reports")
ALLOWED_DATA_FILE = re.compile(r"^in_[a-z0-9-]+_(?:legislation|regulations)\.parquet$")
UNION_TERRITORIES = {
    "andaman and nicobar islands", "andaman-nicobar", "chandigarh", "dadra and nagar haveli",
    "dadra-nagar-haveli", "daman and diu", "delhi", "jammu and kashmir", "jammu-kashmir",
    "ladakh", "lakshadweep", "puducherry",
}


class ImportErrorSafe(RuntimeError):
    pass


def _provision_locator(text: str, section_number: str) -> str:
    """Read a nested provision label from the source heading when available."""
    match = re.search(
        r"\b(?:section|article|rule|regulation)\s+([\w./-]+(?:\([^)]*\))*)\s*:",
        text[:1200],
        re.IGNORECASE,
    )
    if not match:
        return section_number
    locator = match.group(1).strip()
    parent = re.split(r"\(", locator, maxsplit=1)[0]
    return locator if parent.casefold() == section_number.casefold() else section_number


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def normalize_source_record(
    record: dict[str, Any],
    *,
    filename: str,
    dataset_version: str,
    imported_at: datetime,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Map the published one-row-per-provision schema without changing statutory text."""
    act_id = str(record.get("act_id") or "").strip()
    title = str(record.get("title") or record.get("short_title") or "").strip()
    if not act_id or not title:
        raise ValueError("record is missing required act_id or title")

    row_state = str(record.get("state") or record.get("jurisdiction") or "central").strip()
    state_key = re.sub(r"\s+", " ", row_state.casefold())
    record_type = "regulation" if filename.endswith("_regulations.parquet") else "legislation"
    if record_type == "regulation":
        jurisdiction_type = "regulator"
    elif state_key == "central":
        jurisdiction_type = "central"
    elif state_key in UNION_TERRITORIES:
        jurisdiction_type = "union-territory"
    else:
        jurisdiction_type = "state"

    source_url = _as_text(record.get("source_url"))
    mirror_url = _as_text(record.get("mirror_url"))
    categories = classify_categories(title, _as_text(record.get("short_title")))
    search_text = " ".join(
        value for value in (
            title,
            _as_text(record.get("short_title")),
            row_state,
            _as_text(record.get("ministry")),
            _as_text(record.get("act_number")),
            _as_text(record.get("section_number")),
            _as_text(record.get("section_title")),
        ) if value
    )
    law = {
        "act_id": act_id,
        "title": title,
        "short_title": _as_text(record.get("short_title")) or title,
        "year": _as_int(record.get("year")),
        "act_number": _first_text(record, "act_number", "act_no", "number"),
        "jurisdiction": row_state,
        "jurisdiction_type": jurisdiction_type,
        "state": row_state if jurisdiction_type in {"state", "union-territory"} else "",
        "ministry": _as_text(record.get("ministry")),
        "act_status": _first_text(record, "act_status", "status"),
        "bill_introduction_date": _source_legal_date(record.get("bill_introduction_date")),
        "bill_passage_date": _source_legal_date(record.get("bill_passage_date")),
        "assent_date": _source_legal_date(record.get("assent_date")),
        "enactment_date": _source_legal_date(record.get("enactment_date", record.get("date_enacted"))),
        "gazette_publication_date": _source_legal_date(record.get("gazette_publication_date", record.get("publication_date", record.get("published_date")))),
        "publication_date": _source_legal_date(record.get("publication_date", record.get("published_date"))),
        "commencement_date": _source_legal_date(record.get("commencement_date")),
        "commencement_notification_date": _source_legal_date(record.get("commencement_notification_date")),
        "effective_from": _source_legal_date(record.get("effective_from")),
        "effective_to": _source_legal_date(record.get("effective_to")),
        "source_url": source_url,
        "source_publisher": _as_text(record.get("source_publisher")),
        "mirror_url": mirror_url,
        "educational_summary": _as_text(record.get("educational_summary")),
        "amendment_count": _as_int(record.get("amendment_count")),
        "dataset_version": dataset_version,
        "last_imported_at": imported_at,
        "last_verified_at": None,
        "categories": categories,
        "category_source": "title-keyword suggestion; not an official legal taxonomy",
        "record_type": record_type,
        "section_count": 0,
        "search_text": search_text,
        "source_dataset": "Open India Law",
        "source_license": "CC BY 4.0",
        "source_record": _mongo_safe(record),
    }

    section_number = _as_text(record.get("section_number"))
    original_text = _as_text(record.get("text"))
    section = None
    if section_number and original_text:
        chapter = _as_text(record.get("chapter"))
        section_title = _as_text(record.get("section_title"))
        provision_number = _provision_locator(original_text, section_number)
        row_id = _first_text(record, "chunk_id", "section_id", "provision_id", "record_id")
        # Upstream row IDs are not globally unique: IDs such as "section-1"
        # recur across Acts and jurisdictions. Chunk IDs distinguish nested
        # provisions with the same parent section number; scope them to the Act.
        section_identity = f"{act_id}\0{chapter}\0{section_number}\0{row_id or provision_number}"
        section_id = sha256_bytes(section_identity.encode("utf-8"))
        section_hash = sha256_bytes(original_text.encode("utf-8"))
        section = {
            "section_id": section_id,
            "act_id": act_id,
            "chapter": chapter,
            "section_number": section_number,
            "provision_number": provision_number,
            "section_title": section_title,
            "original_text": original_text,
            "original_section_text": original_text,
            "current_text": original_text,
            "current_section_text": original_text,
            "section_status": _first_text(record, "section_status", "status"),
            "original_section_status": _first_text(record, "section_status", "status"),
            "source_url": source_url,
            "source_publisher": law["source_publisher"],
            "mirror_url": mirror_url,
            "source_updated_at": _first_text(record, "source_updated_at", "updated_at"),
            "bill_introduction_date": _source_legal_date(record.get("bill_introduction_date")),
            "bill_passage_date": _source_legal_date(record.get("bill_passage_date")),
            "assent_date": _source_legal_date(record.get("assent_date")),
            "enactment_date": _source_legal_date(record.get("enactment_date", record.get("date_enacted"))),
            "gazette_publication_date": _source_legal_date(record.get("gazette_publication_date", record.get("publication_date", record.get("published_date")))),
            "commencement_date": _source_legal_date(record.get("commencement_date")),
            "commencement_notification_date": _source_legal_date(record.get("commencement_notification_date")),
            "effective_from": _source_legal_date(record.get("effective_from")),
            "effective_to": _source_legal_date(record.get("effective_to")),
            "original_effective_from": _source_legal_date(record.get("effective_from")),
            "original_effective_to": _source_legal_date(record.get("effective_to")),
            "version": 1,
            "content_hash": section_hash,
            "dataset_version": dataset_version,
            "last_imported_at": imported_at,
            "last_verified_at": None,
            "language_code": _as_text(record.get("language_code")) or "en",
            "search_text": " ".join(value for value in (title, chapter, section_number, provision_number, section_title, original_text) if value),
            "source_dataset": "Open India Law",
            "source_license": "CC BY 4.0",
            "source_record": _mongo_safe(record),
        }
    return law, section


def classify_categories(title: str, short_title: str = "") -> list[str]:
    text = f"{title} {short_title}".casefold()
    rules = (
        ("constitution", ("constitution of india", "constitution (")),
        ("criminal-law", ("criminal", "penal code", "police", "offence", "offense", "prosecution", "prisons", "bharatiya nyaya")),
        ("family-law", ("marriage", "divorce", "adoption", "maintenance", "succession", "guardians", "family court")),
        ("property-law", ("property", "land acquisition", "transfer of property", "registration act", "tenancy")),
        ("cyber-law", ("information technology", "cyber", "data protection", "digital personal data")),
        ("consumer-protection", ("consumer protection", "consumer", "food safety")),
        ("corporate-law", ("companies act", "insolvency", "competition act", "limited liability", "corporate")),
        ("employment-labour-law", ("labour", "labor", "wages", "industrial disputes", "provident fund", "employee", "employment")),
        ("taxation", ("income-tax", "income tax", "goods and services tax", "customs", "tax", "gst")),
        ("banking-finance", ("banking", "reserve bank", "securities", "insurance", "finance", "payment and settlement")),
        ("environmental-law", ("environment", "forest", "wildlife", "pollution", "water (prevention", "air (prevention")),
        ("intellectual-property", ("copyright", "patent", "trade marks", "trademarks", "designs act", "geographical indications")),
        ("civil-law", ("civil procedure", "arbitration", "contract", "evidence act", "specific relief", "limitation act")),
    )
    categories = [category for category, needles in rules if any(needle in text for needle in needles)]
    return categories or ["other"]


def _as_text(value: Any) -> str:
    return value if isinstance(value, str) else (str(value) if value is not None else "")


def _source_legal_date(value: Any) -> datetime | None:
    """Parse only a date explicitly present in the source record; unknown stays null."""
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time(), tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        candidate = value.strip()
        try:
            parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed_date = date.fromisoformat(candidate[:10])
            except ValueError:
                return None
            return datetime.combine(parsed_date, datetime.min.time(), tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def _first_text(record: dict[str, Any], *names: str) -> str:
    for name in names:
        value = _as_text(record.get(name)).strip()
        if value:
            return value
    return ""


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _mongo_safe(value: Any) -> Any:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key).replace(".", "_"): _mongo_safe(item) for key, item in value.items() if not str(key).startswith("$")}
    if isinstance(value, list):
        return [_mongo_safe(item) for item in value]
    if isinstance(value, tuple):
        return [_mongo_safe(item) for item in value]
    return value


async def fetch_latest_manifest(client: httpx.AsyncClient) -> tuple[dict[str, Any], bytes]:
    response = await client.get(UPSTREAM_INDEX_URL)
    response.raise_for_status()
    if (urlparse(str(response.url)).hostname or "").casefold() != "oss-data-in.vaquill.ai":
        raise ImportErrorSafe("Open India Law manifest redirected outside the verified dataset host")
    raw = response.content
    try:
        manifest = response.json()
    except ValueError as error:
        raise ImportErrorSafe("Open India Law returned an unreadable dataset manifest") from error
    version = manifest.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"v\d{4}\.\d{2}(?:\.\d+)?", version):
        raise ImportErrorSafe("The upstream manifest has no valid published snapshot version")
    if manifest.get("license_data") != "CC-BY-4.0":
        raise ImportErrorSafe("The dataset licence changed; review it before importing")
    return manifest, raw


async def fetch_checksum_catalog(
    client: httpx.AsyncClient,
    version: str,
    *,
    seen: set[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    seen = set() if seen is None else seen
    if version in seen:
        raise ImportErrorSafe("The upstream checksum manifest has a revision cycle")
    seen.add(version)
    response = await client.get(f"{UPSTREAM_BASE}/{version}/SHA256SUMS.json")
    response.raise_for_status()
    if (urlparse(str(response.url)).hostname or "").casefold() != "oss-data-in.vaquill.ai":
        raise ImportErrorSafe("Open India Law checksum manifest redirected outside the verified dataset host")
    raw = response.content
    try:
        payload = response.json()
    except ValueError as error:
        raise ImportErrorSafe(f"Checksum manifest for {version} is unreadable") from error
    if payload.get("version") != version or not isinstance(payload.get("files"), dict):
        raise ImportErrorSafe(f"Checksum manifest version does not match {version}")
    catalog = dict(payload["files"])
    hashes = {version: sha256_bytes(raw)}
    parent = payload.get("supersedes")
    if isinstance(parent, str) and parent.startswith("v"):
        parent_catalog, parent_hashes = await fetch_checksum_catalog(client, parent, seen=seen)
        hashes.update(parent_hashes)
        for filename, metadata in parent_catalog.items():
            catalog.setdefault(filename, metadata)
    return catalog, hashes


def selected_dataset_files(manifest: dict[str, Any], *, collection: str) -> list[dict[str, Any]]:
    files = manifest.get("files")
    if not isinstance(files, list):
        raise ImportErrorSafe("The upstream manifest contains no file list")
    selected = []
    expected_suffixes = {"legislation": "_legislation.parquet", "regulations": "_regulations.parquet"}
    for item in files:
        if not isinstance(item, dict):
            continue
        filename = item.get("file")
        if not isinstance(filename, str) or not ALLOWED_DATA_FILE.fullmatch(filename):
            continue
        if collection != "both" and not filename.endswith(expected_suffixes[collection]):
            continue
        url = item.get("url")
        parsed = urlparse(url or "")
        if parsed.scheme != "https" or parsed.hostname != "oss-data-in.vaquill.ai":
            raise ImportErrorSafe(f"Unexpected dataset file URL for {filename}")
        selected.append({**item, "file": filename})
    if not selected:
        raise ImportErrorSafe(f"The upstream snapshot contains no {collection} files")
    return sorted(selected, key=lambda item: item["file"])


async def download_verified_file(
    client: httpx.AsyncClient,
    item: dict[str, Any],
    checksums: dict[str, dict[str, Any]],
    target: Path,
) -> dict[str, Any]:
    filename = item["file"]
    checksum = checksums.get(filename)
    if not isinstance(checksum, dict) or not re.fullmatch(r"[a-f0-9]{64}", str(checksum.get("sha256", ""))):
        raise ImportErrorSafe(f"No published SHA-256 checksum is available for {filename}")
    expected_hash = checksum["sha256"]
    expected_bytes = int(checksum.get("bytes", item.get("bytes", 0)) or 0)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and target.stat().st_size == expected_bytes:
        existing_hash = await asyncio.to_thread(_file_hash, target)
        if existing_hash == expected_hash:
            return {"file": filename, "bytes": expected_bytes, "sha256": existing_hash, "cached": True}

    partial = target.with_suffix(target.suffix + ".part")
    offset = partial.stat().st_size if partial.exists() else 0
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    async with client.stream("GET", item["url"], headers=headers) as response:
        response.raise_for_status()
        append = offset > 0 and response.status_code == 206
        if not append:
            offset = 0
        mode = "ab" if append else "wb"
        with partial.open(mode) as output:
            async for chunk in response.aiter_bytes(1024 * 1024):
                output.write(chunk)
    if expected_bytes and partial.stat().st_size != expected_bytes:
        raise ImportErrorSafe(f"Downloaded size for {filename} does not match the published manifest")
    actual_hash = await asyncio.to_thread(_file_hash, partial)
    if actual_hash != expected_hash:
        raise ImportErrorSafe(f"SHA-256 verification failed for {filename}")
    partial.replace(target)
    return {"file": filename, "bytes": expected_bytes, "sha256": actual_hash, "cached": False}


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def _candidate_for_section_update(
    database: Any,
    *,
    source_version: str,
    law: dict[str, Any],
    section: dict[str, Any],
    previous_text: str,
    proposed_text: str,
    source_url: str,
    record_type: str,
) -> None:
    from backend.legal_data import _text_hash

    previous_hash = _text_hash(previous_text)
    new_hash = _text_hash(proposed_text)
    candidate_key = f"dataset:{source_version}:{section['section_id']}:{new_hash}"
    candidate = {
        "candidate_key": candidate_key,
        "source_type": "open-india-law",
        "source_url": source_url,
        "source_document_id": section["section_id"],
        "act_id": law["act_id"],
        "act_title": law["title"],
        "affected_sections": [{
            "section_number": section["section_number"],
            "section_id": section["section_id"],
            "chapter": section.get("chapter", ""),
            "section_title": section.get("section_title", ""),
            "previous_text": previous_text,
            "proposed_text": proposed_text,
            "original_section_text": section.get("original_section_text", section.get("original_text")),
            "section_before_amendment": previous_text,
            "section_after_amendment": proposed_text,
            **{field: None for field in ("bill_introduction_date", "bill_passage_date", "assent_date", "enactment_date", "gazette_publication_date", "commencement_date", "commencement_notification_date", "effective_from", "effective_to")},
            "change_description": "Snapshot difference; verify against the official Gazette and India Code.",
        }],
        "previous_hash": previous_hash,
        "new_hash": new_hash,
        "detection_confidence": "dataset-diff",
        "review_status": "manual_review",
        "verification_status": "needs_manual_review",
        "publication_status": "pending_approval",
        "bill_introduction_date": None,
        "bill_passage_date": None,
        "assent_date": None,
        "enactment_date": None,
        "gazette_publication_date": None,
        "commencement_date": None,
        "commencement_notification_date": None,
        "effective_from": None,
        "effective_to": None,
        "notification_title": None,
        "notification_number": None,
        "gazette_number": None,
        "gazette_part": None,
        "gazette_section": None,
        "official_notification_url": None,
        "official_pdf_url": None,
        "source_publisher": "Open India Law snapshot",
        "source_document_hash": None,
        "amendment_act_title": None,
        "amendment_act_number": None,
        "amendment_act_year": None,
        "related_amendment_act": None,
        "detected_at": datetime.now(timezone.utc),
        "document_title": law["title"],
        "review_note": "Dataset snapshot difference only. Confirm the official instrument and commencement before approval.",
        "dataset_version": source_version,
        "record_type": record_type,
    }
    if not candidate["source_url"]:
        candidate["source_url"] = None
    await database.legal_update_candidates.update_one(
        {"candidate_key": candidate_key},
        {"$setOnInsert": candidate},
        upsert=True,
    )


async def process_record(
    database: Any | None,
    record: dict[str, Any],
    *,
    filename: str,
    dataset_version: str,
    imported_at: datetime,
    update_mode: bool,
) -> dict[str, int]:
    law, section = normalize_source_record(record, filename=filename, dataset_version=dataset_version, imported_at=imported_at)
    stats = {"valid": 1, "laws_new": 0, "sections_new": 0, "unchanged": 0, "candidates": 0}
    if database is None:
        stats["sections_new"] = int(section is not None)
        return stats

    existing_law = await database.laws.find_one({"act_id": law["act_id"]})
    existing_section = await database.law_sections.find_one({"section_id": section["section_id"]}) if section else None
    if not existing_law and not update_mode:
        result = await database.laws.update_one({"act_id": law["act_id"]}, {"$setOnInsert": law}, upsert=True)
        stats["laws_new"] += int(result.upserted_id is not None)
    elif not existing_law and update_mode:
        await _candidate_for_new_law(database, law, section, dataset_version)
        stats["candidates"] += 1
        return stats

    if not section:
        return stats
    if existing_section:
        old_text = str(existing_section.get("current_text", existing_section.get("original_text", "")))
        if old_text == section["current_text"]:
            stats["unchanged"] += 1
            return stats
        if database is not None:
            parent_law = existing_law or await database.laws.find_one({"act_id": law["act_id"]}) or law
            await _candidate_for_section_update(
                database,
                source_version=dataset_version,
                law=parent_law,
                section=section,
                previous_text=old_text,
                proposed_text=section["current_text"],
                source_url=section.get("source_url", ""),
                record_type=law["record_type"],
            )
            stats["candidates"] += 1
        return stats

    if update_mode:
        parent_law = existing_law or law
        await _candidate_for_section_update(
            database,
            source_version=dataset_version,
            law=parent_law,
            section=section,
            previous_text="",
            proposed_text=section["current_text"],
            source_url=section.get("source_url", ""),
            record_type=law["record_type"],
        )
        stats["candidates"] += 1
        return stats

    result = await database.law_sections.update_one({"section_id": section["section_id"]}, {"$setOnInsert": section}, upsert=True)
    stats["sections_new"] += int(result.upserted_id is not None)
    await database.laws.update_one({"act_id": law["act_id"]}, {"$inc": {"section_count": int(result.upserted_id is not None)}})
    return stats


async def process_initial_batch(
    database: Any | None,
    records: list[dict[str, Any]],
    *,
    filename: str,
    dataset_version: str,
    imported_at: datetime,
    first_row_number: int,
) -> dict[str, Any]:
    """Validate and upsert an initial-import batch with idempotent bulk operations."""
    laws_by_act: dict[str, dict[str, Any]] = {}
    sections_by_id: dict[str, dict[str, Any]] = {}
    section_act_ids: dict[str, str] = {}
    errors: list[dict[str, Any]] = []
    valid = 0
    invalid_total = 0
    section_rows = 0
    for index, record in enumerate(records):
        try:
            law, section = normalize_source_record(
                record,
                filename=filename,
                dataset_version=dataset_version,
                imported_at=imported_at,
            )
        except (ValueError, TypeError, KeyError) as error:
            invalid_total += 1
            if len(errors) < 100:
                errors.append({"file": filename, "row": first_row_number + index, "error": str(error)[:300]})
            continue
        if section and section["section_id"] in sections_by_id and sections_by_id[section["section_id"]]["current_text"] != section["current_text"]:
            invalid_total += 1
            if len(errors) < 100:
                existing_section = sections_by_id[section["section_id"]]
                existing_record = existing_section.get("source_record", {})
                errors.append({
                    "file": filename,
                    "row": first_row_number + index,
                    "error": "duplicate provision identity has conflicting statutory text",
                    "act_id": section["act_id"],
                    "chapter": section["chapter"],
                    "section_number": section["section_number"],
                    "existing_section_title": existing_section.get("section_title"),
                    "incoming_section_title": section.get("section_title"),
                    "source_fields": sorted(record.keys()),
                    "upstream_section_id": _first_text(record, "section_id", "provision_id", "record_id"),
                    "existing_title": existing_record.get("title"),
                    "incoming_title": record.get("title"),
                    "existing_jurisdiction": existing_record.get("state") or existing_record.get("jurisdiction"),
                    "incoming_jurisdiction": record.get("state") or record.get("jurisdiction"),
                    "existing_source_url": existing_section.get("source_url"),
                    "incoming_source_url": section.get("source_url"),
                    "existing_text_preview": " ".join(existing_section["current_text"].split())[:320],
                    "incoming_text_preview": " ".join(section["current_text"].split())[:320],
                    "existing_text_sha256": sha256_bytes(sections_by_id[section["section_id"]]["current_text"].encode("utf-8")),
                    "incoming_text_sha256": sha256_bytes(section["current_text"].encode("utf-8")),
                })
            continue
        valid += 1
        laws_by_act.setdefault(law["act_id"], law)
        if section:
            section_rows += 1
            sections_by_id.setdefault(section["section_id"], section)
            section_act_ids.setdefault(section["section_id"], section["act_id"])

    result = {
        "records_valid": valid,
        "invalid_records": invalid_total,
        "laws_new": 0,
        "sections_new": 0,
        "unchanged": 0,
        "errors": errors,
    }
    if database is None:
        result["sections_new"] = section_rows
        return result

    law_operations = [
        UpdateOne({"act_id": act_id}, {"$setOnInsert": document}, upsert=True)
        for act_id, document in laws_by_act.items()
    ]
    section_operations = [
        UpdateOne({"section_id": section_id}, {"$setOnInsert": document}, upsert=True)
        for section_id, document in sections_by_id.items()
    ]
    if law_operations:
        law_result = await database.laws.bulk_write(law_operations, ordered=False)
        result["laws_new"] = law_result.upserted_count
    if section_operations:
        section_result = await database.law_sections.bulk_write(section_operations, ordered=False)
        result["sections_new"] = section_result.upserted_count
        result["unchanged"] = max(0, len(section_operations) - section_result.upserted_count)
        added_by_act: dict[str, int] = {}
        section_ids_in_order = list(sections_by_id)
        for operation_index in section_result.upserted_ids:
            # Bulk result indexes follow the insertion order of section_operations.
            section_id = section_ids_in_order[operation_index]
            act_id = section_act_ids[section_id]
            added_by_act[act_id] = added_by_act.get(act_id, 0) + 1
        if added_by_act:
            await database.laws.bulk_write(
                [
                    UpdateOne({"act_id": act_id}, {"$inc": {"section_count": increment}})
                    for act_id, increment in added_by_act.items()
                ],
                ordered=False,
            )
    result["unchanged"] = max(0, section_rows - result["sections_new"])
    return result


async def _candidate_for_new_law(database: Any, law: dict[str, Any], section: dict[str, Any] | None, dataset_version: str) -> None:
    from backend.legal_data import _text_hash

    proposed_text = section["current_text"] if section else ""
    proposed_hash = _text_hash(proposed_text)
    section_token = section["section_id"] if section else "metadata"
    candidate_key = f"dataset-new-act:{dataset_version}:{law['act_id']}:{section_token}:{proposed_hash}"
    candidate = {
        "candidate_key": candidate_key,
        "source_type": "open-india-law",
        "source_url": law.get("source_url") or None,
        "source_document_id": law["act_id"],
        "act_id": law["act_id"],
        "act_title": law["title"],
        "proposed_law": {key: law.get(key) for key in ("title", "short_title", "year", "act_number", "jurisdiction", "jurisdiction_type", "state", "ministry", "act_status", "source_url", "source_publisher", "record_type", "categories", "category_source")},
        "affected_sections": ([{
            "section_number": section["section_number"],
            "section_id": section["section_id"],
            "chapter": section.get("chapter", ""),
            "section_title": section.get("section_title", ""),
            "previous_text": "",
            "proposed_text": proposed_text,
            "original_section_text": None,
            "section_before_amendment": "",
            "section_after_amendment": proposed_text,
            "section_action": "added",
            **{field: None for field in ("bill_introduction_date", "bill_passage_date", "assent_date", "enactment_date", "gazette_publication_date", "commencement_date", "commencement_notification_date", "effective_from", "effective_to")},
            "change_description": "New Act or provision in a pinned dataset snapshot; verify against its official source.",
        }] if section else []),
        "previous_hash": None,
        "new_hash": proposed_hash,
        "detection_confidence": "dataset-new-record",
        "review_status": "manual_review",
        "verification_status": "needs_manual_review",
        "publication_status": "pending_approval",
        "bill_introduction_date": None,
        "bill_passage_date": None,
        "assent_date": None,
        "enactment_date": None,
        "gazette_publication_date": None,
        "commencement_date": None,
        "commencement_notification_date": None,
        "effective_from": None,
        "effective_to": None,
        "notification_title": None,
        "notification_number": None,
        "gazette_number": None,
        "gazette_part": None,
        "gazette_section": None,
        "official_notification_url": None,
        "official_pdf_url": None,
        "source_publisher": "Open India Law snapshot",
        "source_document_hash": None,
        "amendment_act_title": None,
        "amendment_act_number": None,
        "amendment_act_year": None,
        "related_amendment_act": None,
        "detected_at": datetime.now(timezone.utc),
        "document_title": law["title"],
        "review_note": "New dataset record. Verify source and commencement before approval.",
        "dataset_version": dataset_version,
    }
    await database.legal_update_candidates.update_one({"candidate_key": candidate_key}, {"$setOnInsert": candidate}, upsert=True)


async def run_import(args: argparse.Namespace) -> dict[str, Any]:
    try:
        import pyarrow.parquet as pq
    except ImportError as error:
        raise ImportErrorSafe("Install backend/requirements-legal-data.txt before importing Parquet files") from error

    timeout = httpx.Timeout(180.0, connect=20.0, read=180.0, write=180.0, pool=20.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers={"User-Agent": "LegalSmart-LegalData/1.0"}) as http:
        manifest, raw_manifest = await fetch_latest_manifest(http)
        version = manifest["version"]
        checksum_catalog, checksum_manifest_hashes = await fetch_checksum_catalog(http, version)
        files = selected_dataset_files(manifest, collection=args.collection)
        if args.file:
            files = [item for item in files if item["file"] == args.file]
            if not files:
                raise ImportErrorSafe("The requested file is not an allowed legislation or regulation file in this revision")

        database = None
        mongo_client = None
        update_mode = args.propose_updates
        resume_state: dict[str, int] = {}
        run_id = args.resume_run_id or uuid.uuid4().hex
        if args.apply or args.propose_updates:
            mongo_uri = os.getenv("MONGODB_URI", "").strip()
            if not mongo_uri:
                raise ImportErrorSafe("Set MONGODB_URI in backend/.env before applying records")
            mongo_client = AsyncMongoClient(mongo_uri, tz_aware=True)
            database = mongo_client[os.getenv("MONGODB_DATABASE", "LegalCases")]
            await mongo_client.admin.command("ping")
            await ensure_legal_data_indexes(database)
            meta = await database.legal_data_meta.find_one({"key": "dataset"}) or {}
            active_version = meta.get("version")
            if args.propose_updates and not active_version:
                raise ImportErrorSafe("Run a complete initial import before comparing later dataset revisions")
            update_mode = bool(args.propose_updates or (active_version and active_version != version))
            if args.resume_run_id:
                previous_run = await database.legal_import_runs.find_one({"run_id": run_id})
                if not previous_run:
                    raise ImportErrorSafe("No import run with that resume ID was found")
                if previous_run.get("dataset_version") != version:
                    raise ImportErrorSafe("The latest dataset version differs from the interrupted run; start a new run instead of resuming")
                resume_state = previous_run.get("file_offsets", {})
            else:
                await database.legal_import_runs.insert_one({
                    "run_id": run_id,
                    "dataset_version": version,
                    "status": "running",
                    "started_at": datetime.now(timezone.utc),
                    "file_offsets": {},
                    "files": [item["file"] for item in files],
                    "mode": "propose-updates" if update_mode else "initial-or-idempotent-import",
                })

        run_stats: dict[str, Any] = {
            "run_id": run_id,
            "dataset": "Open India Law",
            "dataset_version": version,
            "license": DATASET_ATTRIBUTION["license"],
            "dataset_url": DATASET_ATTRIBUTION["url"],
            "manifest_sha256": sha256_bytes(raw_manifest),
            "checksum_manifest_sha256": checksum_manifest_hashes.get(version),
            "files": [],
            "records_scanned": 0,
            "dataset_records_total": 0,
            "records_valid": 0,
            "invalid_records": 0,
            "laws_new": 0,
            "sections_new": 0,
            "unchanged": 0,
            "candidates": 0,
            "errors": [],
            "partial": bool(args.file or args.limit_records or args.collection != "both"),
            "mode": "dry-run" if database is None else ("propose-updates" if update_mode else "import"),
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
        cache_root = Path(args.cache_dir)
        imported_at = datetime.now(timezone.utc)
        remaining = args.limit_records
        try:
            for item in files:
                filename = item["file"]
                checksum = checksum_catalog.get(filename)
                if not checksum:
                    raise ImportErrorSafe(f"Checksum inheritance failed for {filename}")
                path = cache_root / version / filename
                file_check = await download_verified_file(http, item, checksum_catalog, path)
                file_row_offset = int(resume_state.get(filename, 0))
                scanned_file = 0
                stats_file = {"records_scanned": 0, "records_valid": 0, "invalid_records": 0, "laws_new": 0, "sections_new": 0, "unchanged": 0, "candidates": 0, "errors": []}
                parquet = pq.ParquetFile(path)
                run_stats["dataset_records_total"] += parquet.metadata.num_rows
                row_index = 0
                for batch in parquet.iter_batches(batch_size=args.batch_size):
                    rows = batch.to_pylist()
                    batch_start = row_index
                    row_index += len(rows)
                    if row_index <= file_row_offset:
                        continue
                    start_in_batch = max(0, file_row_offset - batch_start)
                    rows = rows[start_in_batch:]
                    if remaining is not None:
                        rows = rows[:remaining]
                    if not update_mode:
                        batch_stats = await process_initial_batch(
                            database,
                            rows,
                            filename=filename,
                            dataset_version=version,
                            imported_at=imported_at,
                            first_row_number=batch_start + start_in_batch + 1,
                        )
                        stats_file["records_scanned"] += len(rows)
                        stats_file["records_valid"] += batch_stats["records_valid"]
                        stats_file["invalid_records"] += batch_stats["invalid_records"]
                        stats_file["laws_new"] += batch_stats["laws_new"]
                        stats_file["sections_new"] += batch_stats["sections_new"]
                        stats_file["unchanged"] += batch_stats["unchanged"]
                        stats_file["errors"].extend(batch_stats["errors"][:max(0, 100 - len(stats_file["errors"]))])
                        scanned_file += len(rows)
                        if remaining is not None:
                            remaining -= len(rows)
                    else:
                        for row in rows:
                            stats_file["records_scanned"] += 1
                            try:
                                record_stats = await process_record(database, row, filename=filename, dataset_version=version, imported_at=imported_at, update_mode=update_mode)
                                stats_file["records_valid"] += record_stats["valid"]
                                for key in ("laws_new", "sections_new", "unchanged", "candidates"):
                                    stats_file[key] += record_stats[key]
                            except (ValueError, TypeError, KeyError) as error:
                                stats_file["invalid_records"] += 1
                                if len(stats_file["errors"]) < 100:
                                    stats_file["errors"].append({"file": filename, "row": stats_file["records_scanned"] + file_row_offset, "error": str(error)[:300]})
                            scanned_file += 1
                            if remaining is not None:
                                remaining -= 1
                        
                    if database is not None:
                        resume_state[filename] = file_row_offset + scanned_file
                        await database.legal_import_runs.update_one(
                            {"run_id": run_id},
                            {"$set": {"file_offsets": resume_state, "updated_at": datetime.now(timezone.utc)}},
                        )
                    if remaining is not None and remaining <= 0:
                        break
                stats_file["file_check"] = file_check
                run_stats["files"].append(stats_file)
                for key in ("records_scanned", "records_valid", "invalid_records", "laws_new", "sections_new", "unchanged", "candidates"):
                    run_stats[key] += stats_file[key]
                run_stats["errors"].extend(stats_file["errors"][:max(0, 100 - len(run_stats["errors"]))])
                if remaining is not None and remaining <= 0:
                    break
            if run_stats["records_scanned"] == 0:
                raise ImportErrorSafe("No records were read. The source may be empty, inaccessible, or structurally changed")
            if run_stats["records_valid"] == 0:
                raise ImportErrorSafe("No valid legislation records were found; refusing to mark the source as successful")
            if run_stats["invalid_records"]:
                run_stats["partial"] = True
            run_stats["completed_at"] = datetime.now(timezone.utc).isoformat()
            if database is not None:
                finished = datetime.now(timezone.utc)
                full_import = not run_stats["partial"] and args.collection == "both" and not args.propose_updates
                await database.legal_import_runs.update_one(
                    {"run_id": run_id},
                    {"$set": {"status": "partial" if run_stats["partial"] else "succeeded", "completed_at": finished, "report": run_stats}},
                )
                if update_mode:
                    await database.legal_data_meta.update_one(
                        {"key": "dataset"},
                        {"$set": {"latest_checked_version": version, "latest_checked_at": finished, "latest_manifest_sha256": run_stats["manifest_sha256"], "compared_version": version if not run_stats["partial"] else meta.get("compared_version")}, "$setOnInsert": {"key": "dataset"}},
                        upsert=True,
                    )
                elif full_import:
                    section_counts_by_act = {
                        item["_id"]: item["count"]
                        for item in await database.law_sections.aggregate([
                            {"$group": {"_id": "$act_id", "count": {"$sum": 1}}},
                        ]).to_list(length=100_000)
                    }
                    laws_for_count_repair = await database.laws.find({}, {"act_id": 1}).to_list(length=100_000)
                    if laws_for_count_repair:
                        await database.laws.bulk_write(
                            [
                                UpdateOne(
                                    {"act_id": law["act_id"]},
                                    {"$set": {"section_count": section_counts_by_act.get(law["act_id"], 0)}},
                                )
                                for law in laws_for_count_repair
                            ],
                            ordered=False,
                        )
                    run_stats["laws_total"] = await database.laws.count_documents({"source_dataset": "Open India Law", "dataset_version": version})
                    run_stats["sections_total"] = await database.law_sections.count_documents({"source_dataset": "Open India Law", "dataset_version": version})
                    await database.legal_data_meta.update_one(
                        {"key": "dataset"},
                        {"$set": {"version": version, "manifest_sha256": run_stats["manifest_sha256"], "checksum_manifest_sha256": run_stats["checksum_manifest_sha256"], "license": DATASET_ATTRIBUTION["license"], "dataset_url": DATASET_ATTRIBUTION["url"], "imported_at": finished, "record_count": run_stats["dataset_records_total"], "laws_count": run_stats["laws_total"], "sections_count": run_stats["sections_total"], "imported_files": [entry["file"] for entry in run_stats["files"]]}, "$setOnInsert": {"key": "dataset"}},
                        upsert=True,
                    )
        except Exception as error:
            if database is not None:
                try:
                    await database.legal_import_runs.update_one({"run_id": run_id}, {"$set": {"status": "failed", "completed_at": datetime.now(timezone.utc), "error": str(error)[:1000], "file_offsets": resume_state}})
                except Exception as state_error:
                    logger.error(
                        "Could not mark failed import run %s; its last saved row offsets remain resumable (%s)",
                        run_id,
                        str(state_error)[:300],
                    )
            raise
        finally:
            if mongo_client is not None:
                await mongo_client.close()

    report_dir = Path(args.report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / f"legal-import-{run_stats['run_id']}.json"
    report_path.write_text(json.dumps(run_stats, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    run_stats["report_path"] = str(report_path)
    return run_stats


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Import or compare the pinned Open India Law legislation/regulations snapshot.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Download, verify, and validate records without writing to MongoDB (default).")
    mode.add_argument("--apply", action="store_true", help="Write an initial/idempotent import; snapshot changes become review candidates.")
    mode.add_argument("--propose-updates", action="store_true", help="Compare the latest snapshot and create review candidates without publishing text.")
    parser.add_argument("--collection", choices=("both", "legislation", "regulations"), default="both")
    parser.add_argument("--file", help="Process one allowed *_legislation.parquet or *_regulations.parquet file.")
    parser.add_argument("--limit-records", type=int, help="Stop after this many rows; the report is marked partial.")
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--cache-dir", default=str(DEFAULT_CACHE))
    parser.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR))
    parser.add_argument("--resume-run-id", help="Resume an interrupted MongoDB import run by run_id.")
    return parser


async def _main_async() -> int:
    parser = make_parser()
    args = parser.parse_args()
    if args.batch_size < 1 or args.batch_size > 10_000:
        parser.error("--batch-size must be between 1 and 10000")
    if args.limit_records is not None and args.limit_records < 1:
        parser.error("--limit-records must be positive")
    try:
        report = await run_import(args)
    except (ImportErrorSafe, httpx.HTTPError, OSError, ValueError) as error:
        logger.error("Legal data import failed: %s", error)
        print(json.dumps({"status": "failed", "error": str(error)}), file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    return 0


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    raise SystemExit(asyncio.run(_main_async()))


if __name__ == "__main__":
    main()
