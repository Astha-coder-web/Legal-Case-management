from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any
from urllib.parse import quote

import httpx

from backend.dictionary_sources.common import get_with_retry, normalized_title, plain_text, wikimedia_headers

API_URLS = {
    "en": "https://en.wikipedia.org/w/api.php",
    "hi": "https://hi.wikipedia.org/w/api.php",
}
SOURCE_HOMES = {
    "en": "https://en.wikipedia.org/",
    "hi": "https://hi.wikipedia.org/",
}
LICENSE = {
    "name": "CC BY-SA 4.0",
    "url": "https://creativecommons.org/licenses/by-sa/4.0/",
}


def _relevance(query: str, title: str) -> float:
    normalized_query = normalized_title(query)
    normalized_page = normalized_title(title)
    if not normalized_query or not normalized_page:
        return 0.0
    if normalized_query == normalized_page:
        return 1.0
    query_tokens = normalized_query.split()
    title_tokens = normalized_page.split()
    padded_title = f" {normalized_page} "
    if f" {normalized_query} " in padded_title:
        return 0.92
    if len(query_tokens) == 1:
        if query_tokens[0] in title_tokens:
            return 0.82
        return SequenceMatcher(None, normalized_query, normalized_page).ratio() * 0.55

    positions = [title_tokens.index(token) for token in query_tokens if token in title_tokens]
    overlap = len(positions) / max(1, len(query_tokens))
    if overlap == 1.0 and positions == sorted(positions):
        return 0.76
    return min(0.68, overlap * 0.68)


async def search(client: httpx.AsyncClient, query: str, user_agent: str, *, language: str = "en") -> dict[str, Any]:
    wiki_language = "hi" if language == "hi" else "en"
    api_url = API_URLS[wiki_language]
    source_home = SOURCE_HOMES[wiki_language]
    response = await get_with_retry(
        client,
        api_url,
        params={
            "action": "query",
            "format": "json",
            "formatversion": "2",
            "generator": "search",
            "gsrsearch": query,
            "gsrnamespace": "0",
            "gsrlimit": "5",
            "prop": "extracts|pageprops|info|revisions",
            "exintro": "1",
            "explaintext": "1",
            "exchars": "1800",
            "inprop": "url",
            "rvprop": "timestamp",
            "redirects": "1",
        },
        headers=wikimedia_headers(user_agent),
    )
    response.raise_for_status()
    payload = response.json()
    pages = payload.get("query", {}).get("pages", [])
    if not isinstance(pages, list):
        pages = []
    pages = [page for page in pages if isinstance(page, dict) and isinstance(page.get("title"), str)]
    pages.sort(key=lambda page: page.get("index", 9999))

    ranked = sorted(pages, key=lambda page: _relevance(query, page["title"]), reverse=True)
    suggestions = [page["title"] for page in ranked[:5] if page.get("title")]
    if not ranked:
        return {"results": [], "suggestions": suggestions[:5]}

    # The exact-title Wikipedia page may be a disambiguation page (as it is for
    # “Burden of proof”). Prefer a relevant article with an extract, and only
    # return a disambiguation suggestion when no explanatory page is available.
    explanatory = [
        page for page in ranked
        if "disambiguation" not in page.get("pageprops", {})
        and plain_text(page.get("extract", ""), max_length=1800)
        and _relevance(query, page["title"]) >= 0.68
    ]
    page = explanatory[0] if explanatory else ranked[0]
    relevance = _relevance(query, page["title"])
    if relevance < 0.68:
        return {"results": [], "suggestions": suggestions[:5]}
    title = page["title"]
    extract = plain_text(page.get("extract", ""), max_length=1800)
    if not extract:
        return {"results": [], "suggestions": suggestions[:5]}
    is_disambiguation = "disambiguation" in page.get("pageprops", {})
    revisions = page.get("revisions")
    revision_time = revisions[0].get("timestamp") if isinstance(revisions, list) and revisions and isinstance(revisions[0], dict) else None
    article_url = page.get("fullurl") or f"{source_home}wiki/{quote(title.replace(' ', '_'), safe='-_()')}"
    return {
        "results": [{
            "id": f"wikipedia:{normalized_title(title)}",
            "title": title,
            "category": "Encyclopedia",
            "result_type": "disambiguation" if is_disambiguation else "encyclopedia_summary",
            "language": "en",
            "definition": "" if is_disambiguation else extract,
            "summary": extract,
            "explanation_label": "Encyclopedia summary; not a dictionary definition or legal authority.",
            "disambiguation": is_disambiguation,
            "related_terms": suggestions[1:5] if is_disambiguation else [],
            "source": {
                "name": "Wikipedia",
                "url": source_home,
                "entry_url": article_url,
                "license": LICENSE,
                "jurisdiction": "General reference",
                "last_revision_at": revision_time,
                "attribution": f'Wikipedia contributors, "{title}"',
            },
            "exact_match": normalized_title(title) == normalized_title(query),
            "relevance": _relevance(query, title),
        }],
        "suggestions": suggestions[1:5] if is_disambiguation else [],
    }
