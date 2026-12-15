from __future__ import annotations

from typing import Any, Callable
from urllib.parse import quote

import httpx

from backend.dictionary_sources.common import get_with_retry, normalized_title, wikimedia_headers

ACTION_API = "https://en.wiktionary.org/w/api.php"
DEFINITION_API = "https://en.wiktionary.org/api/rest_v1/page/definition"
SOURCE_HOME = "https://en.wiktionary.org/"
LICENSE = {
    "name": "CC BY-SA 4.0",
    "url": "https://creativecommons.org/licenses/by-sa/4.0/",
}


async def search(
    client: httpx.AsyncClient,
    query: str,
    language: str,
    user_agent: str,
    normalize_payload: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Resolve redirects through MediaWiki, then use Wiktionary's structured definition API."""
    action_response = await get_with_retry(
        client,
        ACTION_API,
        params={
            "action": "query",
            "format": "json",
            "formatversion": "2",
            "titles": query,
            "redirects": "1",
            "prop": "info|revisions",
            "inprop": "url",
            "rvprop": "timestamp",
        },
        headers=wikimedia_headers(user_agent),
    )
    action_response.raise_for_status()
    action_payload = action_response.json()
    pages = action_payload.get("query", {}).get("pages", [])
    page = pages[0] if isinstance(pages, list) and pages and isinstance(pages[0], dict) else None
    if not page or page.get("missing") is not None:
        return {"results": [], "suggestions": []}

    canonical_title = page.get("title") if isinstance(page.get("title"), str) else query
    rest_response = await get_with_retry(
        client,
        f"{DEFINITION_API}/{quote(canonical_title.replace(' ', '_'), safe='-_()')}",
        headers=wikimedia_headers(user_agent),
    )
    if rest_response.status_code == 404:
        return {"results": [], "suggestions": []}
    rest_response.raise_for_status()
    entry = normalize_payload(rest_response.json(), canonical_title, language_code=language)
    meanings = entry.get("meanings") if isinstance(entry.get("meanings"), list) else []
    result_language = entry.get("language") if entry.get("language") in {"en", "hi"} else language
    if not meanings:
        return {"results": [], "suggestions": []}

    entry_url = page.get("fullurl") or f"{SOURCE_HOME}wiki/{quote(canonical_title.replace(' ', '_'), safe='-_()')}"
    revision = page.get("revisions")
    revision_time = revision[0].get("timestamp") if isinstance(revision, list) and revision and isinstance(revision[0], dict) else None
    return {
        "results": [{
            "id": f"wiktionary:{normalized_title(canonical_title)}:{result_language}",
            "title": canonical_title,
            "category": "General",
            "result_type": "dictionary_definition",
            "language": result_language,
            "part_of_speech": [meaning.get("part_of_speech", "") for meaning in meanings if meaning.get("part_of_speech")],
            "meanings": meanings,
            "origin": entry.get("origin", ""),
            "phonetic": entry.get("phonetic", ""),
            "phonetics": entry.get("phonetics", []),
            "source": {
                "name": "Wiktionary",
                "url": SOURCE_HOME,
                "entry_url": entry_url,
                "license": LICENSE,
                "jurisdiction": "General / multilingual",
                "last_revision_at": revision_time,
                "attribution": f'Wiktionary contributors, "{canonical_title}"',
            },
            "exact_match": normalized_title(canonical_title) == normalized_title(query),
        }],
        "suggestions": [],
    }
