from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import quote

import httpx

from backend.dictionary_sources.common import get_with_retry, normalized_title

API_ROOT = "https://api.dictionaryapi.dev/api/v2/entries/en"
SOURCE_HOME = "https://dictionaryapi.dev/"


def _spelling_suggestions(payload: Any) -> list[str]:
    if not isinstance(payload, list):
        return []
    suggestions: list[str] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        resolution = item.get("resolution")
        if not isinstance(resolution, str):
            continue
        for match in re.finditer(r"['\"]([^'\"]{1,80})['\"]", resolution):
            candidate = match.group(1).strip()
            if candidate and candidate not in suggestions:
                suggestions.append(candidate)
    return suggestions[:6]


async def search(
    client: httpx.AsyncClient,
    query: str,
    normalize_payload: Callable[[Any, str], dict[str, Any]],
) -> dict[str, Any]:
    """Look up a single English word; the API does not support phrase search."""
    if len(query.split()) != 1 or not query.isascii() or not query[0].isalpha():
        return {"results": [], "suggestions": []}

    response = await get_with_retry(client, f"{API_ROOT}/{quote(query, safe='-')}")
    if response.status_code == 404:
        try:
            payload = response.json()
        except ValueError:
            payload = None
        return {"results": [], "suggestions": _spelling_suggestions(payload)}
    if response.status_code >= 400:
        raise httpx.HTTPStatusError(
            f"Free Dictionary API returned HTTP {response.status_code}",
            request=response.request,
            response=response,
        )

    entry = normalize_payload(response.json(), query)
    returned_word = entry.get("word") or query
    entry_url = entry.get("source", {}).get("entry_url") or f"{API_ROOT}/{quote(returned_word, safe='-')}"
    phonetics = entry.get("phonetics") if isinstance(entry.get("phonetics"), list) else []
    return {
        "results": [{
            "id": f"free-dictionary:{normalized_title(returned_word)}",
            "title": returned_word,
            "category": "General",
            "result_type": "dictionary_definition",
            "language": "en",
            "part_of_speech": [
                meaning.get("part_of_speech", "")
                for meaning in entry.get("meanings", [])
                if isinstance(meaning, dict) and meaning.get("part_of_speech")
            ],
            "meanings": entry.get("meanings", []),
            "origin": entry.get("origin", ""),
            "phonetic": entry.get("phonetic", ""),
            "phonetics": phonetics,
            "source": {
                "name": "Free Dictionary API",
                "url": SOURCE_HOME,
                "entry_url": entry_url,
                "license": entry.get("source", {}).get("license"),
                "jurisdiction": "General English",
            },
            "exact_match": normalized_title(returned_word) == normalized_title(query),
        }],
        "suggestions": [],
    }
