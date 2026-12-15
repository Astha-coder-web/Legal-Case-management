from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator
from pymongo import ASCENDING, DESCENDING
from pymongo.errors import DuplicateKeyError

from backend.dictionary_search import WIKIMEDIA_USER_AGENT
from backend.dictionary_sources.common import get_with_retry, normalized_title, plain_text, safe_official_url, wikimedia_headers
from backend.dictionary_sources.wikipedia import _relevance
from backend.knowledge_hub import _consume_provider_quota

logger = logging.getLogger(__name__)
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
WIKI_HOME = "https://en.wikipedia.org/"
INDIA_CODE_SEARCH = "https://www.indiacode.nic.in/handle/123456789/1362/simple-search"
MAX_ARTICLE_CHARS = 16_000
_YEAR_RE = re.compile(r"\b((?:18|19|20|21)\d{2})\b")


class SaveLawRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_id: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=300)
    wikipedia_url: HttpUrl

    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Article title cannot be blank")
        return value

    @field_validator("wikipedia_url")
    @classmethod
    def validate_wikipedia_url(cls, value: HttpUrl) -> HttpUrl:
        if value.scheme != "https" or value.host != "en.wikipedia.org" or not value.path.startswith("/wiki/"):
            raise ValueError("A canonical English Wikipedia article URL is required")
        return value


class ReadingProgressRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    progress_percent: int = Field(ge=0, le=100)


def _article_url(title: str) -> str:
    return f"{WIKI_HOME}wiki/{quote(title.replace(' ', '_'), safe='()_-')}"


def _india_code_url(title: str) -> str:
    query = urlencode({"query": title, "sam_handle": "123456789/1362"})
    return f"{INDIA_CODE_SEARCH}?{query}"


def _unique_strings(values: list[Any], *, maximum: int = 20) -> list[str]:
    output: list[str] = []
    seen: set[str] = set()
    for value in values:
        if isinstance(value, str) and (cleaned := value.strip()) and cleaned.casefold() not in seen:
            output.append(cleaned)
            seen.add(cleaned.casefold())
        if len(output) >= maximum:
            break
    return output


def _search_suggestion(query: str, search_info: dict[str, Any]) -> str | None:
    suggestion = search_info.get("suggestion") or search_info.get("rewrittenquery")
    if not isinstance(suggestion, str):
        return None
    suggestion = " ".join(suggestion.split())
    if not suggestion or suggestion.casefold() == query.casefold():
        return None
    query_years = _YEAR_RE.findall(query)
    suggestion_years = _YEAR_RE.findall(suggestion)
    if query_years and query_years != suggestion_years:
        return None
    similarity = SequenceMatcher(None, normalized_title(query), normalized_title(suggestion)).ratio()
    return suggestion if similarity >= 0.72 else None


def _public_saved_law(document: dict[str, Any]) -> dict[str, Any]:
    return {
        "page_id": document["page_id"],
        "title": document["title"],
        "wikipedia_url": document["wikipedia_url"],
        "saved_at": document["saved_at"].isoformat(),
        "progress_percent": document.get("progress_percent", 0),
        "updated_at": document.get("updated_at", document["saved_at"]).isoformat(),
    }


def create_indian_laws_router(
    get_database: Any,
    current_user: Any,
    require_feature: Any | None = None,
) -> APIRouter:
    dependencies = [Depends(require_feature("all_laws"))] if require_feature else []
    router = APIRouter(
        prefix="/api/knowledge/laws",
        tags=["Indian laws"],
        dependencies=dependencies,
    )
    database_dependency = Depends(get_database)
    user_dependency = Depends(current_user)

    async def wiki_request(client: httpx.AsyncClient, params: dict[str, str]) -> dict[str, Any]:
        if not WIKIMEDIA_USER_AGENT:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Wikipedia lookup is not configured. Set WIKIMEDIA_USER_AGENT or PUBLIC_APP_URL.",
            )
        try:
            response = await get_with_retry(
                client,
                WIKIPEDIA_API,
                params=params,
                headers=wikimedia_headers(WIKIMEDIA_USER_AGENT),
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as error:
            logger.info("Wikipedia legal lookup failed error_type=%s", type(error).__name__)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Wikipedia is temporarily unavailable. Try again shortly.",
            ) from None
        if not isinstance(payload, dict) or payload.get("error"):
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Wikipedia returned an unreadable response. Try again shortly.",
            )
        return payload

    async def consume_quota(database: Any, user: dict[str, Any], operation: str) -> None:
        await _consume_provider_quota(
            database,
            user,
            f"indian-laws-{operation}",
            limit=30,
            global_limit=300,
            limit_message="Indian laws search is temporarily rate limited. Try again shortly.",
        )

    @router.get("/search")
    async def search_laws(
        response: Response,
        q: str = Query(min_length=2, max_length=120),
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        query = " ".join(q.split())
        if len(query) < 2 or len(query.split()) > 16 or any(ord(char) < 32 for char in query):
            raise HTTPException(status_code=422, detail="Enter a legal search up to 120 characters and 16 words.")
        response.headers["Cache-Control"] = "private, no-store"
        await consume_quota(database, user, "search")
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(8.0, connect=3.0),
            follow_redirects=True,
            headers={"Accept": "application/json"},
        ) as client:
            payload = await wiki_request(client, {
                "action": "query",
                "format": "json",
                "formatversion": "2",
                "list": "search",
                "srsearch": query,
                "srnamespace": "0",
                "srlimit": "8",
                "srinfo": "suggestion|rewrittenquery",
                "srprop": "snippet|timestamp|redirecttitle",
            })
        wiki_query = payload.get("query", {})
        if not isinstance(wiki_query, dict):
            wiki_query = {}
        search_info = wiki_query.get("searchinfo", {})
        if not isinstance(search_info, dict):
            search_info = {}
        rows = wiki_query.get("search", [])
        if not isinstance(rows, list):
            rows = []
        rows = [row for row in rows if isinstance(row, dict) and isinstance(row.get("title"), str) and isinstance(row.get("pageid"), int)]
        rows.sort(key=lambda row: (-_relevance(query, row["title"]), row.get("index", 999)))
        items = [{
            "page_id": row["pageid"],
            "title": row["title"],
            "snippet": plain_text(row.get("snippet", ""), max_length=420),
            "wikipedia_url": _article_url(row["title"]),
            "year": (match.group(1) if (match := _YEAR_RE.search(row["title"])) else None),
            "relevance": round(_relevance(query, row["title"]), 3),
        } for row in rows]
        return {
            "query": query,
            "items": items,
            "suggestion": _search_suggestion(query, search_info),
            "total": len(items),
            "source": "Wikipedia",
        }

    @router.get("/articles/{page_id}")
    async def get_article(
        page_id: int,
        response: Response,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        await consume_quota(database, user, "article")
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=3.0),
            follow_redirects=True,
            headers={"Accept": "application/json"},
        ) as client:
            payload = await wiki_request(client, {
                "action": "query",
                "format": "json",
                "formatversion": "2",
                "pageids": str(page_id),
                "redirects": "1",
                "prop": "extracts|info|pageprops|categories|extlinks|revisions",
                "explaintext": "1",
                "exchars": str(MAX_ARTICLE_CHARS),
                "exsectionformat": "plain",
                "inprop": "url",
                "cllimit": "20",
                "ellimit": "50",
                "rvprop": "timestamp",
            })
            try:
                section_payload = await wiki_request(client, {
                    "action": "parse",
                    "format": "json",
                    "formatversion": "2",
                    "pageid": str(page_id),
                    "prop": "sections|displaytitle",
                })
            except HTTPException:
                logger.info("Wikipedia legal article headings unavailable page_id=%s", page_id)
                section_payload = {}
        pages = payload.get("query", {}).get("pages", [])
        if not isinstance(pages, list) or not pages or not isinstance(pages[0], dict) or pages[0].get("missing"):
            raise HTTPException(status_code=404, detail="Wikipedia article not found")
        page = pages[0]
        title = str(page.get("title") or "").strip()
        if not title:
            raise HTTPException(status_code=404, detail="Wikipedia article not found")
        extract = plain_text(page.get("extract", ""), max_length=MAX_ARTICLE_CHARS)
        parsed_page = section_payload.get("parse", {})
        if not isinstance(parsed_page, dict):
            parsed_page = {}
        headings = parsed_page.get("sections", [])
        section_headings = [{
            "title": str(item.get("line", "")).strip(),
            "level": min(6, max(1, int(item.get("level", 1)))) if str(item.get("level", "1")).isdigit() else 1,
        } for item in headings if isinstance(item, dict) and str(item.get("line", "")).strip()][:30] if isinstance(headings, list) else []
        external_links = page.get("extlinks", [])
        india_code_links = []
        if isinstance(external_links, list):
            for link in external_links:
                raw_url = link.get("url") if isinstance(link, dict) else None
                safe_url = safe_official_url(raw_url)
                if safe_url and (urlsplit(safe_url).hostname or "").casefold().endswith("indiacode.nic.in"):
                    india_code_links.append(safe_url)
        india_code_links = _unique_strings(india_code_links, maximum=5)
        page_categories = page.get("categories", [])
        categories = [
            item["title"].removeprefix("Category:")
            for item in (page_categories if isinstance(page_categories, list) else [])
            if isinstance(item, dict) and isinstance(item.get("title"), str)
        ][:12]
        pageprops = page.get("pageprops")
        if not isinstance(pageprops, dict):
            pageprops = {}
        revision = page.get("revisions", [])
        last_updated = revision[0].get("timestamp") if isinstance(revision, list) and revision and isinstance(revision[0], dict) else None
        topics = {
            "purpose": [item["title"] for item in section_headings if re.search(r"purpose|objective|aim", item["title"], re.I)],
            "provisions": [item["title"] for item in section_headings if re.search(r"provision|section|article|feature", item["title"], re.I)],
            "amendments": [item["title"] for item in section_headings if re.search(r"amend", item["title"], re.I)],
            "history": [item["title"] for item in section_headings if re.search(r"history|background", item["title"], re.I)],
        }
        official_links = [{"label": "India Code", "url": url} for url in india_code_links]
        if not official_links:
            official_links = [{"label": "Search this title on India Code", "url": _india_code_url(title)}]
        return {
            "page_id": page.get("pageid", page_id),
            "title": title,
            "year": (match.group(1) if (match := _YEAR_RE.search(title)) else None),
            "introduction": extract[:1200],
            "article_text": extract,
            "section_headings": section_headings,
            "available_topics": topics,
            "categories": categories,
            "is_disambiguation": "disambiguation" in pageprops or any("disambiguation" in item.casefold() for item in categories),
            "wikipedia_url": page.get("fullurl") or _article_url(title),
            "last_updated": last_updated,
            "official_links": official_links,
            "attribution": f'Wikipedia contributors, "{title}" · CC BY-SA 4.0',
            "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
            "notice": "Informational encyclopedia summary only. Wikipedia is not official statutory text and may omit or lag amendments. Verify current wording and commencement on India Code or the Gazette.",
        }

    @router.get("/saved")
    async def list_saved_laws(
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        rows = await database.saved_laws.find({"user_id": user["_id"]}).sort("saved_at", DESCENDING).limit(100).to_list(length=100)
        return {"items": [_public_saved_law(row) for row in rows], "total": len(rows)}

    @router.get("/saved/summaries")
    async def list_saved_law_summaries(
        response: Response,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        rows = await database.saved_laws.find({"user_id": user["_id"]}).sort("saved_at", DESCENDING).limit(100).to_list(length=100)
        descriptions: dict[int, str] = {}
        if rows:
            try:
                await consume_quota(database, user, "saved-summaries")
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(8.0, connect=3.0),
                    follow_redirects=True,
                    headers={"Accept": "application/json"},
                ) as client:
                    for offset in range(0, len(rows), 50):
                        page_ids = rows[offset:offset + 50]
                        payload = await wiki_request(client, {
                            "action": "query",
                            "format": "json",
                            "formatversion": "2",
                            "pageids": "|".join(str(row["page_id"]) for row in page_ids),
                            "redirects": "1",
                            "prop": "extracts",
                            "exintro": "1",
                            "explaintext": "1",
                            "exchars": "420",
                        })
                        pages = payload.get("query", {}).get("pages", [])
                        for page in pages if isinstance(pages, list) else []:
                            if isinstance(page, dict) and isinstance(page.get("pageid"), int):
                                descriptions[page["pageid"]] = plain_text(page.get("extract", ""), max_length=360)
            except HTTPException as error:
                logger.info("Saved law summaries unavailable status=%s", error.status_code)
        items = [
            {**_public_saved_law(row), "description": descriptions.get(row["page_id"], "")}
            for row in rows
        ]
        return {"items": items, "total": len(items)}

    @router.put("/saved", status_code=status.HTTP_200_OK)
    async def save_law(
        body: SaveLawRequest,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        save_key = f"{user['_id']}:{body.page_id}"
        update = {
            "$set": {
                "title": body.title,
                "wikipedia_url": str(body.wikipedia_url),
                "updated_at": now,
            },
            "$setOnInsert": {
                "save_key": save_key,
                "user_id": user["_id"],
                "page_id": body.page_id,
                "saved_at": now,
                "progress_percent": 0,
            },
        }
        try:
            await database.saved_laws.update_one({"save_key": save_key}, update, upsert=True)
        except DuplicateKeyError:
            # A concurrent save can race the upsert; the unique key keeps one row.
            await database.saved_laws.update_one({"save_key": save_key}, {"$set": update["$set"]})
        saved = await database.saved_laws.find_one({"save_key": save_key})
        return _public_saved_law(saved)

    @router.patch("/saved/{page_id}/progress")
    async def update_reading_progress(
        page_id: int,
        body: ReadingProgressRequest,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> dict[str, Any]:
        save_key = f"{user['_id']}:{page_id}"
        now = datetime.now(timezone.utc)
        result = await database.saved_laws.update_one(
            {"save_key": save_key, "user_id": user["_id"]},
            {"$set": {"progress_percent": body.progress_percent, "updated_at": now}},
        )
        if not result.matched_count:
            raise HTTPException(status_code=404, detail="Save this law before updating its reading progress")
        saved = await database.saved_laws.find_one({"save_key": save_key, "user_id": user["_id"]})
        return _public_saved_law(saved)

    @router.delete("/saved/{page_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def remove_saved_law(
        page_id: int,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
    ) -> None:
        await database.saved_laws.delete_one({"save_key": f"{user['_id']}:{page_id}", "user_id": user["_id"]})

    return router


async def ensure_indian_law_indexes(database: Any) -> None:
    await database.saved_laws.create_index([("save_key", ASCENDING)], unique=True, name="unique_saved_law")
    await database.saved_laws.create_index([("user_id", ASCENDING), ("saved_at", DESCENDING)], name="saved_laws_by_user")
