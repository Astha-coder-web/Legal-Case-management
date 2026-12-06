from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from urllib.parse import quote, urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pymongo import ASCENDING
from pymongo.errors import DuplicateKeyError

from backend.knowledge_hub import _consume_provider_quota

logger = logging.getLogger(__name__)
ENGLISH_DICTIONARY_API = "https://api.dictionaryapi.dev/api/v2/entries/en"
ENGLISH_DICTIONARY_TTL = timedelta(days=7)
LEGAL_DICTIONARY_CATEGORIES = (
    "criminal law", "constitutional law", "civil law", "family law", "property law",
    "contract law", "corporate law", "cyber law", "evidence law", "court procedures",
    "consumer law", "employment law",
)
_word_locks: dict[str, asyncio.Lock] = {}
_word_locks_guard = asyncio.Lock()


class LegalSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=180)
    url: str = Field(min_length=8, max_length=2000)

    @field_validator("label")
    @classmethod
    def clean_label(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Source label must not be blank")
        return value

    @field_validator("url")
    @classmethod
    def require_https(cls, value: str) -> str:
        value = value.strip()
        parsed = urlparse(value)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Source links must use HTTPS and must not contain credentials")
        return value


class LegalTermRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    term: str = Field(min_length=1, max_length=120)
    alternative_terms: list[str] = Field(default_factory=list, max_length=30)
    simple_explanation: str = Field(min_length=1, max_length=3000)
    english_definition: str = Field(min_length=1, max_length=8000)
    hindi_equivalent: str | None = Field(default=None, max_length=240)
    hindi_romanized: str | None = Field(default=None, max_length=240)
    hindi_verification_status: Literal["verified", "needs_manual_review", "not_available"] = "needs_manual_review"
    example: str = Field(default="", max_length=2000)
    legal_context: str = Field(default="", max_length=3000)
    related_terms: list[str] = Field(default_factory=list, max_length=30)
    related_acts: list[str] = Field(default_factory=list, max_length=30)
    legal_category: str = Field(min_length=1, max_length=80)
    sources: list[LegalSource] = Field(default_factory=list, max_length=20)
    official_source_url: str | None = Field(default=None, max_length=2000)
    source_publisher: str = Field(default="", max_length=180)
    verification_status: Literal["draft", "verified", "needs_manual_review"] = "draft"
    verification_notes: str = Field(default="", max_length=2000)

    @field_validator("term", "simple_explanation", "english_definition", "legal_category")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("This field must not be blank")
        return value

    @field_validator("hindi_equivalent", "hindi_romanized")
    @classmethod
    def clean_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def verified_entries_need_sources(self):
        if self.verification_status == "verified" and not self.sources:
            raise ValueError("Verified legal terms require at least one source citation")
        if self.hindi_equivalent and self.hindi_verification_status == "verified" and not self.sources:
            raise ValueError("Verified Hindi equivalents require at least one source citation")
        if not self.hindi_equivalent and self.hindi_verification_status != "not_available":
            raise ValueError("Choose Not available when no Hindi equivalent is supplied")
        return self

    @field_validator("official_source_url")
    @classmethod
    def validate_official_source_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        cleaned = value.strip()
        parsed = urlparse(cleaned)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Official source links must use HTTPS and must not contain credentials")
        return cleaned


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _slugify(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return slug[:120].strip("-")


def _legal_document(document: dict[str, Any]) -> dict[str, Any]:
    return {
        "slug": document.get("term_key", ""),
        "term": document.get("term", ""),
        "alternative_terms": document.get("alternative_terms", []),
        "english_definition": document.get("legal_definition", ""),
        "simple_explanation": document.get("simple_english", ""),
        "hindi_equivalent": document.get("hindi_meaning") or None,
        "hindi_romanized": document.get("hindi_romanized") or None,
        "hindi_verification_status": document.get(
            "hindi_verification_status",
            "needs_manual_review" if document.get("hindi_meaning") else "not_available",
        ),
        "example": document.get("example", ""),
        "legal_context": document.get("legal_context", ""),
        "related_terms": document.get("related_terms", []),
        "related_acts": document.get("related_acts", []),
        "legal_category": document.get("category", "other"),
        "sources": document.get("sources", []),
        "official_source_url": document.get("official_source_url"),
        "source_publisher": document.get("source_publisher"),
        "verification_status": document.get("verification_status", "draft"),
        "verified_by": document.get("verified_by"),
        "verified_at": document.get("verified_at"),
        "last_verified_at": document.get("last_verified_at"),
        "hindi_verified_by": document.get("hindi_verified_by"),
        "hindi_verified_at": document.get("hindi_verified_at"),
        "verification_notes": document.get("verification_notes", ""),
        "last_updated_at": document.get("updated_at"),
    }


def _normalise_api_payload(payload: Any, word: str) -> dict[str, Any]:
    if isinstance(payload, dict):
        payload = [payload]
    if not isinstance(payload, list):
        raise HTTPException(status_code=502, detail="The dictionary service returned an unexpected response.")

    phonetics: list[dict[str, str]] = []
    meanings: list[dict[str, Any]] = []
    origins: list[str] = []
    returned_words: list[str] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        returned_word = entry.get("word")
        if isinstance(returned_word, str) and returned_word.strip():
            returned_words.append(returned_word.strip())
        origin = entry.get("origin")
        if isinstance(origin, str) and origin.strip() and origin not in origins:
            origins.append(origin.strip())
        entries_phonetics = entry.get("phonetics", [])
        if not isinstance(entries_phonetics, list):
            entries_phonetics = []
        top_level_phonetic = entry.get("phonetic")
        if isinstance(top_level_phonetic, str) and top_level_phonetic.strip() and not any(
            isinstance(item, dict) and item.get("text") == top_level_phonetic
            for item in entries_phonetics
        ):
            entries_phonetics = [{"text": top_level_phonetic}, *entries_phonetics]
        if isinstance(entries_phonetics, list):
            for phonetic in entries_phonetics:
                if not isinstance(phonetic, dict):
                    continue
                text = phonetic.get("text")
                audio = phonetic.get("audio")
                if not isinstance(text, str):
                    text = ""
                if isinstance(audio, str) and audio.startswith("//"):
                    audio = f"https:{audio}"
                elif isinstance(audio, str) and audio.startswith("http://"):
                    audio = f"https://{audio[7:]}"
                if not isinstance(audio, str) or not audio.startswith("https://"):
                    audio = ""
                if text or audio:
                    item = {"text": text, "audio": audio}
                    if item not in phonetics:
                        phonetics.append(item)
        entries_meanings = entry.get("meanings", [])
        if not isinstance(entries_meanings, list) or not entries_meanings:
            legacy_meanings = entry.get("meaning")
            entries_meanings = []
            if isinstance(legacy_meanings, dict):
                for part, definitions in legacy_meanings.items():
                    if isinstance(definitions, list):
                        entries_meanings.append({"partOfSpeech": part, "definitions": definitions})
        if not isinstance(entries_meanings, list):
            continue
        for meaning in entries_meanings:
            if not isinstance(meaning, dict):
                continue
            part = meaning.get("partOfSpeech")
            definitions = meaning.get("definitions", [])
            if not isinstance(definitions, list):
                continue
            parsed_definitions: list[dict[str, Any]] = []
            for definition in definitions:
                if not isinstance(definition, dict):
                    continue
                text = definition.get("definition")
                if not isinstance(text, str) or not text.strip():
                    continue
                parsed_definitions.append({
                    "definition": text.strip(),
                    "example": definition.get("example") if isinstance(definition.get("example"), str) else "",
                    "synonyms": _string_list(definition.get("synonyms")),
                    "antonyms": _string_list(definition.get("antonyms")),
                })
            if parsed_definitions:
                meanings.append({
                    "part_of_speech": part.strip() if isinstance(part, str) else "",
                    "definitions": parsed_definitions,
                    "synonyms": _string_list(meaning.get("synonyms")),
                    "antonyms": _string_list(meaning.get("antonyms")),
                })
    if not returned_words or not meanings:
        raise HTTPException(status_code=502, detail="The dictionary service returned no usable definitions.")

    source_url = f"{ENGLISH_DICTIONARY_API}/{quote(word, safe='-')}"
    return {
        "word": returned_words[0],
        "phonetic": next((item["text"] for item in phonetics if item["text"]), ""),
        "phonetics": phonetics,
        "origin": "\n".join(origins),
        "meanings": meanings,
        "source": {"name": "Free Dictionary API", "url": "https://dictionaryapi.dev/", "entry_url": source_url},
    }


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(item.strip() for item in value if isinstance(item, str) and item.strip()))


async def _word_lock(word: str) -> asyncio.Lock:
    async with _word_locks_guard:
        if len(_word_locks) >= 512:
            for cached_word in tuple(_word_locks):
                if not _word_locks[cached_word].locked():
                    _word_locks.pop(cached_word, None)
                if len(_word_locks) < 384:
                    break
        lock = _word_locks.get(word)
        if lock is None:
            lock = asyncio.Lock()
            _word_locks[word] = lock
        return lock


async def ensure_dictionary_indexes(database: Any) -> None:
    await database.dictionary_cache.create_index(
        [("normalized_word", ASCENDING)], unique=True, name="unique_dictionary_cache_word"
    )
    await database.dictionary_cache.create_index(
        [("expires_at", ASCENDING)], expireAfterSeconds=0, name="expire_dictionary_cache"
    )


def create_dictionary_router(
    get_database: Any,
    current_user: Any,
    require_admin: Any,
    require_feature: Any | None = None,
) -> APIRouter:
    dependencies = [Depends(require_feature("legal_dictionary"))] if require_feature else []
    router = APIRouter(tags=["Dictionary"], dependencies=dependencies)
    database_dependency = Depends(get_database)
    user_dependency = Depends(current_user)
    admin_dependency = Depends(require_admin)

    @router.get("/api/dictionary/english/{word}")
    async def english_lookup(
        word: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        normalized = unicodedata.normalize("NFC", word.strip()).casefold()
        if (
            len(normalized) > 80
            or not normalized
            or not normalized[0].isalpha()
            or not all(character.isalpha() or character in "'-’" for character in normalized)
        ):
            raise HTTPException(status_code=422, detail="Search for one English word using letters, apostrophes, or hyphens.")
        now = _now()

        async def cached_result() -> dict[str, Any] | None:
            cached = await database.dictionary_cache.find_one({
                "normalized_word": normalized,
                "expires_at": {"$gt": now},
            })
            if not cached:
                return None
            return {**cached["entry"], "cached": True}

        existing = await cached_result()
        if existing:
            return existing

        lock = await _word_lock(normalized)
        async with lock:
            now = _now()
            existing = await cached_result()
            if existing:
                return existing
            await _consume_provider_quota(
                database,
                user,
                "dictionary-english",
                limit=30,
                global_limit=180,
                limit_message="Dictionary search limit reached. Try again shortly.",
            )
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=3.0)) as client:
                    response = await client.get(f"{ENGLISH_DICTIONARY_API}/{quote(normalized, safe='-')}", headers={"Accept": "application/json"})
            except httpx.TimeoutException:
                raise HTTPException(status_code=504, detail="The dictionary service took too long to respond. Try again.") from None
            except httpx.HTTPError as error:
                logger.warning("English dictionary upstream request failed exception_type=%s", type(error).__name__)
                raise HTTPException(status_code=502, detail="The dictionary service could not be reached. Try again shortly.") from None
            if response.status_code == 404:
                raise HTTPException(status_code=404, detail="No English dictionary entry was found for that word.")
            if response.status_code == 429:
                raise HTTPException(status_code=503, detail="The dictionary service is busy. Try again shortly.")
            if response.status_code >= 400:
                logger.warning("English dictionary upstream returned HTTP %s", response.status_code)
                raise HTTPException(status_code=502, detail="The dictionary service could not complete the request.")
            try:
                entry = _normalise_api_payload(response.json(), normalized)
            except ValueError:
                raise HTTPException(status_code=502, detail="The dictionary service returned unreadable data.") from None
            now = _now()
            try:
                await database.dictionary_cache.update_one(
                    {"normalized_word": normalized},
                    {"$set": {
                        "normalized_word": normalized,
                        "entry": entry,
                        "fetched_at": now,
                        "expires_at": now + ENGLISH_DICTIONARY_TTL,
                    }},
                    upsert=True,
                )
            except DuplicateKeyError:
                # Another worker won the cache insert. Its cache entry is the canonical response.
                winner = await cached_result()
                if winner:
                    return winner
                raise
            return {**entry, "cached": False}

    @router.get("/api/dictionary/legal/search")
    async def search_legal_terms(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        q: str = Query(default="", max_length=120),
        category: str | None = Query(default=None, max_length=80),
        limit: int = Query(default=24, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=10000),
    ) -> dict[str, Any]:
        filters: list[dict[str, Any]] = [
            {"is_active": {"$ne": False}},
            {"sources.0": {"$exists": True}},
        ]
        if category and category.strip():
            filters.append({"category": category.strip().casefold()})
        if q.strip():
            pattern = {"$regex": re.escape(q.strip()), "$options": "i"}
            filters.append({"$or": [
                {"term": pattern}, {"search_text": pattern}, {"hindi_meaning": pattern},
                {"hindi_romanized": pattern}, {"legal_definition": pattern},
                {"simple_english": pattern}, {"category": pattern}, {"alternative_terms": pattern},
            ]})
        query: dict[str, Any] = {"$and": filters}
        total = await database.knowledge_terms.count_documents(query)
        items = await database.knowledge_terms.find(query).sort("term", ASCENDING).skip(offset).limit(limit).to_list(length=limit)
        return {"items": [_legal_document(item) for item in items], "total": total, "limit": limit, "offset": offset}

    @router.get("/api/dictionary/legal/categories")
    async def legal_categories(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, list[str]]:
        items = await database.knowledge_terms.find({
            "is_active": {"$ne": False}, "sources.0": {"$exists": True},
        }).to_list(length=1000)
        categories = sorted(
            set(LEGAL_DICTIONARY_CATEGORIES)
            | {str(item.get("category", "other")) for item in items if item.get("category")}
        )
        return {"items": categories}

    @router.get("/api/dictionary/legal/related/{slug}")
    async def related_legal_terms(
        slug: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        limit: int = Query(default=8, ge=1, le=20),
    ) -> dict[str, list[dict[str, Any]]]:
        term = await database.knowledge_terms.find_one({
            "term_key": slug, "is_active": {"$ne": False}, "sources.0": {"$exists": True},
        })
        if not term:
            raise HTTPException(status_code=404, detail="Legal dictionary term not found")
        related = [str(value).casefold() for value in term.get("related_terms", [])]
        if not related:
            return {"items": []}
        candidates = await database.knowledge_terms.find({
            "is_active": {"$ne": False}, "sources.0": {"$exists": True},
        }).to_list(length=1000)
        candidates_by_name = {str(item.get("term", "")).casefold(): item for item in candidates}
        results = []
        for name in related:
            match = candidates_by_name.get(name)
            if match and match.get("term_key") != slug:
                results.append(_legal_document(match))
            if len(results) >= limit:
                break
        return {"items": results}

    @router.get("/api/dictionary/legal/{slug}")
    async def get_legal_term(
        slug: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        document = await database.knowledge_terms.find_one({
            "term_key": slug, "is_active": {"$ne": False}, "sources.0": {"$exists": True},
        })
        if not document:
            raise HTTPException(status_code=404, detail="Legal dictionary term not found")
        return _legal_document(document)

    @router.get("/api/admin/dictionary/legal/uncited")
    async def list_uncited_legal_terms(
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, list[dict[str, Any]]]:
        items = await database.knowledge_terms.find({
            "is_active": {"$ne": False},
            "$or": [{"sources": {"$exists": False}}, {"sources": []}],
        }).sort("term", ASCENDING).to_list(length=1000)
        return {"items": [_legal_document(item) for item in items]}

    @router.post("/api/admin/dictionary/legal", status_code=status.HTTP_201_CREATED)
    async def create_legal_term(
        body: LegalTermRequest,
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        slug = _slugify(body.term)
        if not slug:
            raise HTTPException(status_code=422, detail="The term must contain at least one English letter or number.")
        now = _now()
        document = _stored_term(body, slug, user, now)
        try:
            await database.knowledge_terms.insert_one(document)
        except DuplicateKeyError:
            raise HTTPException(status_code=409, detail="A dictionary entry with that term already exists.") from None
        return _legal_document(document)

    @router.put("/api/admin/dictionary/legal/{slug}")
    async def update_legal_term(
        slug: str,
        body: LegalTermRequest,
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        existing = await database.knowledge_terms.find_one({"term_key": slug, "is_active": {"$ne": False}})
        if not existing:
            raise HTTPException(status_code=404, detail="Legal dictionary term not found")
        now = _now()
        document = _stored_term(body, slug, user, now)
        document.pop("_id", None)
        document.pop("created_at", None)
        document.pop("created_by", None)
        try:
            await database.knowledge_terms.update_one({"term_key": slug}, {"$set": document})
        except DuplicateKeyError:
            raise HTTPException(status_code=409, detail="A dictionary entry with that term already exists.") from None
        return _legal_document({**existing, **document})

    @router.delete("/api/admin/dictionary/legal/{slug}", status_code=status.HTTP_204_NO_CONTENT)
    async def archive_legal_term(
        slug: str,
        user: dict[str, Any] = admin_dependency,
        database: Any = database_dependency,
    ) -> None:
        result = await database.knowledge_terms.update_one(
            {"term_key": slug, "is_active": {"$ne": False}},
            {"$set": {"is_active": False, "archived_at": _now(), "archived_by": str(user.get("email", user.get("_id", "")))}}
        )
        if not result.modified_count:
            raise HTTPException(status_code=404, detail="Legal dictionary term not found")

    return router


def _stored_term(body: LegalTermRequest, slug: str, user: dict[str, Any], now: datetime) -> dict[str, Any]:
    verification_status = body.verification_status
    return {
        "term_key": slug,
        "term": body.term,
        "alternative_terms": body.alternative_terms,
        "simple_english": body.simple_explanation,
        "legal_definition": body.english_definition,
        "definition_basis": "admin_curated",
        "hindi_meaning": body.hindi_equivalent or "",
        "hindi_romanized": body.hindi_romanized or "",
        "hindi_verification_status": body.hindi_verification_status if body.hindi_equivalent else "not_available",
        "example": body.example,
        "legal_context": body.legal_context,
        "related_terms": body.related_terms,
        "related_acts": body.related_acts,
        "category": body.legal_category.strip().casefold(),
        "sources": [source.model_dump() for source in body.sources],
        "official_source_url": body.official_source_url,
        "source_publisher": body.source_publisher.strip(),
        "search_text": " ".join([
            body.term, " ".join(body.alternative_terms), body.simple_explanation, body.english_definition,
            body.hindi_equivalent or "", body.hindi_romanized or "",
            body.legal_category, " ".join(body.related_terms),
        ]).casefold(),
        "verification_status": verification_status,
        "verification_notes": body.verification_notes,
        "verified_by": str(user.get("email", user.get("_id", ""))) if verification_status == "verified" else None,
        "verified_at": now if verification_status == "verified" else None,
        "last_verified_at": now if verification_status == "verified" else None,
        "hindi_verified_by": str(user.get("email", user.get("_id", "")))
        if body.hindi_equivalent and body.hindi_verification_status == "verified" else None,
        "hindi_verified_at": now
        if body.hindi_equivalent and body.hindi_verification_status == "verified" else None,
        "created_at": now,
        "created_by": str(user.get("email", user.get("_id", ""))),
        "updated_by": str(user.get("email", user.get("_id", ""))),
        "updated_at": now,
        "is_active": True,
    }
