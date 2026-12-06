from __future__ import annotations

import asyncio
import html
import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

import httpx
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError

from backend.knowledge_content import LESSONS, TERMS

logger = logging.getLogger(__name__)
INDIACODE_API = "https://indiacode.ecourtsindia.com/api/v1"
GOOGLE_TRANSLATE_API = "https://translation.googleapis.com/language/translate/v2"
MAX_TRANSLATION_CHARS = 1000
TRANSLATIONS_PER_USER_HOUR = 20


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TranslationRequest(RequestModel):
    text: str = Field(min_length=1, max_length=MAX_TRANSLATION_CHARS)
    source_language: Literal["en", "hi"]
    target_language: Literal["en", "hi"]
    confirm_non_sensitive: bool = False

    @field_validator("text")
    @classmethod
    def clean_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Enter a word, phrase, or short sentence")
        return value

    @model_validator(mode="after")
    def validate_language_pair(self):
        if self.source_language == self.target_language:
            raise ValueError("Choose two different languages")
        return self


class BookmarkRequest(RequestModel):
    item_type: Literal["term", "lesson"]
    item_id: str = Field(min_length=1, max_length=100, pattern=r"^[a-z0-9-]+$")


class QuizSubmission(RequestModel):
    answers: list[int] = Field(min_length=1, max_length=10)


def _normalise(value: str) -> str:
    return " ".join(value.casefold().split())


def _term_document(term: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in term.items() if key not in {"_id", "search_text", "term_search", "hindi_search", "romanized_search"}}


def _lesson_document(lesson: dict[str, Any], *, include_answers: bool = False) -> dict[str, Any]:
    document = {key: value for key, value in lesson.items() if key != "_id"}
    if not include_answers:
        document["quiz"] = [
            {key: value for key, value in question.items() if key not in {"correct_index", "explanation"}}
            for question in lesson.get("quiz", [])
        ]
    return document


async def seed_knowledge_content(database: Any) -> None:
    """Add curated seed entries only when a stable key is not already present."""
    for entry in TERMS:
        document = dict(entry)
        document["term_search"] = _normalise(entry["term"])
        document["hindi_search"] = _normalise(entry["hindi_meaning"])
        document["romanized_search"] = _normalise(entry["hindi_romanized"])
        document["search_text"] = _normalise(" ".join([
            entry["term"], entry["simple_english"], entry["legal_definition"],
            entry["hindi_meaning"], entry["hindi_romanized"],
            entry["category"], " ".join(entry["related_terms"]),
        ]))
        await database.knowledge_terms.update_one(
            {"term_key": entry["term_key"]},
            {"$setOnInsert": document},
            upsert=True,
        )
    for lesson in LESSONS:
        await database.knowledge_lessons.update_one(
            {"lesson_key": lesson["lesson_key"]},
            {"$setOnInsert": lesson},
            upsert=True,
        )


async def _provider_json(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    provider_name: str,
    expected_list_field: str | None = None,
    expected_fields: tuple[str, ...] = (),
) -> dict[str, Any]:
    try:
        request_headers = {"Accept": "application/json", **(headers or {})}
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
            response = await client.get(url, params=params, headers=request_headers)
    except httpx.TimeoutException:
        logger.warning("%s request timed out", provider_name)
        raise HTTPException(status_code=504, detail=f"{provider_name} took too long to respond. Try again.") from None
    except (httpx.ConnectError, httpx.ProxyError) as error:
        logger.warning("%s connection failed (%s)", provider_name, type(error).__name__)
        raise HTTPException(
            status_code=502,
            detail=f"{provider_name} could not be reached from this server. Check server network access and retry.",
        ) from None
    except httpx.HTTPError as error:
        logger.warning("%s request failed (%s)", provider_name, type(error).__name__)
        raise HTTPException(status_code=502, detail=f"{provider_name} request failed. Retry shortly.") from None

    if response.status_code == 429:
        raise HTTPException(status_code=429, detail=f"{provider_name} rate limit reached. Try again shortly.")
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail=f"No matching record was found in {provider_name}.")
    if response.status_code >= 400:
        logger.warning("%s returned HTTP %s", provider_name, response.status_code)
        raise HTTPException(status_code=502, detail=f"{provider_name} could not complete the request.")
    try:
        payload = response.json()
    except ValueError:
        raise HTTPException(status_code=502, detail=f"{provider_name} returned an unreadable response.") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=502, detail=f"{provider_name} returned an unexpected response.")
    if expected_list_field and not isinstance(payload.get(expected_list_field), list):
        logger.warning("%s returned JSON without the expected %s list", provider_name, expected_list_field)
        raise HTTPException(status_code=502, detail=f"{provider_name} returned an unexpected response format.")
    if expected_fields and not any(field in payload for field in expected_fields):
        logger.warning("%s returned JSON without an expected %s field", provider_name, " or ".join(expected_fields))
        raise HTTPException(status_code=502, detail=f"{provider_name} returned an unexpected response format.")
    return payload


async def _consume_translation_quota(database: Any, user: dict[str, Any]) -> None:
    now = datetime.now(timezone.utc)
    hour_start = now.replace(minute=0, second=0, microsecond=0)
    usage_key = f"{user['_id']}:google-translate:{hour_start:%Y%m%d%H}"
    try:
        usage = await database.knowledge_usage.find_one_and_update(
            {"usage_key": usage_key},
            {
                "$inc": {"count": 1},
                "$setOnInsert": {
                    "usage_key": usage_key,
                    "user_id": user["_id"],
                    "provider": "google-translate",
                    "window_start": hour_start,
                    "expires_at": hour_start + timedelta(hours=2),
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        usage = await database.knowledge_usage.find_one_and_update(
            {"usage_key": usage_key},
            {"$inc": {"count": 1}},
            return_document=ReturnDocument.AFTER,
        )
    if usage and usage.get("count", 0) > TRANSLATIONS_PER_USER_HOUR:
        raise HTTPException(status_code=429, detail="Translation limit reached. Try again next hour.")


async def _consume_provider_quota(
    database: Any,
    user: dict[str, Any],
    provider: str,
    limit: int,
    *,
    global_limit: int | None = None,
    limit_message: str = "IndiaCode request limit reached. Try again shortly.",
) -> None:
    now = datetime.now(timezone.utc)
    minute_start = now.replace(second=0, microsecond=0)
    if global_limit is None:
        global_limit = 25 if provider == "indiacode-search" else 240
    for scope, scope_limit in ((str(user["_id"]), limit), ("all-users", global_limit)):
        usage_key = f"{scope}:{provider}:{minute_start:%Y%m%d%H%M}"
        inserted = {
            "usage_key": usage_key,
            "provider": provider,
            "window_start": minute_start,
            "expires_at": minute_start + timedelta(minutes=2),
        }
        if scope != "all-users":
            inserted["user_id"] = user["_id"]
        try:
            usage = await database.knowledge_usage.find_one_and_update(
                {"usage_key": usage_key},
                {
                    "$inc": {"count": 1},
                    "$setOnInsert": inserted,
                },
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            usage = await database.knowledge_usage.find_one_and_update(
                {"usage_key": usage_key},
                {"$inc": {"count": 1}},
                return_document=ReturnDocument.AFTER,
            )
        if usage and usage.get("count", 0) > scope_limit:
            raise HTTPException(status_code=429, detail=limit_message)


def create_knowledge_router(
    get_database: Any,
    current_user: Any,
    require_feature: Any | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/knowledge", tags=["Legal Knowledge Hub"])
    dictionary_dependencies = [Depends(require_feature("legal_dictionary"))] if require_feature else []
    pro_dependencies = [Depends(require_feature("legal_knowledge_hub"))] if require_feature else []
    dictionary_router = APIRouter(
        tags=["Legal Knowledge Hub"],
        dependencies=dictionary_dependencies,
    )
    pro_router = APIRouter(
        tags=["Legal Knowledge Hub"],
        dependencies=pro_dependencies,
    )
    database_dependency = Depends(get_database)
    user_dependency = Depends(current_user)

    @router.get("/providers")
    async def get_provider_status(
        user: dict[str, Any] = user_dependency,
    ) -> dict[str, Any]:
        return {
            "translation_service_available": bool(os.getenv("GOOGLE_TRANSLATE_API_KEY", "").strip()),
            "law_library": "IndiaCode",
            "case_search": "IndiaCode judgments by Act and provision",
        }

    @dictionary_router.get("/dictionary")
    async def search_dictionary(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        q: str = Query(default="", max_length=100),
        category: str | None = Query(default=None, max_length=40),
        limit: int = Query(default=20, ge=1, le=50),
        offset: int = Query(default=0, ge=0, le=10000),
    ) -> dict[str, Any]:
        filters: list[dict[str, Any]] = []
        if q.strip():
            filters.append({"search_text": {"$regex": re.escape(q.strip()), "$options": "i"}})
        if category and category.strip():
            filters.append({"category": category.strip().casefold()})
        query: dict[str, Any] = {"$and": filters} if filters else {}
        total = await database.knowledge_terms.count_documents(query)
        items = await database.knowledge_terms.find(query).sort("term", ASCENDING).skip(offset).limit(limit).to_list(length=limit)
        return {"items": [_term_document(item) for item in items], "total": total, "limit": limit, "offset": offset}

    @dictionary_router.get("/dictionary/{term_key}")
    async def get_dictionary_term(
        term_key: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        term = await database.knowledge_terms.find_one({"term_key": term_key})
        if not term:
            raise HTTPException(status_code=404, detail="Dictionary term not found")
        return _term_document(term)

    @router.post("/translate")
    async def translate_text(
        body: TranslationRequest,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        normalized = _normalise(body.text)
        term = await database.knowledge_terms.find_one({
            "$or": [
                {"term_search": normalized},
                {"hindi_search": normalized},
                {"romanized_search": normalized},
            ]
        })
        if term:
            translated = term["hindi_meaning"] if body.target_language == "hi" else term["term"]
            return {
                "original_text": body.text,
                "translated_text": translated,
                "source_language": body.source_language,
                "target_language": body.target_language,
                "is_approximate": True,
                "provider": "curated_dictionary",
                "term_key": term["term_key"],
                "simple_english": term["simple_english"],
                "legal_definition": term["legal_definition"],
                "hindi_meaning": term["hindi_meaning"],
                "hindi_romanized": term["hindi_romanized"],
                "example": term["example"],
                "legal_context": term["legal_context"],
                "note": "Approximate legal-language match. The exact meaning depends on context.",
                "sources": term.get("sources", []),
            }

        api_key = os.getenv("GOOGLE_TRANSLATE_API_KEY", "").strip()
        if not api_key:
            raise HTTPException(
                status_code=503,
                detail="This phrase is not in the curated dictionary. Configure GOOGLE_TRANSLATE_API_KEY to enable sentence translation.",
            )
        if not body.confirm_non_sensitive:
            raise HTTPException(
                status_code=428,
                detail="Confirm that the text contains no confidential client or case information before using the external translation service.",
            )
        await _consume_translation_quota(database, user)
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(
                    GOOGLE_TRANSLATE_API,
                    params={"key": api_key},
                    json={
                        "q": body.text,
                        "source": body.source_language,
                        "target": body.target_language,
                        "format": "text",
                    },
                )
        except httpx.TimeoutException:
            logger.warning("Google Translate request timed out")
            raise HTTPException(status_code=504, detail="Translation took too long to respond. Try again.") from None
        except httpx.HTTPError as error:
            logger.warning("Google Translate request failed (%s)", type(error).__name__)
            raise HTTPException(status_code=502, detail="Could not reach the translation service. Try again later.") from None
        if response.status_code == 429:
            raise HTTPException(status_code=429, detail="Translation provider quota reached. Try again later.")
        if response.status_code >= 400:
            logger.warning("Google Translate returned HTTP %s", response.status_code)
            raise HTTPException(status_code=502, detail="The translation service could not complete the request.")
        try:
            translation = response.json()["data"]["translations"][0]["translatedText"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise HTTPException(status_code=502, detail="The translation service returned an unreadable response.") from None
        return {
            "original_text": body.text,
            "translated_text": html.unescape(translation),
            "source_language": body.source_language,
            "target_language": body.target_language,
            "is_approximate": True,
            "provider": "Google Cloud Translation",
            "term_key": None,
            "simple_english": None,
            "legal_definition": None,
            "hindi_meaning": None,
            "hindi_romanized": None,
            "example": None,
            "legal_context": None,
            "note": "Machine translation is approximate and is not a certified legal translation.",
            "sources": [],
        }

    @pro_router.get("/laws/subjects")
    async def list_law_subjects(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        await _consume_provider_quota(database, user, "indiacode-general", 60)
        return await _provider_json(
            f"{INDIACODE_API}/subjects",
            provider_name="IndiaCode",
            expected_list_field="results",
        )

    @pro_router.get("/laws/search")
    async def search_laws(
        q: str = Query(min_length=2, max_length=160),
        kind: Literal["act", "section", "rule", "listed"] | None = None,
        limit: int = Query(default=10, ge=1, le=50),
        offset: int = Query(default=0, ge=0, le=10000),
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        await _consume_provider_quota(database, user, "indiacode-search", 25)
        params: dict[str, Any] = {"q": q.strip(), "limit": limit, "offset": offset}
        if kind:
            params["kind"] = kind
        return await _provider_json(
            f"{INDIACODE_API}/search",
            params=params,
            provider_name="IndiaCode",
            expected_list_field="results",
        )

    @pro_router.get("/laws/acts")
    async def list_acts(
        q: str = Query(default="", max_length=120),
        ministry: str | None = Query(default=None, max_length=120),
        year: int | None = Query(default=None, ge=1700, le=2200),
        jurisdiction: Literal["central", "state"] | None = None,
        subject: str | None = Query(default=None, max_length=50, pattern=r"^[a-z0-9-]+$"),
        in_force: bool | None = None,
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=10000),
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        await _consume_provider_quota(database, user, "indiacode-general", 60)
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if q.strip():
            params["q"] = q.strip()
        if ministry and ministry.strip():
            params["ministry"] = ministry.strip()
        if year is not None:
            params["year"] = year
        if jurisdiction:
            params["jurisdiction"] = jurisdiction
        if subject:
            params["subject"] = subject
        if in_force is not None:
            params["in_force"] = "1" if in_force else "0"
        return await _provider_json(
            f"{INDIACODE_API}/acts",
            params=params,
            provider_name="IndiaCode",
            expected_list_field="acts",
        )

    @pro_router.get("/laws/acts/{act_id}")
    async def get_act(
        act_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        if not re.fullmatch(r"[a-z0-9-]{1,100}", act_id):
            raise HTTPException(status_code=422, detail="Invalid Act identifier")
        await _consume_provider_quota(database, user, "indiacode-general", 60)
        return await _provider_json(
            f"{INDIACODE_API}/acts/{act_id}",
            provider_name="IndiaCode",
            expected_fields=("act",),
        )

    @pro_router.get("/laws/acts/{act_id}/provisions/{unit}/{number}")
    async def get_provision(
        act_id: str,
        unit: Literal["section", "article", "rule"],
        number: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        if not re.fullmatch(r"[a-z0-9-]{1,100}", act_id):
            raise HTTPException(status_code=422, detail="Invalid Act or provision identifier")
        if unit == "rule" and act_id == "cpc":
            if not re.fullmatch(r"[A-Za-z0-9-]{1,20}:[A-Za-z0-9-]{1,20}", number):
                raise HTTPException(
                    status_code=422,
                    detail="For CPC rules, enter the Order and Rule as order:rule (for example 7:11).",
                )
            order, rule = number.split(":", maxsplit=1)
            url = f"{INDIACODE_API}/cpc/order/{order}/rule/{rule}"
        else:
            if not re.fullmatch(r"[A-Za-z0-9-]{1,40}", number):
                raise HTTPException(status_code=422, detail="Invalid Act or provision identifier")
            url = f"{INDIACODE_API}/{act_id}/{unit}/{number}"
        await _consume_provider_quota(database, user, "indiacode-general", 60)
        return await _provider_json(
            url,
            provider_name="IndiaCode",
            expected_fields=(unit, "section") if unit == "article" else (unit,),
        )

    @pro_router.get("/case-law/search")
    async def search_case_law(
        act: str = Query(min_length=1, max_length=100, pattern=r"^[a-z0-9-]+$"),
        section: str = Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9-]+$"),
        court: Literal["SC", "HC", "DC"] | None = None,
        limit: int = Query(default=10, ge=1, le=50),
        offset: int = Query(default=0, ge=0, le=10000),
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        await _consume_provider_quota(database, user, "indiacode-search", 25)
        params: dict[str, Any] = {"act": act, "section": section, "limit": limit, "offset": offset}
        if court:
            params["court"] = court
        return await _provider_json(
            f"{INDIACODE_API}/judgments",
            params=params,
            provider_name="IndiaCode",
            expected_list_field="judgments",
        )

    @pro_router.get("/lessons/daily-word")
    async def daily_word(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        terms = await database.knowledge_terms.find({}).sort("term", ASCENDING).to_list(length=200)
        if not terms:
            raise HTTPException(status_code=503, detail="The legal dictionary is not ready")
        today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        day_number = (today - date(2025, 1, 1)).days
        return {"date": today.isoformat(), "term": _term_document(terms[day_number % len(terms)])}

    @pro_router.get("/lessons")
    async def list_lessons(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        lessons = await database.knowledge_lessons.find({}).sort("title", ASCENDING).to_list(length=100)
        return {"items": [_lesson_document(lesson) for lesson in lessons], "total": len(lessons)}

    @pro_router.get("/lessons/{lesson_key}")
    async def get_lesson(
        lesson_key: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        lesson = await database.knowledge_lessons.find_one({"lesson_key": lesson_key})
        if not lesson:
            raise HTTPException(status_code=404, detail="Lesson not found")
        return _lesson_document(lesson)

    @pro_router.post("/lessons/{lesson_key}/quiz")
    async def submit_quiz(
        lesson_key: str,
        body: QuizSubmission,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        lesson = await database.knowledge_lessons.find_one({"lesson_key": lesson_key})
        if not lesson:
            raise HTTPException(status_code=404, detail="Lesson not found")
        questions = lesson.get("quiz", [])
        if len(body.answers) != len(questions):
            raise HTTPException(status_code=422, detail="Submit one answer for each question")
        if any(answer < 0 or answer >= len(question["choices"]) for answer, question in zip(body.answers, questions, strict=True)):
            raise HTTPException(status_code=422, detail="One or more quiz answers are invalid")
        correct = sum(answer == question["correct_index"] for answer, question in zip(body.answers, questions, strict=True))
        now = datetime.now(timezone.utc)
        progress_key = f"{user['_id']}:lesson:{lesson_key}"
        previous = await database.knowledge_progress.find_one({"progress_key": progress_key})
        progress = {
            "progress_key": progress_key,
            "user_id": user["_id"],
            "lesson_key": lesson_key,
            "score": correct,
            "question_count": len(questions),
            "completed": correct == len(questions),
            "completed_at": now if correct == len(questions) else None,
            "updated_at": now,
            "attempts": (previous or {}).get("attempts", 0) + 1,
        }
        if previous:
            await database.knowledge_progress.update_one({"progress_key": progress_key}, {"$set": progress})
        else:
            try:
                await database.knowledge_progress.insert_one(progress)
            except DuplicateKeyError:
                previous = await database.knowledge_progress.find_one({"progress_key": progress_key})
                progress["attempts"] = (previous or {}).get("attempts", 0) + 1
                await database.knowledge_progress.update_one({"progress_key": progress_key}, {"$set": progress})
        return {
            "score": correct,
            "total": len(questions),
            "completed": progress["completed"],
            "results": [
                {
                    "correct": answer == question["correct_index"],
                    "correct_index": question["correct_index"],
                    "explanation": question["explanation"],
                }
                for answer, question in zip(body.answers, questions, strict=True)
            ],
        }

    @pro_router.get("/progress")
    async def get_learning_progress(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        progress = await database.knowledge_progress.find({"user_id": user["_id"]}).sort("updated_at", DESCENDING).to_list(length=100)
        return {
            "items": [
                {key: value for key, value in item.items() if key not in {"_id", "progress_key", "user_id"}}
                for item in progress
            ],
            "total": len(progress),
        }

    @pro_router.get("/bookmarks")
    async def list_bookmarks(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        bookmarks = await database.knowledge_bookmarks.find({"user_id": user["_id"]}).sort("created_at", DESCENDING).to_list(length=200)
        items = []
        for bookmark in bookmarks:
            collection = database.knowledge_terms if bookmark["item_type"] == "term" else database.knowledge_lessons
            key_field = "term_key" if bookmark["item_type"] == "term" else "lesson_key"
            saved_item = await collection.find_one({key_field: bookmark["item_id"]})
            items.append({
                "item_type": bookmark["item_type"],
                "item_id": bookmark["item_id"],
                "created_at": bookmark["created_at"],
                "item": _term_document(saved_item) if saved_item and bookmark["item_type"] == "term" else (
                    _lesson_document(saved_item) if saved_item else None
                ),
            })
        return {"items": items, "total": len(items)}

    @pro_router.post("/bookmarks", status_code=status.HTTP_201_CREATED)
    async def save_bookmark(
        body: BookmarkRequest,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        collection = database.knowledge_terms if body.item_type == "term" else database.knowledge_lessons
        key_field = "term_key" if body.item_type == "term" else "lesson_key"
        if not await collection.find_one({key_field: body.item_id}):
            raise HTTPException(status_code=404, detail="Knowledge item not found")
        bookmark_key = f"{user['_id']}:{body.item_type}:{body.item_id}"
        existing = await database.knowledge_bookmarks.find_one({"bookmark_key": bookmark_key})
        if not existing:
            try:
                await database.knowledge_bookmarks.insert_one({
                    "bookmark_key": bookmark_key,
                    "user_id": user["_id"],
                    "item_type": body.item_type,
                    "item_id": body.item_id,
                    "created_at": datetime.now(timezone.utc),
                })
            except DuplicateKeyError:
                pass
        return {"saved": True, "item_type": body.item_type, "item_id": body.item_id}

    @pro_router.delete("/bookmarks/{item_type}/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_bookmark(
        item_type: Literal["term", "lesson"],
        item_id: str,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> None:
        bookmark_key = f"{user['_id']}:{item_type}:{item_id}"
        await database.knowledge_bookmarks.delete_one({"bookmark_key": bookmark_key, "user_id": user["_id"]})

    router.include_router(dictionary_router)
    router.include_router(pro_router)
    return router


async def ensure_knowledge_indexes(database: Any) -> None:
    await database.knowledge_terms.create_index([("term_key", ASCENDING)], unique=True, name="unique_knowledge_term")
    await database.knowledge_terms.create_index([("category", ASCENDING), ("term", ASCENDING)], name="knowledge_term_category")
    await database.knowledge_lessons.create_index([("lesson_key", ASCENDING)], unique=True, name="unique_knowledge_lesson")
    await database.knowledge_bookmarks.create_index([("bookmark_key", ASCENDING)], unique=True, name="unique_knowledge_bookmark")
    await database.knowledge_bookmarks.create_index([("user_id", ASCENDING), ("created_at", DESCENDING)], name="user_knowledge_bookmarks")
    await database.knowledge_progress.create_index([("progress_key", ASCENDING)], unique=True, name="unique_knowledge_progress")
    await database.knowledge_progress.create_index([("user_id", ASCENDING), ("updated_at", DESCENDING)], name="user_knowledge_progress")
    await database.knowledge_usage.create_index([("usage_key", ASCENDING)], unique=True, name="unique_knowledge_usage_window")
    await database.knowledge_usage.create_index([("expires_at", ASCENDING)], expireAfterSeconds=0, name="expire_knowledge_usage")
