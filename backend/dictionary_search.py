from __future__ import annotations

import asyncio
from difflib import SequenceMatcher
import hashlib
import json
import logging
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING
from pymongo.errors import DuplicateKeyError

from backend.dictionary_cache import store_bounded_cache
from backend.dictionary_sources import cornell_wex, free_dictionary, india_code, wikipedia, wiktionary
from backend.dictionary_sources.common import normalized_title, safe_official_url
from backend import config
from backend.dictionary_glossary import find as find_offline_glossary
from backend.knowledge_hub import _consume_provider_quota

logger = logging.getLogger(__name__)

MAX_QUERY_LENGTH = 120
MAX_QUERY_WORDS = 12
CACHE_VERSION = 4
SEARCH_CACHE_TTL = timedelta(hours=24)
LEGAL_CACHE_TTL = timedelta(hours=6)
NO_RESULT_CACHE_TTL = timedelta(minutes=2)
PARTIAL_CACHE_TTL = timedelta(hours=1)


def _cache_seconds(env_name: str, default: int) -> int:
    try:
        return max(60, min(24 * 60 * 60, int(os.getenv(env_name, str(default)))))
    except ValueError:
        return default


SOURCE_CACHE_TTLS = {
    "Wiktionary": _cache_seconds("DICTIONARY_WIKTIONARY_CACHE_TTL_SECONDS", 12 * 60 * 60),
    "Wikipedia": _cache_seconds("DICTIONARY_WIKIPEDIA_CACHE_TTL_SECONDS", 12 * 60 * 60),
    "India Code": _cache_seconds("DICTIONARY_INDIA_CODE_CACHE_TTL_SECONDS", 6 * 60 * 60),
    "Cornell Wex": _cache_seconds("DICTIONARY_WEX_CACHE_TTL_SECONDS", 24 * 60 * 60),
    "LegalSmart curated glossary": _cache_seconds("DICTIONARY_CURATED_CACHE_TTL_SECONDS", 6 * 60 * 60),
}
NON_PERSISTED_SOURCES = {"Free Dictionary API"}


def _wikimedia_user_agent() -> str:
    configured = config.WIKIMEDIA_USER_AGENT.strip()
    has_contact = bool(re.search(r"https?://[^\s)]+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", configured))
    has_placeholder = any(token in configured.casefold() for token in ("your-domain.example", "example.com", "contact@example"))
    if configured and has_contact and not has_placeholder:
        return configured
    public_url = (config.PUBLIC_APP_URL or config.FRONTEND_URL).strip().rstrip("/")
    try:
        parsed = urlsplit(public_url)
        public_https = parsed.scheme == "https" and bool(parsed.hostname)
        local_development = (
            config.APP_ENV == "development"
            and parsed.scheme == "http"
            and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        )
    except ValueError:
        return ""
    if public_https or local_development:
        return f"LegalSmart/1.0 ({public_url})"
    return ""


WIKIMEDIA_USER_AGENT = _wikimedia_user_agent()

LEGAL_TERMS = {
    "actus reus", "agreement", "anticipatory bail", "bail", "burden of proof", "consideration", "justice",
    "doctrine of estoppel", "estoppel", "habeas corpus", "locus standi", "mens rea", "natural justice",
    "power of attorney", "prima facie", "public interest litigation", "res judicata",
    "suo motu", "writ petition", "affidavit", "plaintiff", "defendant", "jurisdiction",
    "bharatiya nyaya sanhita", "negligence", "litigation", "presumption", "presumption of innocence",
    "constitution", "judgment", "evidence",
}
SCIENTIFIC_TERMS = {"quantum mechanics", "photosynthesis", "physics", "biology", "chemistry", "genetics"}
TECHNICAL_TERMS = {"artificial intelligence", "machine learning", "blockchain", "computer science", "software"}
HINDI_LEGAL_TERMS = {"न्याय", "संविधान", "अनुबंध", "बंदी प्रत्यक्षीकरण"}
LEGAL_CUES = re.compile(
    r"\b(act|acts|article|section|schedule|statute|court|legal|law|bail|litigation|"
    r"doctrine|jurisdiction|plaintiff|defendant|writ|habeas|mens|actus|prima|suo|"
    r"res judicata|locus|estoppel|affidavit|prosecution|evidence|appeal|negligence|"
    r"consideration|presumption|constitution)\b",
    re.IGNORECASE,
)
ABBREVIATIONS = {
    "pil": "Public Interest Litigation",
    "poa": "Power of Attorney",
    "bns": "Bharatiya Nyaya Sanhita",
    "ni act": "Negotiable Instruments Act",
}
SPELLING_CORRECTIONS = {
    "persumption": "presumption",
    "judgemant": "judgment",
    "neglience": "negligence",
    "ne gligence": "negligence",
    "habes corpus": "habeas corpus",
    "jurisdictin": "jurisdiction",
    "constituion": "constitution",
}


class DictionaryTranslationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_id: str = Field(min_length=1, max_length=200)
    target_language: Literal["en", "hi"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def normalize_query(value: str) -> str:
    """Normalize spacing and Unicode while keeping meaningful query characters."""
    return " ".join(unicodedata.normalize("NFC", value).split())


def _validate_query(value: str) -> str:
    query = normalize_query(value)
    if not query:
        raise HTTPException(status_code=422, detail="Enter a word, phrase, or legal reference to search.")
    if len(query) > MAX_QUERY_LENGTH or len(query.split()) > MAX_QUERY_WORDS:
        raise HTTPException(status_code=422, detail="Search terms can contain up to 120 characters and 12 words.")
    if not any(character.isalpha() or character.isdigit() for character in query):
        raise HTTPException(status_code=422, detail="Enter letters or numbers to search.")
    if any(unicodedata.category(character) in {"Cc", "Cf"} for character in query):
        raise HTTPException(status_code=422, detail="Search terms cannot contain control characters.")
    return query


def _language_for(query: str, requested: str) -> str:
    if requested != "auto":
        return requested
    return "hi" if any("\u0900" <= character <= "\u097f" for character in query) else "en"


def _is_legal_query(query: str, category: str, jurisdiction: str) -> bool:
    if category == "legal" or jurisdiction in {"india", "us"}:
        return True
    if query.casefold() in ABBREVIATIONS:
        return True
    normalized = normalized_title(query)
    return (
        normalized in LEGAL_TERMS
        or normalize_query(query).casefold() in HINDI_LEGAL_TERMS
        or bool(LEGAL_CUES.search(query))
    )


def _infer_category(query: str, legal: bool, requested: str) -> str:
    if requested != "all":
        return requested
    if legal:
        return "legal"
    normalized = normalized_title(query)
    if normalized in SCIENTIFIC_TERMS:
        return "scientific"
    if normalized in TECHNICAL_TERMS:
        return "technical"
    return "general"


def _cache_key(query: str, language: str, category: str, jurisdiction: str) -> str:
    material = json.dumps(
        {"query": query.casefold(), "language": language, "category": category,
         "jurisdiction": jurisdiction, "version": CACHE_VERSION},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _safe_date(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, str) and value.strip():
        return value.strip()
    if value is not None and hasattr(value, "isoformat"):
        return value.isoformat()
    return None


def _source_status(name: str, status: str, *, count: int = 0, message: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {"name": name, "status": status, "result_count": count}
    if message:
        result["message"] = message
    return result


async def _call_provider(name: str, call: Any) -> tuple[str, dict[str, Any], dict[str, Any]]:
    try:
        response = await asyncio.wait_for(call, timeout=8.5)
        results = response.get("results", []) if isinstance(response, dict) else []
        suggestions = response.get("suggestions", []) if isinstance(response, dict) else []
        if not isinstance(results, list):
            results = []
        if not isinstance(suggestions, list):
            suggestions = []
        return name, {"results": results, "suggestions": suggestions}, _source_status(
            name, "available" if results else "no_result", count=len(results)
        )
    except asyncio.TimeoutError:
        logger.info("Dictionary provider timed out provider=%s", name)
        return name, {"results": [], "suggestions": []}, _source_status(
            name, "unavailable", message="This source took too long to respond."
        )
    except httpx.HTTPStatusError as error:
        status = "rate_limited" if error.response.status_code == 429 else "unavailable"
        logger.info("Dictionary provider returned HTTP %s provider=%s", error.response.status_code, name)
        return name, {"results": [], "suggestions": []}, _source_status(
            name, status, message="This source is temporarily unavailable."
        )
    except HTTPException as error:
        logger.info("Dictionary provider returned application status=%s provider=%s", error.status_code, name)
        return name, {"results": [], "suggestions": []}, _source_status(
            name,
            "no_result" if error.status_code == 404 else "unavailable",
            message="No matching entry was returned." if error.status_code == 404 else "This source returned an unusable response.",
        )
    except (httpx.TimeoutException, httpx.NetworkError, httpx.ProtocolError) as error:
        logger.info("Dictionary provider request failed provider=%s exception_type=%s", name, type(error).__name__)
        return name, {"results": [], "suggestions": []}, _source_status(
            name, "unavailable", message="This source could not be reached."
        )
    except (ValueError, TypeError, KeyError) as error:
        logger.info("Dictionary provider response invalid provider=%s exception_type=%s", name, type(error).__name__)
        return name, {"results": [], "suggestions": []}, _source_status(
            name, "unavailable", message="This source returned an unreadable response."
        )
    except Exception as error:
        logger.warning("Dictionary provider failed unexpectedly provider=%s exception_type=%s", name, type(error).__name__)
        return name, {"results": [], "suggestions": []}, _source_status(
            name, "unavailable", message="This source is temporarily unavailable."
        )


def _definition_texts(result: dict[str, Any]) -> list[str]:
    values: list[str] = []
    meanings = result.get("meanings")
    if isinstance(meanings, list):
        for meaning in meanings:
            if not isinstance(meaning, dict):
                continue
            definitions = meaning.get("definitions")
            if not isinstance(definitions, list):
                continue
            for definition in definitions:
                if isinstance(definition, dict) and isinstance(definition.get("definition"), str):
                    values.append(definition["definition"])
    for key in ("definition", "summary", "simple_explanation", "english_definition"):
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    return values


def _deduplicate_results(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop repeated definition strings while preserving distinct senses and their sources."""
    seen_definitions: set[str] = set()
    seen_links: set[str] = set()
    output: list[dict[str, Any]] = []
    for original in results:
        prior_definitions = set(seen_definitions)
        result = dict(original)
        entry_url = str(result.get("source", {}).get("entry_url", ""))
        if result.get("result_type") == "reference_link":
            if entry_url and entry_url in seen_links:
                continue
            if entry_url:
                seen_links.add(entry_url)
            output.append(result)
            continue
        meanings = result.get("meanings")
        if isinstance(meanings, list):
            kept_meanings = []
            for meaning in meanings:
                if not isinstance(meaning, dict):
                    continue
                definitions = meaning.get("definitions")
                if not isinstance(definitions, list):
                    kept_meanings.append(meaning)
                    continue
                kept_definitions = []
                for definition in definitions:
                    if not isinstance(definition, dict):
                        continue
                    text = definition.get("definition")
                    key = normalized_title(text) if isinstance(text, str) else ""
                    if not key or key not in seen_definitions:
                        kept_definitions.append(definition)
                        if key:
                            seen_definitions.add(key)
                if kept_definitions:
                    kept_meanings.append({**meaning, "definitions": kept_definitions})
            result["meanings"] = kept_meanings
            if meanings and not kept_meanings:
                continue
        definition = result.get("definition") or result.get("summary")
        if isinstance(definition, str) and definition.strip():
            key = normalized_title(definition)
            if key and key in prior_definitions:
                continue
            if key:
                seen_definitions.add(key)
        output.append(result)
    return output


async def _curated_terms(database: Any, query: str) -> list[dict[str, Any]]:
    pattern = re.escape(query)
    fields = ("term", "term_key", "alternative_terms")
    mongo_query = {
        "is_active": {"$ne": False},
        "$or": [{field: {"$regex": pattern, "$options": "i"}} for field in fields],
    }
    try:
        documents = await database.knowledge_terms.find(mongo_query).limit(60).to_list(length=60)
    except Exception as error:
        logger.warning("Curated dictionary lookup failed exception_type=%s", type(error).__name__)
        return []

    normalized = normalized_title(query)
    output: list[dict[str, Any]] = []
    for document in documents:
        title = str(document.get("term", "")).strip()
        if not title:
            continue
        alternatives = document.get("alternative_terms", [])
        if not isinstance(alternatives, list):
            alternatives = []
        searchable = [title, *[str(item) for item in alternatives if item]]
        exact = any(normalized_title(item) == normalized for item in searchable)
        verification = document.get("verification_status") or "draft"
        official_url = safe_official_url(document.get("official_source_url"))
        cited_sources = document.get("sources") if isinstance(document.get("sources"), list) else []
        sources = []
        for source in cited_sources:
            if not isinstance(source, dict) or not isinstance(source.get("url"), str):
                continue
            safe_source_url = safe_official_url(source["url"])
            if safe_source_url:
                sources.append({"name": str(source.get("label", "Official source")), "url": safe_source_url})
        output.append({
            "id": f"legalsmart:{document.get('term_key', normalized_title(title))}",
            "slug": document.get("term_key", ""),
            "title": title,
            "category": "Legal",
            "result_type": "curated_legal_term",
            "language": "en",
            "jurisdiction": "India",
            "definition": document.get("english_definition", ""),
            "simple_explanation": document.get("simple_explanation", ""),
            "hindi_meaning": document.get("hindi_equivalent", ""),
            "hindi_romanized": document.get("hindi_romanized", ""),
            "hindi_verification_status": document.get("hindi_verification_status", "not_available"),
            "verification_status": verification,
            "last_verified_at": _safe_date(document.get("last_verified_at")),
            "example": document.get("example", ""),
            "legal_context": document.get("legal_context", ""),
            "related_terms": document.get("related_terms", []),
            "related_acts": document.get("related_acts", []),
            "sources": sources,
            "source": {
                "name": "LegalSmart curated glossary",
                "url": official_url or "",
                "entry_url": official_url or "",
                "jurisdiction": "India",
                "verification_status": verification,
                "is_official": bool(official_url),
            },
            "exact_match": exact,
        })
    output.sort(key=lambda item: (not item["exact_match"], item["title"].casefold()))
    return output[:20]


def _result_rank(result: dict[str, Any], *, legal: bool, category: str) -> tuple[int, int, float, str]:
    source = result.get("source", {})
    source_name = source.get("name", "") if isinstance(source, dict) else ""
    if legal:
        priority = {
            "LegalSmart legal glossary": 0,
            "LegalSmart curated glossary": 0,
            "India Code": 1,
            "Search India Code": 2,
            "Cornell Wex": 3,
            "Wiktionary": 4,
            "Wikipedia": 5,
            "Free Dictionary API": 6,
        }
    elif category in {"scientific", "technical"}:
        priority = {"Wiktionary": 0, "Wikipedia": 1, "Free Dictionary API": 2}
    else:
        priority = {"Free Dictionary API": 0, "Wiktionary": 1, "Wikipedia": 2}
    relevance = float(result.get("relevance", 0.0) or 0.0)
    source_priority = priority.get(source_name, 8)
    if legal and source_name == "LegalSmart curated glossary" and result.get("verification_status") != "verified":
        source_priority = 3
    return (source_priority, not result.get("exact_match", False), -relevance, str(result.get("title", "")).casefold())


def _rank_and_deduplicate(results: list[dict[str, Any]], *, legal: bool, category: str) -> list[dict[str, Any]]:
    ordered = sorted(results, key=lambda item: _result_rank(item, legal=legal, category=category))
    return _deduplicate_results(ordered)


def _has_definition(result: dict[str, Any]) -> bool:
    if result.get("result_type") == "reference_link":
        return False
    return any(text.strip() for text in _definition_texts(result))


def _correction_confidence(query: str, candidate: str) -> float:
    query_key = normalized_title(query)
    candidate_key = normalized_title(candidate)
    if not query_key or not candidate_key:
        return 0.0
    if query_key == candidate_key:
        return 1.0
    if query_key.replace(" ", "") == candidate_key.replace(" ", ""):
        return 0.99
    return SequenceMatcher(None, query_key, candidate_key).ratio()


def _best_correction(query: str, candidates: list[str]) -> tuple[str | None, float]:
    normalized_query = normalize_query(query).casefold()
    explicit = SPELLING_CORRECTIONS.get(normalized_query)
    ranked: dict[str, tuple[str, float]] = {}
    if explicit:
        ranked[normalized_title(explicit)] = (explicit, 1.0)
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        candidate = normalize_query(candidate)
        key = normalized_title(candidate)
        if not candidate or key == normalized_title(query):
            continue
        confidence = _correction_confidence(query, candidate)
        if confidence >= 0.68 and (key not in ranked or confidence > ranked[key][1]):
            ranked[key] = (candidate, confidence)
    if not ranked:
        return None, 0.0
    ordered = sorted(ranked.values(), key=lambda item: (-item[1], item[0].casefold()))
    # Avoid silently auto-correcting when the upstream suggestions are ambiguous.
    if len(ordered) > 1 and ordered[0][1] - ordered[1][1] < 0.045:
        return ordered[0][0], min(ordered[0][1], 0.87)
    return ordered[0]


async def _search_public_sources(
    database: Any,
    user: dict[str, Any],
    query: str,
    language: str,
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]], set[str], list[str]]:
    """Query supported public APIs concurrently and keep provider failures isolated."""
    from backend.dictionary import _normalise_api_payload, _normalise_wiktionary_payload

    user_agent = WIKIMEDIA_USER_AGENT
    statuses: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    suggestions: list[str] = []
    non_persisted_suggestions: list[str] = []
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(3.5, connect=2.0), follow_redirects=False,
        headers={"Accept": "application/json", "User-Agent": "LegalSmart/1.0 (dictionary lookup)"},
    ) as client:
        tasks: list[tuple[str, Any]] = []
        if user_agent:
            tasks.extend([
                ("Wiktionary", lambda: wiktionary.search(client, query, language, user_agent, _normalise_wiktionary_payload)),
                ("Wikipedia", lambda: wikipedia.search(client, query, user_agent, language=language)),
            ])
        else:
            logger.warning("Wikimedia dictionary providers are disabled because no contact User-Agent is configured")
            statuses.extend([
                _source_status("Wiktionary", "not_configured", message="Set WIKIMEDIA_USER_AGENT or PUBLIC_APP_URL to enable this source."),
                _source_status("Wikipedia", "not_configured", message="Set WIKIMEDIA_USER_AGENT or PUBLIC_APP_URL to enable this source."),
            ])
        if len(query.split()) == 1 and query.isascii() and query[0].isalpha():
            tasks.insert(0, ("Free Dictionary API", lambda: free_dictionary.search(client, query, _normalise_api_payload)))
        else:
            statuses.append(_source_status("Free Dictionary API", "not_applicable", message="This API looks up single English words."))

        attempted = {name for name, _ in tasks}
        allowed_tasks: list[tuple[str, Any]] = []
        for name, call in tasks:
            provider_key = {
                "Free Dictionary API": "dictionary-free",
                "Wiktionary": "dictionary-wiktionary",
                "Wikipedia": "dictionary-wikipedia",
            }[name]
            try:
                await _consume_provider_quota(
                    database,
                    user,
                    provider_key,
                    limit=18 if provider_key != "dictionary-free" else 24,
                    global_limit=120 if provider_key != "dictionary-free" else 180,
                    limit_message=f"{name} request limit reached. Try again shortly.",
                )
                allowed_tasks.append((name, call))
            except HTTPException as error:
                if error.status_code != 429:
                    raise
                statuses.append(_source_status(name, "rate_limited", message="This source has reached its request limit."))
        completed = await asyncio.gather(*(_call_provider(name, call()) for name, call in allowed_tasks))
        for name, payload, provider_status in completed:
            statuses.append(provider_status)
            results.extend(payload["results"])
            suggestions.extend(item for item in payload["suggestions"] if isinstance(item, str))
            if name in NON_PERSISTED_SOURCES:
                non_persisted_suggestions.extend(item for item in payload["suggestions"] if isinstance(item, str))
    return results, suggestions, statuses, attempted, non_persisted_suggestions


async def _load_cached(database: Any, cache_key: str, now: datetime) -> dict[str, Any] | None:
    cached = await database.dictionary_search_cache.find_one({
        "cache_key": cache_key,
        "expires_at": {"$gt": now},
        "fetched_at": {"$gt": now - timedelta(hours=24)},
    })
    if not cached or not isinstance(cached.get("response"), dict):
        return None
    response = cached["response"]
    if response.get("cache_version") != CACHE_VERSION:
        return None
    results = response.get("results")
    if not isinstance(results, list) or any(not isinstance(item, dict) for item in results):
        return None
    if not results and "Free Dictionary API" not in response.get("uncached_sources", []):
        return None
    if any(
        not _has_definition(item)
        or (isinstance(item.get("source"), dict) and item["source"].get("name") in NON_PERSISTED_SOURCES)
        for item in results
    ):
        return None
    if response.get("temporary_error") or (not results and not response.get("no_verified_result")):
        return None
    return {**response, "cached": True, "cache_fetched_at": _safe_date(cached.get("fetched_at"))}


async def _refresh_non_persisted_sources(
    database: Any,
    user: dict[str, Any],
    cached_response: dict[str, Any],
) -> dict[str, Any]:
    """Refresh sources that are not retained in MongoDB due to unclear data reuse terms."""
    query = str(cached_response.get("corrected_query") or cached_response.get("query", ""))
    if "Free Dictionary API" not in cached_response.get("uncached_sources", []):
        return cached_response
    if len(query.split()) != 1 or not query.isascii() or not query[0].isalpha():
        return cached_response

    from backend.dictionary import _normalise_api_payload

    try:
        await _consume_provider_quota(
            database, user, "dictionary-free", limit=24, global_limit=180,
            limit_message="Free Dictionary API request limit reached. Try again shortly.",
        )
    except HTTPException as error:
        if error.status_code != 429:
            raise
        provider_status = _source_status("Free Dictionary API", "rate_limited", message="This source has reached its request limit.")
        provider_results: list[dict[str, Any]] = []
        provider_suggestions: list[str] = []
    else:
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(3.5, connect=2.0), follow_redirects=False,
                headers={"Accept": "application/json", "User-Agent": "LegalSmart/1.0 (dictionary lookup)"},
            ) as client:
                _, payload, provider_status = await _call_provider(
                    "Free Dictionary API",
                    free_dictionary.search(client, query, _normalise_api_payload),
                )
            provider_results = payload["results"]
            provider_suggestions = payload["suggestions"]
        except httpx.HTTPError as error:
            logger.info("Free Dictionary refresh failed exception_type=%s", type(error).__name__)
            provider_status = _source_status("Free Dictionary API", "unavailable", message="This source could not be reached.")
            provider_results = []
            provider_suggestions = []

    results = _deduplicate_results([*cached_response.get("results", []), *provider_results])
    legal = _is_legal_query(query, cached_response.get("category", "all"), cached_response.get("jurisdiction", "all"))
    results.sort(key=lambda item: _result_rank(item, legal=legal, category=cached_response.get("category", "all")))
    statuses = [item for item in cached_response.get("source_status", []) if item.get("name") != "Free Dictionary API"]
    statuses.append(provider_status)
    suggestions = list(cached_response.get("suggestions", []))
    known = {normalized_title(item) for item in suggestions}
    for suggestion in provider_suggestions:
        key = normalized_title(suggestion)
        if key and key not in known and key != normalized_title(query):
            suggestions.append(suggestion)
            known.add(key)
    has_verified_content = any(item.get("result_type") != "reference_link" for item in results)
    temporary_error = bool(
        not has_verified_content
        and any(item.get("status") in {"unavailable", "rate_limited", "not_configured"} for item in [*statuses, provider_status])
    )
    cached_response.update({
        "results": results,
        "suggestions": suggestions[:8],
        "source_status": statuses,
        "no_verified_result": not has_verified_content and not temporary_error,
        "temporary_error": temporary_error,
        "message": "Dictionary search could not confirm this term right now. Try again shortly." if temporary_error else
        "" if has_verified_content else
        "No verified definition was found. Try another spelling or explore the suggested related terms.",
        "source_fetched_at": _now().isoformat(),
        "cached": True,
    })
    return cached_response


async def _run_search(
    database: Any,
    user: dict[str, Any],
    query: str,
    category: str,
    jurisdiction: str,
    requested_language: str,
) -> dict[str, Any]:
    query = _validate_query(query)
    language = _language_for(query, requested_language)
    legal = _is_legal_query(query, category, jurisdiction)
    cache_key = _cache_key(query, language, category, jurisdiction)
    now = _now()
    cached = await _load_cached(database, cache_key, now)
    if cached:
        return await _refresh_non_persisted_sources(database, user, cached)

    await _consume_provider_quota(
        database, user, "dictionary-search", limit=25, global_limit=180,
        limit_message="Dictionary search limit reached. Try again shortly.",
    )

    # Local legal content and public providers are searched for every query. The
    # visible interface is universal; category and jurisdiction remain optional
    # compatibility parameters for older clients.
    local_results: list[dict[str, Any]] = []
    if category in {"all", "legal"} and jurisdiction in {"all", "india"}:
        local_results.extend(find_offline_glossary(query))
        local_results.extend(await _curated_terms(database, query))
        legal = legal or any(item.get("result_type") == "curated_legal_term" for item in local_results)
    provider_results, provider_suggestions, status_entries, queried_providers, non_persisted_suggestions = await _search_public_sources(
        database, user, query, language
    )
    attempted_queries = {normalize_query(query).casefold()}
    ranking_category = _infer_category(query, legal, category)
    results = _rank_and_deduplicate([*local_results, *provider_results], legal=legal, category=ranking_category)
    actual_results = [item for item in results if _has_definition(item)]
    expanded_query = None

    # Expand a known abbreviation only after looking up its exact spelling.
    abbreviation = ABBREVIATIONS.get(query.casefold())
    if not actual_results and abbreviation and normalize_query(abbreviation).casefold() not in attempted_queries:
        expanded_query = abbreviation
        attempted_queries.add(abbreviation.casefold())
        expanded_results, expanded_suggestions, expanded_statuses, expanded_sources, expanded_uncached_suggestions = await _search_public_sources(
            database, user, abbreviation, language
        )
        provider_results.extend(expanded_results)
        provider_suggestions.extend(expanded_suggestions)
        status_entries.extend(expanded_statuses)
        queried_providers.update(expanded_sources)
        non_persisted_suggestions.extend(expanded_uncached_suggestions)
        results = _rank_and_deduplicate([*local_results, *provider_results], legal=legal, category=ranking_category)
        actual_results = [item for item in results if _has_definition(item)]

    correction = None
    correction_confidence = 0.0
    if not actual_results:
        correction_candidates = [
            SPELLING_CORRECTIONS.get(query.casefold(), ""),
            *provider_suggestions,
            *(term.title() for term in LEGAL_TERMS),
        ]
        correction, correction_confidence = _best_correction(query, correction_candidates)
        if correction and correction.casefold() != query.casefold() and correction_confidence >= 0.88:
            correction_key = normalize_query(correction).casefold()
            if correction_key not in attempted_queries:
                attempted_queries.add(correction_key)
                corrected_results, corrected_suggestions, corrected_statuses, corrected_sources, corrected_uncached_suggestions = await _search_public_sources(
                    database, user, correction, language
                )
                provider_results.extend(corrected_results)
                provider_suggestions.extend(corrected_suggestions)
                status_entries.extend(corrected_statuses)
                queried_providers.update(corrected_sources)
                non_persisted_suggestions.extend(corrected_uncached_suggestions)
                corrected_offline = (
                    find_offline_glossary(correction)
                    if category in {"all", "legal"} and jurisdiction in {"all", "india"}
                    else []
                )
                corrected_local = (
                    await _curated_terms(database, correction)
                    if legal and jurisdiction in {"all", "india"}
                    else []
                )
                provider_results.extend([*corrected_offline, *corrected_local])
                if corrected_offline or corrected_local:
                    legal = True
                    ranking_category = _infer_category(correction, legal, category)
                results = _rank_and_deduplicate([*local_results, *provider_results], legal=legal, category=ranking_category)
                actual_results = [item for item in results if _has_definition(item)]
                if actual_results:
                    expanded_query = correction
        if not actual_results and correction and correction_confidence < 0.88:
            logger.info("Dictionary spelling candidate found confidence=%.2f", correction_confidence)

    # Wex and India Code have no supported content API integration here. Keep
    # their compliant references as optional links attached to real results,
    # never as stand-alone definition cards or a successful-result signal.
    reference_results: list[dict[str, Any]] = []
    reference_query = expanded_query or query
    if legal and jurisdiction in {"all", "india"}:
        reference_results.append(india_code.reference(reference_query))
        status_entries.append(_source_status("India Code", "reference_only", message="Official search link; no content is copied."))
    if legal and jurisdiction in {"all", "us"}:
        reference_results.append(cornell_wex.reference(query))
        status_entries.append(_source_status("Cornell Wex", "reference_only", message="US legal reference link; no content is copied."))
    results = [item for item in results if _has_definition(item)]
    inferred_category = _infer_category(query, legal, category)
    results.sort(key=lambda item: _result_rank(item, legal=legal, category=inferred_category))
    suggestions: list[str] = []
    seen_suggestions: set[str] = set()
    for suggestion in [
        *([expanded_query] if expanded_query and expanded_query.casefold() != query.casefold() else []),
        *provider_suggestions,
        *([correction] if correction and not actual_results else []),
        *[item["title"] for item in results if item.get("result_type") == "curated_legal_term"],
    ]:
        key = normalized_title(suggestion)
        if key and key != normalized_title(query) and key not in seen_suggestions:
            seen_suggestions.add(key)
            suggestions.append(suggestion)
    suggestions = suggestions[:8]

    source_failed = any(item["status"] in {"unavailable", "rate_limited", "not_configured"} for item in status_entries)
    has_verified_content = bool(results)
    temporary_error = bool(not has_verified_content and source_failed)
    legal_references = []
    if has_verified_content:
        for item in [*reference_results, *local_results]:
            source = item.get("source", {})
            url = source.get("entry_url") if isinstance(source, dict) else None
            label = source.get("name") if isinstance(source, dict) else None
            if isinstance(url, str) and url.startswith("https://") and isinstance(label, str):
                legal_references.append({"label": label, "url": url, "jurisdiction": source.get("jurisdiction")})
    deduplicated_references = []
    seen_reference_urls: set[str] = set()
    for item in legal_references:
        if item["url"] not in seen_reference_urls:
            deduplicated_references.append(item)
            seen_reference_urls.add(item["url"])
    legal_references = deduplicated_references[:6]
    non_persisted_suggestions = list(dict.fromkeys(non_persisted_suggestions))
    fetched_at = _now()
    response = {
        "cache_version": CACHE_VERSION,
        "cache_key": cache_key,
        "query": query,
        "expanded_query": expanded_query,
        "corrected_query": expanded_query if has_verified_content and expanded_query and expanded_query.casefold() != query.casefold() else None,
        "correction": {
            "suggested_query": correction,
            "confidence": round(correction_confidence, 3),
            "applied": bool(actual_results and expanded_query and correction and expanded_query.casefold() == correction.casefold()),
        } if correction else None,
        "did_you_mean": correction if correction and not actual_results else None,
        "language": language,
        "category": inferred_category,
        "jurisdiction": jurisdiction,
        "results": results,
        "legal_references": legal_references,
        "suggestions": suggestions,
        "source_status": status_entries,
        "uncached_sources": sorted(queried_providers & NON_PERSISTED_SOURCES),
        "no_verified_result": not has_verified_content and not temporary_error,
        "temporary_error": temporary_error,
        "message": (
            "Dictionary search could not confirm this term right now. Try again shortly."
            if temporary_error else
            "" if has_verified_content else
            "No verified definition was found. Try another spelling or explore the suggested related terms."
        ),
        "fetched_at": fetched_at.isoformat(),
        "cached": False,
    }

    cacheable_results = [
        item for item in results
        if not isinstance(item.get("source"), dict) or item["source"].get("name") not in NON_PERSISTED_SOURCES
    ]
    cacheable_source_names = {
        str(item.get("source", {}).get("name", ""))
        for item in cacheable_results if isinstance(item.get("source"), dict)
    }
    result_source_names = cacheable_source_names
    ttl_seconds = min(
        (SOURCE_CACHE_TTLS.get(name, int(LEGAL_CACHE_TTL.total_seconds()) if legal else int(SEARCH_CACHE_TTL.total_seconds())) for name in result_source_names),
        default=int(NO_RESULT_CACHE_TTL.total_seconds()),
    )
    if source_failed:
        ttl_seconds = min(ttl_seconds, int(PARTIAL_CACHE_TTL.total_seconds())) if has_verified_content else int(NO_RESULT_CACHE_TTL.total_seconds())
    elif not has_verified_content:
        ttl_seconds = int(NO_RESULT_CACHE_TTL.total_seconds())
    ttl = timedelta(seconds=ttl_seconds)
    cache_document = {
        "cache_key": cache_key,
        "query_hash": cache_key,
        "language": language,
        "category": category,
        "jurisdiction": jurisdiction,
        "source_set": sorted(cacheable_source_names),
        "source_ttl_seconds": {name: SOURCE_CACHE_TTLS.get(name, ttl_seconds) for name in sorted(result_source_names)},
        "response": {
            **response,
            "results": cacheable_results,
            "suggestions": [item for item in suggestions if item not in non_persisted_suggestions],
            "source_status": [
                {**item, "status": "not_cached", "result_count": 0,
                 "message": "This provider is queried on each search and its results are not retained in the cache."}
                if item.get("name") in NON_PERSISTED_SOURCES else item
                for item in status_entries
            ],
            "no_verified_result": not any(_has_definition(item) for item in cacheable_results) and not temporary_error,
            "message": "Dictionary search could not confirm this term right now. Try again shortly." if temporary_error else
            "" if any(_has_definition(item) for item in cacheable_results)
            else "No verified definition was found. Try another spelling or explore the suggested related terms.",
        },
        "fetched_at": fetched_at,
        "expires_at": fetched_at + ttl,
    }
    if (cacheable_results or (response["uncached_sources"] and has_verified_content)) and not temporary_error:
        try:
            await store_bounded_cache(
                database.dictionary_search_cache,
                {"cache_key": cache_key},
                cache_document,
            )
        except DuplicateKeyError:
            cached = await _load_cached(database, cache_key, _now())
            if cached:
                return await _refresh_non_persisted_sources(database, user, cached)
            logger.info("Dictionary search cache raced cache_key_prefix=%s", cache_key[:8])
    return response


async def _local_suggestions(database: Any, query: str) -> list[dict[str, str]]:
    normalized = normalize_query(query).casefold()
    if len(normalized) < 2:
        return []
    prefix = re.escape(normalized)
    try:
        items = await database.knowledge_terms.find({
            "is_active": {"$ne": False},
            "$or": [
                {"term": {"$regex": f"^{prefix}", "$options": "i"}},
                {"alternative_terms": {"$regex": f"^{prefix}", "$options": "i"}},
            ],
        }).limit(30).to_list(length=30)
    except Exception:
        return []
    suggestions = []
    seen: set[str] = set()
    for term in sorted(LEGAL_TERMS):
        if term.startswith(normalized):
            seen.add(normalized_title(term))
            suggestions.append({"text": term.title(), "category": "Legal"})
    for item in items:
        term = str(item.get("term", "")).strip()
        key = normalized_title(term)
        if term and key not in seen:
            seen.add(key)
            suggestions.append({"text": term, "category": "Legal"})
    if normalized in SPELLING_CORRECTIONS:
        term = SPELLING_CORRECTIONS[normalized]
        key = normalized_title(term)
        if key not in seen:
            suggestions.insert(0, {"text": term.title(), "category": "Spelling"})
    return suggestions[:6]


async def _translate_cached_result(
    database: Any,
    user: dict[str, Any],
    cache_key: str,
    body: DictionaryTranslationRequest,
) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{64}", cache_key):
        raise HTTPException(status_code=404, detail="Search result has expired. Search again before translating.")
    cached = await _load_cached(database, cache_key, _now())
    if not cached:
        raise HTTPException(status_code=404, detail="Search result has expired. Search again before translating.")
    result = next((item for item in cached.get("results", []) if item.get("id") == body.result_id), None)
    if result is None and body.result_id.startswith("free-dictionary:") and "Free Dictionary API" in cached.get("uncached_sources", []):
        query = str(cached.get("corrected_query") or cached.get("query", ""))
        from backend.dictionary import _normalise_api_payload

        await _consume_provider_quota(
            database, user, "dictionary-free", limit=24, global_limit=180,
            limit_message="Free Dictionary API request limit reached. Try again shortly.",
        )
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(3.5, connect=2.0), follow_redirects=False,
                headers={"Accept": "application/json", "User-Agent": "LegalSmart/1.0 (dictionary lookup)"},
            ) as client:
                _, payload, provider_status = await _call_provider(
                    "Free Dictionary API",
                    free_dictionary.search(client, query, _normalise_api_payload),
                )
            result = next((item for item in payload["results"] if item.get("id") == body.result_id), None)
            if not result:
                if provider_status["status"] == "rate_limited":
                    raise HTTPException(status_code=429, detail="The dictionary source is rate limited. Try again shortly.")
                if provider_status["status"] == "unavailable":
                    raise HTTPException(status_code=503, detail="The dictionary source is temporarily unavailable.")
                raise HTTPException(status_code=404, detail="This dictionary entry is no longer available for translation.")
        except HTTPException:
            raise
        except Exception as error:
            logger.info("Free Dictionary translation refresh failed status=%s", provider_status.get("status", "unavailable") if "provider_status" in locals() else type(error).__name__)
            raise HTTPException(status_code=503, detail="This dictionary entry could not be refreshed for translation.") from None
    if not result:
        raise HTTPException(status_code=404, detail="This result is no longer available for translation.")
    texts = [text for text in _definition_texts(result) if text.strip()]
    texts = list(dict.fromkeys(texts))
    if not texts or len(texts) > 80 or sum(map(len, texts)) > 15000:
        raise HTTPException(status_code=413, detail="This result is too long or has no text available to translate.")
    source_language = result.get("language") if result.get("language") in {"en", "hi"} else cached.get("language", "en")
    if source_language == body.target_language:
        raise HTTPException(status_code=422, detail="Choose a different language from the source meaning.")
    try:
        from backend.dictionary import _supported_dictionary_languages
        languages = await _supported_dictionary_languages()
    except HTTPException:
        raise HTTPException(status_code=503, detail="Dictionary translation is not configured on this server.") from None
    supported = {item["language"] for item in languages}
    if body.target_language not in supported:
        raise HTTPException(status_code=422, detail="The translation service does not currently support that language.")
    try:
        from backend.pdf_translator import _service_config
        service_url, _, api_key = _service_config()
    except HTTPException:
        raise HTTPException(status_code=503, detail="Dictionary translation is not configured on this server.") from None
    await _consume_provider_quota(
        database, user, "dictionary-translation", limit=10, global_limit=100,
        limit_message="Dictionary translation limit reached. Try again shortly.",
    )
    payload: dict[str, Any] = {"q": texts, "source": source_language, "target": body.target_language, "format": "text"}
    if api_key:
        payload["api_key"] = api_key
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=3.0), follow_redirects=False) as client:
            response = await client.post(f"{service_url}/translate", json=payload)
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="Translation took too long to respond. Try again.") from None
    except httpx.HTTPError as error:
        logger.info("Dictionary translation request failed exception_type=%s", type(error).__name__)
        raise HTTPException(status_code=502, detail="Could not reach the dictionary translation service.") from None
    if response.status_code == 429:
        raise HTTPException(status_code=429, detail="The translation service is busy. Try again shortly.")
    if response.status_code >= 400:
        raise HTTPException(status_code=502, detail="The dictionary translation service could not complete the request.")
    try:
        translated = response.json().get("translatedText")
    except (ValueError, AttributeError):
        translated = None
    if not isinstance(translated, list) or len(translated) != len(texts) or any(not isinstance(item, str) for item in translated):
        raise HTTPException(status_code=502, detail="The translation service returned an unreadable result.")
    return {
        "result_id": body.result_id,
        "source_language": source_language,
        "target_language": body.target_language,
        "translations": translated,
        "translation_type": "machine translation",
        "provider": "LibreTranslate",
        "note": "Machine translation may not preserve legal meaning. Verify legal terms against an official source.",
    }
