from __future__ import annotations

import hashlib
import logging
import re
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
import json
from typing import Any
from urllib.parse import urljoin, urlparse

import fitz
import httpx

logger = logging.getLogger(__name__)
EGAZETTE_HOME = "https://egazette.gov.in/"
INDIACODE_OAI = "https://indiacode.gov.in/server/oai/request"
MAX_SOURCE_DOCUMENT_BYTES = 15 * 1024 * 1024
MAX_EXTRACTED_TEXT_CHARS = 200_000
GAZETTE_ID = re.compile(r"\bCG-[A-Z]{2}-[EW]-\d{8}-\d+\b", re.I)
LEGAL_TITLE_TERMS = re.compile(
    r"\b(act|bill|amendment|ordinance|rules?|regulations?|commencement|repeal|statutory|"
    r"substitution|notification under section|come into force|gazette of india)\b",
    re.I,
)
EXCLUSION_TERMS = re.compile(
    r"\b(appointment|promotion|transfer|leave|auction|tender|recruitment|corrigendum)\b",
    re.I,
)
SECTION_REFERENCE = re.compile(
    r"\b(?:sections?|secs?\.?|articles?|rules?)\s+(?:nos?\.?\s*)?"
    r"(\d+[A-Za-z]?(?:\([0-9A-Za-z]+\))?(?:\s*(?:,|and|to|-)\s*\d+[A-Za-z]?(?:\([0-9A-Za-z]+\))?)*)",
    re.I,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _digest(value: bytes | str) -> str:
    if isinstance(value, str):
        value = value.encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def official_url(value: str | None, *, allowed_host: str | None = None) -> str | None:
    if not value:
        return None
    try:
        parsed = urlparse(value)
    except ValueError:
        return None
    host = (parsed.hostname or "").casefold().rstrip(".")
    is_government = host.endswith(".gov.in") or host.endswith(".nic.in")
    if allowed_host:
        is_government = host == allowed_host.casefold()
    return value if parsed.scheme == "https" and is_government else None


def is_legislation_notice(title: str, description: str = "", subject: str = "") -> bool:
    text = " ".join((title, description, subject)).casefold()
    if not LEGAL_TITLE_TERMS.search(text):
        return False
    if EXCLUSION_TERMS.search(text) and not re.search(r"\b(amendment|act|ordinance|rules?|regulations?|commencement)\b", text):
        return False
    return True


def extract_candidate_text(document_text: str) -> dict[str, Any]:
    """Extract references and stage clues only; never fabricate amended text or dates."""
    text = re.sub(r"\s+", " ", document_text or "").strip()
    affected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in SECTION_REFERENCE.finditer(text):
        number_list = match.group(1)
        for number in re.split(r"\s*(?:,|and|to|-)\s*", number_list):
            number = number.strip()
            if not number or number in seen:
                continue
            seen.add(number)
            start = max(0, match.start() - 120)
            end = min(len(text), match.end() + 220)
            affected.append({
                "section_number": number,
                "chapter": "",
                "section_title": "",
                "previous_text": "",
                "proposed_text": "",
                "original_section_text": None,
                "section_before_amendment": None,
                "section_after_amendment": None,
                "section_action": "amended",
                **{field: None for field in ("bill_introduction_date", "bill_passage_date", "assent_date", "enactment_date", "gazette_publication_date", "commencement_date", "commencement_notification_date", "effective_from", "effective_to")},
                "change_description": "Section reference extracted from source text; verify manually.",
                "context_excerpt": text[start:end],
            })
            if len(affected) >= 100:
                break
        if len(affected) >= 100:
            break

    stage_flags = {
        "bill_mentioned": bool(re.search(r"\bbill\b", text, re.I)),
        "bill_introduced": bool(re.search(r"\b(introduced|introduced in the)\b.{0,100}\bbill\b|\bbill\b.{0,100}\bintroduced\b", text, re.I)),
        "passed_by_legislature": bool(re.search(r"\b(passed|adopted)\b.{0,120}\b(house|parliament|legislature|assembly)\b", text, re.I)),
        "assent_mentioned": bool(re.search(r"\b(presidential assent|assent of the president|assented to)\b", text, re.I)),
        "gazette_published": bool(re.search(r"\bgazette\b", text, re.I)),
        "commencement_notification_mentioned": bool(re.search(r"\b(comes? into force|shall come into force|commencement notification|appointed day)\b", text, re.I)),
    }
    excerpt = text[:12_000]
    return {
        "excerpt": excerpt,
        "affected_sections": affected,
        "changes": [],
        "legal_stage_flags": stage_flags,
        "extraction_note": "Automated extraction identifies references only; it does not determine legal effect or propose statutory wording.",
    }


def extract_pdf_text(payload: bytes) -> str:
    if not payload.startswith(b"%PDF-"):
        raise ValueError("The source document is not a PDF")
    with fitz.open(stream=payload, filetype="pdf") as document:
        pieces: list[str] = []
        remaining = MAX_EXTRACTED_TEXT_CHARS
        for page in document:
            text = page.get_text("text")
            if text:
                piece = text[:remaining]
                pieces.append(piece)
                remaining -= len(piece)
            if remaining <= 0:
                break
    return "\n".join(pieces)


class _VisibleTextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden_depth = 0

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript", "svg"}:
            self.hidden_depth += 1
        elif tag in {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4"} and not self.hidden_depth:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript", "svg"} and self.hidden_depth:
            self.hidden_depth -= 1
        elif tag in {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4"} and not self.hidden_depth:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden_depth and data.strip():
            self.parts.append(data.strip())


def _visible_html_text(source: str) -> str:
    parser = _VisibleTextParser()
    parser.feed(source)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", " ".join(parser.parts))).strip()[:MAX_EXTRACTED_TEXT_CHARS]


def _bitstream_urls(source_url: str, payload: bytes) -> list[str]:
    text = payload.decode("utf-8", errors="ignore")
    matches = re.findall(r"(?:https?://[^\s\"'<>]+)?/server/api/core/bitstreams/[0-9a-f-]{30,}/content", text, re.I)
    urls = [urljoin(source_url, match) for match in matches]
    try:
        decoded = json.loads(text)
    except (ValueError, TypeError):
        decoded = None

    def collect(item: Any) -> None:
        if isinstance(item, dict):
            for value in item.values():
                collect(value)
        elif isinstance(item, list):
            for value in item:
                collect(value)
        elif isinstance(item, str) and "/server/api/core/bitstreams/" in item and item.rstrip("/").endswith("content"):
            urls.append(urljoin(source_url, item))

    collect(decoded)
    return list(dict.fromkeys(urls))


async def fetch_indiacode_document(client: httpx.AsyncClient, source_url: str) -> tuple[str, str | None, str]:
    """Fetch an official item page and its directly linked PDF when one is exposed."""
    current_url = official_url(source_url)
    if not current_url:
        raise ValueError("India Code source link is not HTTPS on a Government/NIC host")

    async def read_limited(url: str) -> tuple[bytes, str, str]:
        if not official_url(url):
            raise ValueError("India Code document link left the official Government/NIC domain")
        payload = bytearray()
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            final_url = str(response.url)
            if not official_url(final_url):
                raise ValueError("India Code document redirected outside the official Government/NIC domain")
            content_type = response.headers.get("content-type", "").casefold()
            async for chunk in response.aiter_bytes(64 * 1024):
                payload.extend(chunk)
                if len(payload) > MAX_SOURCE_DOCUMENT_BYTES:
                    raise ValueError("India Code source document exceeds the configured 15 MB review limit")
        return bytes(payload), content_type, final_url

    payload, content_type, final_url = await read_limited(current_url)
    if payload.startswith(b"%PDF-") or "application/pdf" in content_type:
        return extract_pdf_text(payload), _digest(payload), final_url

    text = _visible_html_text(payload.decode("utf-8", errors="replace"))
    for document_url in _bitstream_urls(final_url, payload)[:10]:
        try:
            document_payload, document_type, resolved_url = await read_limited(document_url)
            if document_payload.startswith(b"%PDF-") or "application/pdf" in document_type:
                return extract_pdf_text(document_payload), _digest(document_payload), resolved_url
            extracted = _visible_html_text(document_payload.decode("utf-8", errors="replace"))
            if extracted:
                return extracted, _digest(document_payload), resolved_url
        except (httpx.HTTPError, ValueError, fitz.FileDataError):
            continue
    return text, _digest(payload), final_url


class GazetteListingParser(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.rows: list[dict[str, Any]] = []
        self.view_all_links: list[str] = []
        self._in_row = False
        self._cells: list[str] = []
        self._cell_text = ""
        self._links: list[str] = []
        self._anchor_href: str | None = None
        self._anchor_text = ""
        self._row_text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_map = dict(attrs)
        if tag == "tr":
            self._in_row = True
            self._cells = []
            self._links = []
            self._row_text = ""
        elif tag in {"td", "th"} and self._in_row:
            self._cell_text = ""
        elif tag == "a":
            self._anchor_href = attrs_map.get("href")
            self._anchor_text = ""
        elif tag == "input" and self._in_row:
            label = attrs_map.get("alt") or attrs_map.get("title") or ""
            if label:
                self._cell_text += f" {label}"

        href = attrs_map.get("href")
        if href:
            absolute = urljoin(self.base_url, href)
            if "view all" in (attrs_map.get("title") or "").casefold():
                self.view_all_links.append(absolute)

    def handle_data(self, data: str) -> None:
        if self._in_row:
            self._cell_text += data
            self._row_text += data
        if self._anchor_href is not None:
            self._anchor_text += data
            if "view all" in data.casefold():
                self.view_all_links.append(urljoin(self.base_url, self._anchor_href))

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self._in_row:
            self._cells.append(re.sub(r"\s+", " ", self._cell_text).strip())
            self._cell_text = ""
        elif tag == "a" and self._anchor_href is not None:
            href = urljoin(self.base_url, self._anchor_href)
            self._links.append(href)
            if "view all" in self._anchor_text.casefold():
                self.view_all_links.append(href)
            self._anchor_href = None
            self._anchor_text = ""
        elif tag == "tr" and self._in_row:
            full_text = re.sub(r"\s+", " ", " ".join([*self._cells, self._row_text])).strip()
            gazette_match = GAZETTE_ID.search(full_text)
            if gazette_match:
                title_parts = [cell for cell in self._cells if cell and not GAZETTE_ID.search(cell)]
                title = " ".join(title_parts).strip()
                pdf_url = next((link for link in self._links if ".pdf" in urlparse(link).path.casefold() or "writereaddata" in urlparse(link).path.casefold()), None)
                self.rows.append({"gazette_id": gazette_match.group(0), "title": title or full_text, "row_text": full_text, "pdf_url": pdf_url, "links": list(self._links)})
            self._in_row = False


def parse_gazette_listings(html: str, page_url: str) -> tuple[list[dict[str, Any]], list[str]]:
    parser = GazetteListingParser(page_url)
    parser.feed(html)
    unique: dict[str, dict[str, Any]] = {}
    for row in parser.rows:
        unique.setdefault(row["gazette_id"], row)
    return list(unique.values()), list(dict.fromkeys(parser.view_all_links))


def parse_publication_date(text: str) -> date | None:
    match = re.search(r"\b(\d{1,2})[-/ ]([A-Za-z]{3,9})[-/ ](\d{4})\b", text)
    if not match:
        return None
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%d %b %Y", "%d %B %Y", "%d/%b/%Y"):
        try:
            return datetime.strptime("-".join(match.groups()), fmt).date()
        except ValueError:
            continue
    return None


def _candidate_key(source_type: str, document_id: str) -> str:
    return hashlib.sha256(f"{source_type}:{document_id}".encode("utf-8")).hexdigest()


async def _store_candidate(database: Any, candidate: dict[str, Any]) -> bool:
    stored_candidate = dict(candidate)
    for field in (
        "bill_introduction_date", "bill_passage_date", "assent_date", "enactment_date",
        "gazette_publication_date", "commencement_date", "commencement_notification_date",
        "effective_from", "effective_to", "publication_date",
    ):
        value = stored_candidate.get(field)
        if isinstance(value, date) and not isinstance(value, datetime):
            stored_candidate[field] = datetime.combine(value, datetime.min.time(), tzinfo=timezone.utc)
    source_url = stored_candidate.get("source_url")
    stored_candidate.setdefault("official_notification_url", source_url)
    stored_candidate.setdefault("official_pdf_url", source_url if str(source_url or "").casefold().endswith(".pdf") else None)
    stored_candidate.setdefault("source_publisher", (urlparse(str(source_url or "")).hostname or None))
    stored_candidate.setdefault("source_document_hash", stored_candidate.get("new_hash"))
    for field in ("bill_introduction_date", "bill_passage_date", "assent_date", "enactment_date", "gazette_publication_date", "commencement_notification_date", "effective_from", "effective_to"):
        stored_candidate.setdefault(field, stored_candidate.get("publication_date") if field == "gazette_publication_date" else None)
    stored_candidate.setdefault("notification_title", stored_candidate.get("document_title"))
    stored_candidate.setdefault("notification_number", None)
    stored_candidate.setdefault("gazette_number", None)
    stored_candidate.setdefault("gazette_part", None)
    stored_candidate.setdefault("gazette_section", None)
    stored_candidate.setdefault("amendment_act_title", None)
    stored_candidate.setdefault("amendment_act_number", None)
    stored_candidate.setdefault("amendment_act_year", None)
    stored_candidate.setdefault("related_amendment_act", None)
    default_verification = "needs_manual_review" if stored_candidate.get("review_status") == "manual_review" else ("extracted" if stored_candidate.get("document_text") else "detected")
    stored_candidate.setdefault("verification_status", default_verification)
    stored_candidate.setdefault("publication_status", "pending_approval")
    result = await database.legal_update_candidates.update_one(
        {"candidate_key": stored_candidate["candidate_key"]},
        {"$setOnInsert": stored_candidate},
        upsert=True,
    )
    return result.upserted_id is not None


async def run_gazette_monitor(database: Any) -> dict[str, Any]:
    run = {
        "source_name": "egazette",
        "region": "central",
        "started_at": _now(),
        "status": "running",
        "records_scanned": 0,
        "changes_detected": 0,
        "records_updated": 0,
        "errors": [],
        "source_version": "eGazette homepage listing",
    }
    result = await database.legal_update_runs.insert_one(run)
    run_id = result.inserted_id
    try:
        timeout = httpx.Timeout(45.0, connect=15.0)
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers={"User-Agent": "LegalSmart-LegislationMonitor/1.0", "Accept": "text/html,application/xhtml+xml"}) as client:
            response = await client.get(EGAZETTE_HOME)
            response.raise_for_status()
            if (urlparse(str(response.url)).hostname or "").casefold().rstrip(".") != "egazette.gov.in":
                raise ValueError("eGazette redirected outside its official Government domain")
            if "text/html" not in response.headers.get("content-type", "").casefold():
                raise ValueError("eGazette did not return an HTML listing")
            rows, view_all_links = parse_gazette_listings(response.text, str(response.url))
            if not rows:
                raise ValueError("No Gazette IDs were parsed; the eGazette page may have changed")

            for listing_url in view_all_links[:5]:
                if official_url(listing_url, allowed_host="egazette.gov.in") is None:
                    continue
                try:
                    listing_response = await client.get(listing_url)
                    listing_response.raise_for_status()
                    extra_rows, _ = parse_gazette_listings(listing_response.text, str(listing_response.url))
                    rows.extend(extra_rows)
                except httpx.HTTPError as error:
                    run["errors"].append(f"View All listing failed: {type(error).__name__}")

            unique = {item["gazette_id"]: item for item in rows}
            run["records_scanned"] = len(unique)
            for item in unique.values():
                text = f"{item['title']} {item['row_text']}"
                if not is_legislation_notice(text):
                    continue
                pdf_url = official_url(item.get("pdf_url"), allowed_host="egazette.gov.in")
                document_text = ""
                document_hash = None
                if pdf_url:
                    try:
                        pdf_bytes = bytearray()
                        async with client.stream("GET", pdf_url) as pdf_response:
                            pdf_response.raise_for_status()
                            async for chunk in pdf_response.aiter_bytes(64 * 1024):
                                pdf_bytes.extend(chunk)
                                if len(pdf_bytes) > MAX_SOURCE_DOCUMENT_BYTES:
                                    raise ValueError("Gazette PDF exceeds the configured 15 MB review limit")
                        document_hash = _digest(bytes(pdf_bytes))
                        document_text = extract_pdf_text(bytes(pdf_bytes))
                    except (httpx.HTTPError, ValueError, fitz.FileDataError) as error:
                        run["errors"].append(f"{item['gazette_id']} PDF extraction failed: {type(error).__name__}")
                extracted = extract_candidate_text(document_text)
                publication_date = parse_publication_date(item["row_text"])
                candidate = {
                    "candidate_key": _candidate_key("egazette", item["gazette_id"]),
                    "source_type": "egazette",
                    "source_url": pdf_url or str(response.url),
                    "official_notification_url": pdf_url or str(response.url),
                    "official_pdf_url": pdf_url,
                    "source_document_hash": document_hash,
                    "source_document_id": item["gazette_id"],
                    "act_id": None,
                    "act_title": None,
                    "affected_sections": extracted["affected_sections"],
                    "notification_number": item["gazette_id"],
                    "gazette_number": item["gazette_id"],
                    "publication_date": publication_date,
                    "gazette_publication_date": publication_date,
                    "commencement_date": None,
                    "previous_hash": None,
                    "new_hash": document_hash,
                    "extracted_changes": extracted["changes"],
                    "legal_stage_flags": extracted["legal_stage_flags"],
                    "detection_confidence": "keyword-filtered; unverified",
                    "review_status": "manual_review" if not document_text else "pending",
                    "detected_at": _now(),
                    "document_title": item["title"],
                    "document_text": document_text,
                    "document_text_excerpt": extracted["excerpt"],
                    "review_note": extracted["extraction_note"],
                }
                if await _store_candidate(database, candidate):
                    run["changes_detected"] += 1

        run["status"] = "partial" if run["errors"] else "succeeded"
        run["completed_at"] = _now()
        await database.legal_source_state.update_one(
            {"source_name": "egazette", "region": "central"},
            {"$set": {"source_name": "egazette", "region": "central", "status": "healthy" if run["status"] == "succeeded" else "partial", "last_successful_at": run["completed_at"], "last_records_scanned": run["records_scanned"], "last_candidates_created": run["changes_detected"], "last_error": "; ".join(run["errors"])[:500] or None}},
            upsert=True,
        )
    except Exception as error:
        run["status"] = "failed"
        run["completed_at"] = _now()
        run["errors"].append(f"{type(error).__name__}: {str(error)[:500]}")
        await database.legal_source_state.update_one(
            {"source_name": "egazette", "region": "central"},
            {"$set": {"source_name": "egazette", "region": "central", "status": "failed", "last_attempt_at": run["completed_at"], "last_error": str(error)[:500]}},
            upsert=True,
        )
        logger.exception("eGazette monitor failed")
    await database.legal_update_runs.update_one({"_id": run_id}, {"$set": run})
    return run


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].split(":")[-1]


def _xml_text(parent: Any, wanted: str) -> str:
    for element in parent.iter():
        if _local_name(element.tag) == wanted and element.text:
            return element.text.strip()
    return ""


def parse_oai_records(xml_text: str) -> tuple[list[dict[str, Any]], str | None, str | None]:
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as error:
        raise ValueError("India Code returned malformed OAI-PMH XML") from error
    error_node = next((item for item in root.iter() if _local_name(item.tag) == "error"), None)
    if error_node is not None:
        code = error_node.attrib.get("code", "")
        message = (error_node.text or "").strip()
        if code == "noRecordsMatch":
            return [], None, None
        raise ValueError(f"India Code OAI-PMH error {code}: {message[:300]}")
    records: list[dict[str, Any]] = []
    token = None
    for item in root.iter():
        if _local_name(item.tag) == "record":
            header = next((child for child in item if _local_name(child.tag) == "header"), None)
            metadata = next((child for child in item if _local_name(child.tag) == "metadata"), None)
            if header is None:
                continue
            fields: dict[str, list[str]] = {}
            if metadata is not None:
                for node in metadata.iter():
                    value = (node.text or "").strip()
                    if value:
                        fields.setdefault(_local_name(node.tag), []).append(value)
            records.append({
                "identifier": _xml_text(header, "identifier"),
                "datestamp": _xml_text(header, "datestamp"),
                "deleted": header.attrib.get("status") == "deleted",
                "fields": fields,
            })
        elif _local_name(item.tag) == "resumptionToken":
            token = (item.text or "").strip() or None
    return records, token, None


def _field(record: dict[str, Any], key: str) -> str:
    values = record["fields"].get(key, [])
    return " ".join(values)


def _india_code_url(record: dict[str, Any]) -> str | None:
    for value in record["fields"].get("identifier", []):
        candidate = official_url(value)
        if candidate and "indiacode.gov.in" in (urlparse(candidate).hostname or "").casefold():
            return candidate
    identifier = record.get("identifier", "")
    match = re.search(r"(?:handle/)?(\d{6,}/[A-Za-z0-9._/-]+)", identifier)
    if match:
        return f"https://indiacode.gov.in/handle/{match.group(1)}"
    return None


async def run_indiacode_monitor(database: Any, *, max_pages: int = 200) -> dict[str, Any]:
    run = {
        "source_name": "indiacode",
        "region": "all",
        "started_at": _now(),
        "status": "running",
        "records_scanned": 0,
        "changes_detected": 0,
        "records_updated": 0,
        "errors": [],
        "source_version": "India Code official DSpace OAI-PMH",
    }
    inserted = await database.legal_update_runs.insert_one(run)
    run_id = inserted.inserted_id
    try:
        import httpx

        state = await database.legal_source_state.find_one({"source_name": "indiacode", "region": "all"}) or {}
        last_success = state.get("last_successful_at")
        from_day = (last_success.date() - timedelta(days=2)) if isinstance(last_success, datetime) else (date.today() - timedelta(days=14))
        async with httpx.AsyncClient(timeout=httpx.Timeout(40.0, connect=15.0), follow_redirects=True, headers={"User-Agent": "LegalSmart-IndiaCodeMonitor/1.0", "Accept": "application/xml,text/xml"}) as client:
            identify = await client.get(INDIACODE_OAI, params={"verb": "Identify"})
            identify.raise_for_status()
            if "indiacode.gov.in" not in (urlparse(str(identify.url)).hostname or "").casefold():
                raise ValueError("India Code OAI endpoint redirected outside the official Government domain")
            if "Identify" not in identify.text or "repositoryName" not in identify.text:
                raise ValueError("India Code did not return a valid OAI-PMH Identify response")

            params: dict[str, str] = {"verb": "ListRecords", "metadataPrefix": "oai_dc", "from": from_day.isoformat()}
            seen_tokens: set[str] = set()
            for _ in range(max_pages):
                response = await client.get(INDIACODE_OAI, params=params)
                response.raise_for_status()
                records, token, _ = parse_oai_records(response.text)
                if "ListRecords" not in response.text and "noRecordsMatch" not in response.text:
                    raise ValueError("India Code OAI-PMH response has no ListRecords envelope")
                for record in records:
                    run["records_scanned"] += 1
                    fields = record["fields"]
                    title = _field(record, "title")
                    description = _field(record, "description")
                    subject = _field(record, "subject")
                    if record["deleted"]:
                        source_url = _india_code_url(record) or "https://indiacode.gov.in/"
                        candidate_key = _candidate_key("indiacode-withdrawal", record["identifier"])
                        candidate = {
                            "candidate_key": candidate_key,
                            "source_type": "indiacode-withdrawal",
                            "source_url": source_url,
                            "source_document_id": record["identifier"],
                            "act_id": None,
                            "act_title": title or None,
                            "affected_sections": [],
                            "detection_confidence": "OAI-PMH deleted marker; not a repeal determination",
                            "review_status": "manual_review",
                            "detected_at": _now(),
                            "document_title": title or record["identifier"],
                            "review_note": "A removed repository record is not proof that an Act or provision was repealed.",
                            "source_datestamp": record["datestamp"],
                        }
                        if await _store_candidate(database, candidate):
                            run["changes_detected"] += 1
                        continue
                    if not is_legislation_notice(title, description, subject):
                        continue
                    source_url = _india_code_url(record)
                    if not source_url:
                        run["errors"].append(f"Relevant record has no resolvable official item URL: {record['identifier'][:160]}")
                        continue
                    document_text = ""
                    document_hash = None
                    resolved_source_url = source_url
                    try:
                        document_text, document_hash, resolved_source_url = await fetch_indiacode_document(client, source_url)
                    except (httpx.HTTPError, ValueError, fitz.FileDataError) as error:
                        run["errors"].append(f"India Code document fetch failed for {record['identifier'][:120]}: {type(error).__name__}")
                    extracted = extract_candidate_text(document_text)
                    candidate = {
                        "candidate_key": _candidate_key("indiacode", record["identifier"]),
                        "source_type": "indiacode",
                        "source_url": resolved_source_url,
                        "official_notification_url": resolved_source_url,
                        "official_pdf_url": resolved_source_url if document_hash else None,
                        "source_document_hash": document_hash,
                        "source_document_id": record["identifier"],
                        "act_id": None,
                        "act_title": title or None,
                        "affected_sections": extracted["affected_sections"],
                        "notification_number": None,
                        "publication_date": _safe_date(_field(record, "date")),
                        "gazette_publication_date": _safe_date(_field(record, "date")),
                        "commencement_date": None,
                        "new_hash": document_hash,
                        "extracted_changes": extracted["changes"],
                        "legal_stage_flags": extracted["legal_stage_flags"],
                        "detection_confidence": "official metadata and document extraction; legal effect unverified",
                        "review_status": "pending" if document_text else "manual_review",
                        "detected_at": _now(),
                        "document_title": title,
                        "document_description": description[:3000],
                        "document_text": document_text,
                        "document_text_excerpt": extracted["excerpt"],
                        "source_datestamp": record["datestamp"],
                        "review_note": extracted["extraction_note"] if document_text else "The official item could not be extracted. Open the source and verify it manually before editing any statutory text.",
                    }
                    if await _store_candidate(database, candidate):
                        run["changes_detected"] += 1
                if not token:
                    break
                if token in seen_tokens:
                    raise ValueError("India Code OAI-PMH repeated a resumption token")
                seen_tokens.add(token)
                params = {"verb": "ListRecords", "resumptionToken": token}
            else:
                raise ValueError("India Code OAI-PMH exceeded the safe page limit")
        run["status"] = "partial" if run["errors"] else "succeeded"
        run["completed_at"] = _now()
        await database.legal_source_state.update_one(
            {"source_name": "indiacode", "region": "all"},
            {"$set": {"source_name": "indiacode", "region": "all", "status": "healthy" if run["status"] == "succeeded" else "partial", "last_attempt_at": run["completed_at"], "last_successful_at": run["completed_at"] if run["status"] == "succeeded" else state.get("last_successful_at"), "last_records_scanned": run["records_scanned"], "last_candidates_created": run["changes_detected"], "last_error": "; ".join(run["errors"])[:500] or None, "watermark": from_day.isoformat() if run["status"] == "succeeded" else state.get("watermark")}},
            upsert=True,
        )
    except Exception as error:
        run["status"] = "failed"
        run["completed_at"] = _now()
        run["errors"].append(f"{type(error).__name__}: {str(error)[:500]}")
        await database.legal_source_state.update_one(
            {"source_name": "indiacode", "region": "all"},
            {"$set": {"source_name": "indiacode", "region": "all", "status": "failed", "last_attempt_at": run["completed_at"], "last_error": str(error)[:500]}},
            upsert=True,
        )
        logger.exception("India Code monitor failed")
    await database.legal_update_runs.update_one({"_id": run_id}, {"$set": run})
    return run


def _safe_date(value: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None
