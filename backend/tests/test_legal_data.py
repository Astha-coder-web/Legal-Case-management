from __future__ import annotations

import asyncio
from datetime import date
from types import SimpleNamespace

import pytest
import fitz
import httpx
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.legal_sources as legal_sources
from backend.legal_data import _section_snapshot_for_date, activate_due_law_versions, create_legal_data_router
from backend.legal_import import (
    download_verified_file,
    fetch_checksum_catalog,
    normalize_source_record,
    process_initial_batch,
    selected_dataset_files,
    sha256_bytes,
)
from backend.legal_sources import (
    extract_candidate_text,
    fetch_indiacode_document,
    is_legislation_notice,
    parse_gazette_listings,
    parse_oai_records,
)


class Cursor:
    def __init__(self, records):
        self.records = list(records)

    def sort(self, field, direction=1):
        if isinstance(field, list):
            for key, order in reversed(field):
                self.records.sort(key=lambda row: row.get(key) or "", reverse=order < 0)
        else:
            self.records.sort(key=lambda row: row.get(field) or "", reverse=direction < 0)
        return self

    def skip(self, count):
        self.records = self.records[count:]
        return self

    def limit(self, count):
        self.records = self.records[:count]
        return self

    async def to_list(self, length=None):
        return self.records[:length]


class Collection:
    def __init__(self, *documents):
        self.documents = list(documents)

    def _matches(self, document, query):
        for key, expected in query.items():
            if key == "$text":
                search = expected.get("$search", "").casefold()
                content = " ".join(str(document.get(field, "")) for field in ("search_text", "current_text", "section_title", "title")).casefold()
                if not all(token in content for token in search.split()):
                    return False
                continue
            if key == "$and":
                if not all(self._matches(document, clause) for clause in expected):
                    return False
                continue
            if key == "$or":
                if not any(self._matches(document, clause) for clause in expected):
                    return False
                continue
            actual = document.get(key)
            if isinstance(expected, dict):
                if "$in" in expected and actual not in expected["$in"]:
                    return False
                if "$lte" in expected and (actual is None or actual > expected["$lte"]):
                    return False
                if "$lt" in expected and (actual is None or actual >= expected["$lt"]):
                    return False
                if "$gte" in expected and (actual is None or actual < expected["$gte"]):
                    return False
                if "$gt" in expected and (actual is None or actual <= expected["$gt"]):
                    return False
                if "$exists" in expected and ((key in document) != expected["$exists"]):
                    return False
                if "$regex" in expected:
                    import re
                    flags = re.IGNORECASE if "i" in expected.get("$options", "") else 0
                    if actual is None or not re.search(expected["$regex"], str(actual), flags):
                        return False
                if not any(operator in expected for operator in ("$in", "$lte", "$lt", "$gte", "$gt", "$exists", "$regex", "$options")) and actual != expected:
                    return False
            elif actual != expected:
                return False
        return True

    async def find_one(self, query, projection=None, sort=None):
        return next((item for item in self.documents if self._matches(item, query)), None)

    def find(self, query):
        return Cursor([item for item in self.documents if self._matches(item, query)])

    async def count_documents(self, query):
        return sum(self._matches(item, query) for item in self.documents)

    async def distinct(self, key, query=None):
        query = query or {}
        return list(dict.fromkeys(item.get(key) for item in self.documents if self._matches(item, query)))

    async def insert_one(self, document):
        stored = dict(document)
        stored.setdefault("_id", ObjectId())
        self.documents.append(stored)
        return SimpleNamespace(inserted_id=stored["_id"])

    async def update_one(self, query, update, upsert=False):
        document = next((item for item in self.documents if self._matches(item, query)), None)
        if document is None and not upsert:
            return SimpleNamespace(modified_count=0, upserted_id=None)
        if document is None:
            document = {key: value for key, value in query.items() if not key.startswith("$")}
            document.update(update.get("$setOnInsert", {}))
            document.setdefault("_id", ObjectId())
            self.documents.append(document)
            inserted_id = document["_id"]
        else:
            inserted_id = None
        document.update(update.get("$set", {}))
        if document is not None:
            for key, amount in update.get("$inc", {}).items():
                document[key] = document.get(key, 0) + amount
        return SimpleNamespace(modified_count=1, upserted_id=inserted_id)

    async def bulk_write(self, operations, ordered=False):
        upserted_ids = {}
        matched_count = 0
        for index, operation in enumerate(operations):
            result = await self.update_one(operation._filter, operation._doc, upsert=operation._upsert)
            if result.upserted_id:
                upserted_ids[index] = result.upserted_id
            else:
                matched_count += 1
        return SimpleNamespace(upserted_count=len(upserted_ids), upserted_ids=upserted_ids, matched_count=matched_count)


def make_app(candidate, law=None, section=None):
    database = SimpleNamespace(
        laws=Collection(*([law] if law else [])),
        law_sections=Collection(*([section] if section else [])),
        law_versions=Collection(),
        legal_update_candidates=Collection(candidate),
        legal_update_runs=Collection(),
        legal_source_state=Collection(),
        legal_data_meta=Collection(),
    )

    async def get_database():
        return database

    async def require_admin():
        return {"_id": ObjectId(), "email": "reviewer@example.gov.in"}

    app = FastAPI()
    app.include_router(create_legal_data_router(get_database, require_admin))
    return app, database


def sample_candidate(**overrides):
    item = {
        "_id": ObjectId(),
        "candidate_key": "gazette:sample-1",
        "source_type": "egazette",
        "source_url": "https://egazette.gov.in/WriteReadData/2026/123456.pdf",
        "act_id": "sample-act",
        "act_title": "Sample Act",
        "affected_sections": [{
            "section_id": "sample-section-1",
            "section_number": "1",
            "chapter": "I",
            "section_title": "Short title",
            "previous_text": "Old statutory wording",
            "proposed_text": "New statutory wording",
            "section_action": "amended",
            "change_description": "Substituted by amendment",
        }],
        "bill_introduction_date": date(2019, 7, 1),
        "bill_passage_date": date(2020, 7, 1),
        "assent_date": date(2021, 1, 1),
        "enactment_date": date(2021, 1, 2),
        "gazette_publication_date": date(2021, 1, 5),
        "commencement_date": date(2022, 1, 1),
        "commencement_notification_date": date(2021, 12, 15),
        "effective_from": date(2022, 1, 1),
        "effective_to": None,
        "publication_date": date(2021, 1, 5),
        "notification_title": "Sample Amendment Notification",
        "notification_number": "S.O. 42(E)",
        "gazette_number": "CG-2021-42",
        "gazette_part": "II",
        "gazette_section": "3(ii)",
        "official_notification_url": "https://egazette.gov.in/WriteReadData/2021/123456.pdf",
        "official_pdf_url": "https://egazette.gov.in/WriteReadData/2021/123456.pdf",
        "source_publisher": "eGazette",
        "source_document_hash": "a" * 64,
        "amendment_act_title": "Sample Amendment Act",
        "amendment_act_number": "12",
        "amendment_act_year": 2021,
        "related_amendment_act": "Sample Amendment Act, 2021",
        "verification_status": "pending_verification",
        "publication_status": "pending_approval",
        "review_status": "pending",
        "detected_at": date(2026, 1, 1),
    }
    item.update(overrides)
    return item


def sample_law():
    return {"_id": ObjectId(), "act_id": "sample-act", "title": "Sample Act", "section_count": 1}


def sample_section(text="Old statutory wording"):
    return {
        "_id": ObjectId(), "section_id": "sample-section-1", "act_id": "sample-act",
        "section_number": "1", "chapter": "I", "section_title": "Short title",
        "original_text": text, "current_text": text,
    }


def test_import_normalizes_law_metadata_and_preserves_source_text_exactly():
    statutory_text = "First line\n  second line\twith exact spacing."
    law, section = normalize_source_record({
        "act_id": "central-2026-1", "title": "Information Technology Act, 2000",
        "state": "central", "year": 2000, "section_number": "1", "chapter": "I",
        "section_title": "Short title", "text": statutory_text,
        "source_url": "https://indiacode.gov.in/handle/12345/1",
    }, filename="in_central_legislation.parquet", dataset_version="v2026.08.1", imported_at=date(2026, 8, 1))

    assert law["jurisdiction_type"] == "central"
    assert "cyber-law" in law["categories"]
    assert law["dataset_version"] == "v2026.08.1"
    assert section["original_text"] == statutory_text
    assert section["current_text"] == statutory_text
    assert section["source_record"]["text"] == statutory_text


def test_import_scopes_reused_upstream_section_ids_to_act_and_provision():
    common = {"title": "Sample Act", "section_id": "section-1", "section_number": "1", "text": "Same wording."}
    first_law, first_section = normalize_source_record(
        {**common, "act_id": "central-act", "state": "central", "chapter": "I"},
        filename="in_central_legislation.parquet", dataset_version="v2026.08.1", imported_at=date(2026, 8, 1),
    )
    second_law, second_section = normalize_source_record(
        {**common, "act_id": "kerala-act", "state": "Kerala", "chapter": "I"},
        filename="in_kerala_legislation.parquet", dataset_version="v2026.08.1", imported_at=date(2026, 8, 1),
    )
    another_provision = normalize_source_record(
        {**common, "act_id": "central-act", "state": "central", "chapter": "II"},
        filename="in_central_legislation.parquet", dataset_version="v2026.08.1", imported_at=date(2026, 8, 1),
    )[1]

    assert first_law["act_id"] != second_law["act_id"]
    assert first_section["section_id"] != second_section["section_id"]
    assert first_section["section_id"] != another_provision["section_id"]


def test_import_keeps_nested_chunks_of_the_same_parent_section_distinct():
    common = {
        "act_id": "central-act", "title": "Sample Act", "state": "central",
        "chapter": "III", "section_number": "76",
    }
    _, first = normalize_source_record(
        {**common, "chunk_id": "chunk-76-3", "text": "Act: Sample Act | Section 76(3): first provision."},
        filename="in_central_legislation.parquet", dataset_version="v2026.08.1", imported_at=date(2026, 8, 1),
    )
    _, second = normalize_source_record(
        {**common, "chunk_id": "chunk-76-25", "text": "Act: Sample Act | Section 76(25): second provision."},
        filename="in_central_legislation.parquet", dataset_version="v2026.08.1", imported_at=date(2026, 8, 1),
    )

    assert first["provision_number"] == "76(3)"
    assert second["provision_number"] == "76(25)"
    assert first["section_id"] != second["section_id"]


def test_unreviewed_imported_section_is_not_claimed_as_current_law():
    section = {"act_id": "sample-act", "section_id": "sample-section", "original_text": "Snapshot wording"}
    database = SimpleNamespace(legal_update_candidates=Collection())

    result = asyncio.run(_section_snapshot_for_date(database, section, date(2024, 1, 1)))

    assert result["section_status"] == "status_unverified"
    assert result["historical_snapshot_limit"]


def test_dataset_file_selection_excludes_judgments_and_vectors():
    manifest = {"files": [
        {"file": "in_central_legislation.parquet", "url": "https://oss-data-in.vaquill.ai/v1/in_central_legislation.parquet"},
        {"file": "in_central_regulations.parquet", "url": "https://oss-data-in.vaquill.ai/v1/in_central_regulations.parquet"},
        {"file": "in_central_judgments.parquet", "url": "https://oss-data-in.vaquill.ai/v1/in_central_judgments.parquet"},
        {"file": "in_central_vectors.parquet", "url": "https://oss-data-in.vaquill.ai/v1/in_central_vectors.parquet"},
    ]}
    selected = selected_dataset_files(manifest, collection="both")
    assert [item["file"] for item in selected] == ["in_central_legislation.parquet", "in_central_regulations.parquet"]


def test_checksum_catalog_inherits_unchanged_files_from_parent_snapshot():
    old_bytes = b"unchanged parquet bytes"
    new_bytes = b"new parquet bytes"
    old_manifest = {"version": "v2026.08", "files": {"in_central_legislation.parquet": {"sha256": sha256_bytes(old_bytes), "bytes": len(old_bytes)}}}
    current_manifest = {"version": "v2026.08.1", "supersedes": "v2026.08", "files": {"in_delhi_legislation.parquet": {"sha256": sha256_bytes(new_bytes), "bytes": len(new_bytes)}}}

    def handler(request):
        if request.url.path.endswith("v2026.08.1/SHA256SUMS.json"):
            return httpx.Response(200, json=current_manifest)
        return httpx.Response(200, json=old_manifest)

    async def fetch():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_checksum_catalog(client, "v2026.08.1")

    catalog, manifest_hashes = asyncio.run(fetch())
    assert set(catalog) == {"in_central_legislation.parquet", "in_delhi_legislation.parquet"}
    assert set(manifest_hashes) == {"v2026.08", "v2026.08.1"}


def test_dataset_download_verifies_size_and_sha256(tmp_path):
    payload = b"verified data file"
    filename = "in_central_legislation.parquet"
    item = {"file": filename, "url": f"https://oss-data-in.vaquill.ai/v2026.08.1/{filename}"}
    checksum = {filename: {"sha256": sha256_bytes(payload), "bytes": len(payload)}}

    async def fetch():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: httpx.Response(200, content=payload))) as client:
            return await download_verified_file(client, item, checksum, tmp_path / filename)

    result = asyncio.run(fetch())
    assert result["sha256"] == sha256_bytes(payload)
    assert result["bytes"] == len(payload)
    assert (tmp_path / filename).read_bytes() == payload


def test_gazette_parser_extracts_official_pdf_and_identifier():
    html = """<table><tr><td>CG-DL-E-12112026-277854</td><td>Central Act Amendment Rules, 2026</td><td><a href="/WriteReadData/2026/notice.pdf">PDF</a></td></tr></table>"""
    rows, _ = parse_gazette_listings(html, "https://egazette.gov.in/")
    assert len(rows) == 1
    assert rows[0]["gazette_id"] == "CG-DL-E-12112026-277854"
    assert rows[0]["pdf_url"] == "https://egazette.gov.in/WriteReadData/2026/notice.pdf"
    assert is_legislation_notice(rows[0]["title"])


def test_sample_gazette_pdf_extracts_references_without_inventing_text():
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "The Gazette of India. Section 7 shall come into force on an appointed day.")
    pdf = document.tobytes()
    document.close()
    text = legal_sources.extract_pdf_text(pdf)
    extracted = extract_candidate_text(text)
    assert extracted["affected_sections"][0]["section_number"] == "7"
    assert extracted["affected_sections"][0]["proposed_text"] == ""
    assert extracted["legal_stage_flags"]["gazette_published"] is True
    assert extracted["legal_stage_flags"]["commencement_notification_mentioned"] is True


def test_candidate_extraction_records_stages_but_does_not_invent_amended_text_or_date():
    extracted = extract_candidate_text("A Bill provides that section 4 shall come into force on an appointed day.")
    assert extracted["affected_sections"][0]["section_number"] == "4"
    assert extracted["affected_sections"][0]["proposed_text"] == ""
    assert extracted["legal_stage_flags"]["bill_mentioned"] is True
    assert extracted["legal_stage_flags"]["commencement_notification_mentioned"] is True
    assert "commencement_date" not in extracted
    assert extracted["changes"] == []


def test_india_code_oai_parser_reads_metadata_and_resumption_token():
    xml = """<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><ListRecords><record><header><identifier>oai:indiacode.gov.in:123456/abc</identifier><datestamp>2026-11-10</datestamp></header><metadata><oai_dc:dc xmlns:oai_dc="http://www.openarchives.org/OAI/2.0/oai_dc/" xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Sample Act Amendment</dc:title></oai_dc:dc></metadata></record><resumptionToken>next-page</resumptionToken></ListRecords></OAI-PMH>"""
    records, token, error = parse_oai_records(xml)
    assert error is None
    assert records[0]["fields"]["title"] == ["Sample Act Amendment"]
    assert token == "next-page"


def test_indiacode_fetcher_extracts_a_linked_official_pdf():
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "Section 7 shall come into force by notification.")
    pdf = document.tobytes()
    document.close()
    bitstream = "12345678-1234-1234-1234-123456789abc"

    def handler(request):
        if request.url.path == "/handle/12345/act":
            return httpx.Response(200, headers={"content-type": "text/html"}, text=f'<html><body><a href="/server/api/core/bitstreams/{bitstream}/content">PDF</a></body></html>')
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=pdf)

    async def fetch():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_indiacode_document(client, "https://indiacode.gov.in/handle/12345/act")

    text, digest, source_url = asyncio.run(fetch())
    assert "Section 7" in text
    assert digest and len(digest) == 64
    assert "/server/api/core/bitstreams/" in source_url


def test_indiacode_fetcher_rejects_external_source_links():
    async def fetch():
        async with httpx.AsyncClient() as client:
            return await fetch_indiacode_document(client, "https://example.org/not-official")

    with pytest.raises(ValueError, match="not HTTPS on a Government/NIC host"):
        asyncio.run(fetch())


def _verify_and_publish(client, candidate_id, *, scheduled_publication_date=None):
    verified = client.post(f"/api/admin/law-updates/{candidate_id}/approve")
    assert verified.status_code == 200, verified.text
    approved = client.post(f"/api/admin/law-updates/{candidate_id}/approve-publication")
    assert approved.status_code == 200, approved.text
    payload = {"scheduled_publication_date": scheduled_publication_date}
    published = client.post(f"/api/admin/law-updates/{candidate_id}/publish", json=payload)
    assert published.status_code == 200, published.text
    return verified.json(), published.json()


def test_assent_date_and_gazette_publication_date_are_stored_separately():
    candidate = sample_candidate()
    app, database = make_app(candidate, sample_law(), sample_section())
    with TestClient(app) as client:
        _verify_and_publish(client, str(candidate["_id"]))
    version = database.law_versions.documents[0]
    assert version["assent_date"].date() == date(2021, 1, 1)
    assert version["gazette_publication_date"].date() == date(2021, 1, 5)
    assert version["assent_date"] != version["gazette_publication_date"]


def test_gazette_publication_and_actual_commencement_are_stored_separately():
    candidate = sample_candidate()
    app, database = make_app(candidate, sample_law(), sample_section())
    with TestClient(app) as client:
        _verify_and_publish(client, str(candidate["_id"]))
    version = database.law_versions.documents[0]
    assert version["gazette_publication_date"].date() == date(2021, 1, 5)
    assert version["commencement_date"].date() == date(2022, 1, 1)
    assert version["effective_from"].date() == date(2022, 1, 1)


def test_original_section_wording_remains_accessible_after_amendment():
    candidate = sample_candidate()
    app, database = make_app(candidate, sample_law(), sample_section())
    with TestClient(app) as client:
        _verify_and_publish(client, str(candidate["_id"]))
        section = client.get("/api/laws/sample-act/sections/1")
    stored = database.law_sections.documents[0]
    assert stored["current_text"] == "New statutory wording"
    assert stored["original_text"] == "Old statutory wording"
    assert section.json()["items"][0]["original_text"] == "Old statutory wording"


def test_amended_wording_is_a_separate_version_record():
    candidate = sample_candidate()
    app, database = make_app(candidate, sample_law(), sample_section())
    with TestClient(app) as client:
        _verify_and_publish(client, str(candidate["_id"]))
    version = database.law_versions.documents[0]
    assert version["previous_section_text"] == "Old statutory wording"
    assert version["amended_section_text"] == "New statutory wording"
    assert version["current_section_text"] == "New statutory wording"
    assert version["version_number"] == 2


def test_notification_and_source_document_metadata_are_preserved():
    candidate = sample_candidate()
    app, database = make_app(candidate, sample_law(), sample_section())
    with TestClient(app) as client:
        _verify_and_publish(client, str(candidate["_id"]))
    version = database.law_versions.documents[0]
    assert version["notification_title"] == "Sample Amendment Notification"
    assert version["notification_number"] == "S.O. 42(E)"
    assert version["gazette_number"] == "CG-2021-42"
    assert version["gazette_part"] == "II"
    assert version["gazette_section"] == "3(ii)"
    assert version["official_pdf_url"].endswith("123456.pdf")
    assert version["source_document_hash"] == "a" * 64
    assert version["related_amendment_act"] == "Sample Amendment Act, 2021"


def test_verification_and_publication_statuses_are_independent():
    candidate = sample_candidate()
    app, database = make_app(candidate, sample_law(), sample_section())
    with TestClient(app) as client:
        verified = client.post(f"/api/admin/law-updates/{candidate['_id']}/approve")
        history = client.get("/api/laws/sample-act/history")
    stored = database.legal_update_candidates.documents[0]
    assert verified.status_code == 200
    assert stored["verification_status"] == "verified"
    assert stored["publication_status"] == "pending_approval"
    assert stored["verified_by"] and stored["verified_at"]
    assert stored.get("approved_by") is None
    assert database.law_versions.documents == []
    assert database.law_sections.documents[0]["current_text"] == "Old statutory wording"
    assert history.json()["items"] == []
    with TestClient(app) as client:
        approved = client.post(f"/api/admin/law-updates/{candidate['_id']}/approve-publication")
        history_after_approval = client.get("/api/laws/sample-act/history")
    assert approved.status_code == 200
    assert database.legal_update_candidates.documents[0]["publication_status"] == "approved"
    assert database.law_versions.documents == []
    assert history_after_approval.json()["items"] == []
    with TestClient(app) as client:
        published = client.post(f"/api/admin/law-updates/{candidate['_id']}/publish", json={})
    assert published.status_code == 200
    assert database.legal_update_candidates.documents[0]["publication_status"] == "published"
    assert database.legal_update_candidates.documents[0]["published_by"]


def test_scheduled_publication_stays_private_until_its_application_release_date():
    candidate = sample_candidate()
    app, database = make_app(candidate, sample_law(), sample_section())
    with TestClient(app) as client:
        verified = client.post(f"/api/admin/law-updates/{candidate['_id']}/approve")
        approved = client.post(f"/api/admin/law-updates/{candidate['_id']}/approve-publication")
        scheduled = client.post(f"/api/admin/law-updates/{candidate['_id']}/publish", json={"scheduled_publication_date": "2040-01-01T00:00:00Z"})
        before_release = client.get("/api/laws/sample-act/history")
    assert verified.status_code == 200
    assert approved.status_code == 200
    assert scheduled.json()["publication_status"] == "scheduled"
    assert database.law_versions.documents[0]["publication_status"] == "scheduled"
    assert database.law_sections.documents[0]["current_text"] == "Old statutory wording"
    assert before_release.json()["items"] == []
    result = asyncio.run(activate_due_law_versions(database, now=__import__("datetime").datetime(2040, 1, 1, tzinfo=__import__("datetime").timezone.utc)))
    assert result["published_scheduled"] == 1
    assert database.legal_update_candidates.documents[0]["publication_status"] == "published"
    assert database.law_sections.documents[0]["current_text"] == "New statutory wording"


def test_future_amendment_does_not_replace_current_wording_before_effective_date():
    candidate = sample_candidate(effective_from=date(2040, 1, 1), commencement_date=date(2040, 1, 1))
    app, database = make_app(candidate, sample_law(), sample_section())
    with TestClient(app) as client:
        _verify_and_publish(client, str(candidate["_id"]))
        current = client.get("/api/laws/sample-act/sections/1")
        before = client.get("/api/laws/sample-act/sections/1?as_of=2039-12-31")
        future = client.get("/api/laws/sample-act/sections/1?as_of=2040-01-01")
    assert current.json()["items"][0]["current_text"] == "Old statutory wording"
    assert before.json()["items"][0]["current_text"] == "Old statutory wording"
    assert future.json()["items"][0]["current_text"] == "New statutory wording"
    assert database.law_versions.documents[0]["publication_status"] == "published"
    assert database.law_versions.documents[0]["activation_status"] == "pending_effective"


def test_historical_date_query_selects_the_version_effective_on_that_date():
    first = sample_candidate()
    app, database = make_app(first, sample_law(), sample_section())
    with TestClient(app) as client:
        _verify_and_publish(client, str(first["_id"]))
    first_version = dict(database.law_versions.documents[0])
    current_section = dict(database.law_sections.documents[0])
    first_candidate = dict(database.legal_update_candidates.documents[0])
    second = sample_candidate(
        _id=ObjectId(), candidate_key="gazette:sample-2", effective_from=date(2023, 1, 1),
        commencement_date=date(2023, 1, 1),
        affected_sections=[{
            "section_id": "sample-section-1", "section_number": "1", "chapter": "I",
            "section_title": "Short title", "previous_text": "New statutory wording",
            "proposed_text": "Later statutory wording", "section_action": "amended",
            "change_description": "Second amendment",
        }],
    )
    app, database = make_app(second, sample_law(), current_section)
    database.law_versions.documents.append(first_version)
    database.legal_update_candidates.documents.append(first_candidate)
    with TestClient(app) as client:
        _verify_and_publish(client, str(second["_id"]))
        before = client.get("/api/laws/sample-act/sections/1?as_of=2021-12-31")
        first_period = client.get("/api/laws/sample-act/sections/1?as_of=2022-06-01")
        second_period = client.get("/api/laws/sample-act/sections/1?as_of=2024-01-01")
    assert before.json()["items"][0]["current_text"] == "Old statutory wording"
    assert first_period.json()["items"][0]["current_text"] == "New statutory wording"
    assert second_period.json()["items"][0]["current_text"] == "Later statutory wording"


def test_missing_legal_dates_remain_null_and_publication_does_not_infer_them():
    candidate = sample_candidate(effective_from=None, commencement_date=None, commencement_notification_date=None)
    for field in ("bill_introduction_date", "bill_passage_date", "assent_date", "enactment_date", "effective_to"):
        candidate[field] = None
    app, database = make_app(candidate, sample_law(), sample_section())
    with TestClient(app) as client:
        verified = client.post(f"/api/admin/law-updates/{candidate['_id']}/approve")
        approved = client.post(f"/api/admin/law-updates/{candidate['_id']}/approve-publication")
        publish = client.post(f"/api/admin/law-updates/{candidate['_id']}/publish", json={})
    assert verified.status_code == 200
    assert approved.status_code == 200
    stored = database.legal_update_candidates.documents[0]
    assert stored["assent_date"] is None
    assert stored["commencement_date"] is None
    assert stored["effective_from"] is None
    assert stored["verification_status"] == "needs_manual_review"
    assert "Do not infer" in stored["verification_notes"]
    assert stored["gazette_publication_date"] == date(2021, 1, 5) or stored["gazette_publication_date"].date() == date(2021, 1, 5)
    assert publish.status_code == 422
    assert "effective_from" in publish.json()["detail"]
    assert database.law_versions.documents == []


def test_publication_and_verification_require_administrator_authorization():
    from fastapi import HTTPException
    candidate = sample_candidate(verification_status="verified", publication_status="approved", verified_by="reviewer", verified_at=None)
    database = SimpleNamespace(
        laws=Collection(sample_law()), law_sections=Collection(sample_section()), law_versions=Collection(),
        legal_update_candidates=Collection(candidate), legal_update_runs=Collection(),
        legal_source_state=Collection(), legal_data_meta=Collection(),
    )
    async def get_database(): return database
    async def deny_admin(): raise HTTPException(status_code=403, detail="Administrator authorization required")
    app = FastAPI()
    app.include_router(create_legal_data_router(get_database, deny_admin))
    with TestClient(app) as client:
        publish = client.post(f"/api/admin/law-updates/{candidate['_id']}/publish", json={})
        unverified = sample_candidate(_id=ObjectId(), candidate_key="gazette:unverified")
        database.legal_update_candidates.documents.append(unverified)
        verify = client.post(f"/api/admin/law-updates/{unverified['_id']}/approve")
    assert publish.status_code == 403
    assert verify.status_code == 403
    assert database.law_versions.documents == []
    assert database.law_sections.documents[0]["current_text"] == "Old statutory wording"


def test_rejection_records_reason_and_leaves_law_text_untouched():
    candidate = sample_candidate()
    app, database = make_app(candidate, sample_law(), sample_section())
    with TestClient(app) as client:
        response = client.post(f"/api/admin/law-updates/{candidate['_id']}/reject", json={"reason": "Source document does not amend this Act."})
    assert response.status_code == 200
    assert database.legal_update_candidates.documents[0]["review_status"] == "rejected"
    assert database.legal_update_candidates.documents[0]["rejection_reason"] == "Source document does not amend this Act."
    assert database.law_sections.documents[0]["current_text"] == "Old statutory wording"


def test_admin_candidate_edit_stores_dates_as_mongo_compatible_datetimes():
    candidate = sample_candidate()
    app, database = make_app(candidate, sample_law(), sample_section())
    with TestClient(app) as client:
        response = client.put(f"/api/admin/law-updates/{candidate['_id']}", json={
            "act_id": "sample-act",
            "publication_date": "2026-02-01",
            "commencement_date": "2026-03-01",
            "source_url": "https://egazette.gov.in/WriteReadData/2026/123456.pdf",
            "affected_sections": [{"section_number": "1", "section_id": "sample-section-1", "previous_text": "Old statutory wording", "proposed_text": "Revised statutory wording", "context_excerpt": "Act section 1 wording", "effective_from": "2026-03-01"}],
            "review_note": "Checked against the signed Gazette PDF.",
        })
    assert response.status_code == 200
    stored = database.legal_update_candidates.documents[0]
    assert stored["publication_date"].year == 2026
    assert stored["commencement_date"].month == 3
    assert stored["affected_sections"][0]["proposed_text"] == "Revised statutory wording"


def test_public_central_and_state_searches_filter_by_jurisdiction():
    app, database = make_app(sample_candidate())
    database.laws.documents.extend([
        {"_id": ObjectId(), "act_id": "central", "title": "Central Sample Act", "jurisdiction_type": "central"},
        {"_id": ObjectId(), "act_id": "state", "title": "State Sample Act", "jurisdiction_type": "state", "state": "Kerala"},
    ])
    with TestClient(app) as client:
        central = client.get("/api/laws/central")
        state = client.get("/api/laws/states?state=Kerala")
    assert [item["act_id"] for item in central.json()["items"]] == ["central"]
    assert [item["act_id"] for item in state.json()["items"]] == ["state"]


def test_full_text_search_finds_an_act_from_its_provision_wording():
    app, database = make_app(sample_candidate())
    database.laws.documents.append({"_id": ObjectId(), "act_id": "privacy-act", "title": "Data Protection Act", "jurisdiction_type": "central"})
    database.law_sections.documents.append({"_id": ObjectId(), "act_id": "privacy-act", "section_id": "p1", "section_number": "1", "current_text": "Cyber privacy records must be protected."})
    with TestClient(app) as client:
        response = client.get("/api/laws/search?q=cyber+privacy")
    assert response.status_code == 200
    assert [item["act_id"] for item in response.json()["items"]] == ["privacy-act"]


def test_full_text_search_requires_all_name_and_year_terms():
    app, database = make_app(sample_candidate())
    database.laws.documents.extend([
        {"_id": ObjectId(), "act_id": "bns", "title": "Bharatiya Nyaya Sanhita, 2023", "short_title": "BNS", "search_text": "Bharatiya Nyaya Sanhita BNS 2023", "jurisdiction_type": "central"},
        {"_id": ObjectId(), "act_id": "unrelated-2023", "title": "Andhra Pradesh Sample Act, 2023", "search_text": "Andhra Pradesh Sample Act 2023", "jurisdiction_type": "state"},
        {"_id": ObjectId(), "act_id": "partial-name", "title": "Bharatiya Nyaya Protection Act, 2023", "search_text": "Bharatiya Nyaya Protection Act 2023", "jurisdiction_type": "central"},
        {"_id": ObjectId(), "act_id": "citation-only", "title": "Citation Sample Act, 2023", "search_text": "Citation Sample Act 2023", "jurisdiction_type": "state"},
    ])
    database.law_sections.documents.append({"_id": ObjectId(), "act_id": "citation-only", "section_id": "citation-1", "section_number": "1", "search_text": "Bharatiya Nyaya Sanhita, 2023 is cited here."})
    with TestClient(app) as client:
        response = client.get("/api/laws/search?q=Bharatiya+Nyaya+Sanhita%2C+2023")

    assert response.status_code == 200
    assert [item["act_id"] for item in response.json()["items"]] == ["bns"]


def test_batch_import_upserts_without_duplicate_acts_or_sections():
    database = SimpleNamespace(laws=Collection(), law_sections=Collection())
    record = {
        "act_id": "central-1", "title": "Sample Act", "state": "central", "year": 2024,
        "section_id": "central-1-s1", "section_number": "1", "text": "Exact statutory text.",
    }
    kwargs = {"filename": "in_central_legislation.parquet", "dataset_version": "v2026.08.1", "imported_at": date(2026, 8, 1), "first_row_number": 1}
    first = asyncio.run(process_initial_batch(database, [record], **kwargs))
    second = asyncio.run(process_initial_batch(database, [record], **kwargs))
    assert first["laws_new"] == 1
    assert first["sections_new"] == 1
    assert second["laws_new"] == 0
    assert second["sections_new"] == 0
    assert len(database.laws.documents) == 1
    assert len(database.law_sections.documents) == 1
    assert database.laws.documents[0]["section_count"] == 1


def test_future_new_act_and_section_activate_only_on_stated_date():
    candidate = sample_candidate(
        act_id="new-act", act_title="New Sample Act", commencement_date=date(2040, 1, 1), effective_from=date(2040, 1, 1),
        proposed_law={"title": "New Sample Act", "jurisdiction_type": "central", "jurisdiction": "central", "source_url": "https://indiacode.gov.in/handle/123456/new"},
        affected_sections=[{"section_id": "new-section", "section_number": "1", "previous_text": "", "proposed_text": "New Act wording", "section_action": "added"}],
    )
    app, database = make_app(candidate)
    with TestClient(app) as client:
        verified, response = _verify_and_publish(client, str(candidate["_id"]))
    assert response["publication_status"] == "published"
    assert database.laws.documents == []
    result = asyncio.run(activate_due_law_versions(database, now=__import__("datetime").datetime(2040, 1, 1, tzinfo=__import__("datetime").timezone.utc)))
    assert result["activated"] == 1
    assert database.laws.documents[0]["title"] == "New Sample Act"
    assert database.law_sections.documents[0]["current_text"] == "New Act wording"


def test_approval_rejects_stale_previous_text():
    candidate = sample_candidate()
    app, database = make_app(candidate, sample_law(), sample_section("Changed elsewhere"))
    with TestClient(app) as client:
        response = client.post(f"/api/admin/law-updates/{candidate['_id']}/approve")
    assert response.status_code == 409
    assert database.law_sections.documents[0]["current_text"] == "Changed elsewhere"


def test_failed_india_code_monitor_records_failure_without_deleting_laws(monkeypatch):
    database = SimpleNamespace(
        legal_update_runs=Collection(),
        legal_source_state=Collection(),
        legal_update_candidates=Collection(),
        laws=Collection({"act_id": "kept", "title": "Existing Act"}),
    )

    class FailingClient:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_args): return False
        async def get(self, *args, **kwargs): raise legal_sources.httpx.ConnectError("offline")

    monkeypatch.setattr(legal_sources.httpx, "AsyncClient", FailingClient)
    result = asyncio.run(legal_sources.run_indiacode_monitor(database))
    assert result["status"] == "failed"
    assert database.legal_source_state.documents[0]["status"] == "failed"
    assert len(database.laws.documents) == 1
