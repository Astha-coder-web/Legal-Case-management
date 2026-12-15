from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from backend import dictionary_search
from backend import dictionary
from backend.dictionary_cache import MAX_CACHE_DOCUMENT_BYTES, MAX_CACHE_ENTRIES, store_bounded_cache
from backend.dictionary_sources import cornell_wex, free_dictionary, india_code, wikipedia
from backend.tests.conftest import signup_and_login


@pytest.fixture(autouse=True)
def configured_test_user_agent(monkeypatch):
    monkeypatch.setattr(dictionary_search, "WIKIMEDIA_USER_AGENT", "LegalSmartTest/1.0 (https://example.test/contact)")


def _definition_result(source: str, title: str, definition: str) -> dict:
    return {
        "id": f"{source.casefold()}:{title.casefold().replace(' ', '-')}",
        "title": title,
        "category": "General",
        "result_type": "dictionary_definition",
        "language": "en",
        "meanings": [{"part_of_speech": "noun", "definitions": [{"definition": definition, "example": ""}]}],
        "source": {"name": source, "url": "https://example.org/", "entry_url": "https://example.org/entry"},
        "exact_match": True,
    }


def test_dictionary_cache_is_entry_and_document_size_bounded(api):
    _client, database, *_ = api

    async def store_entries():
        now = datetime.now(timezone.utc)
        for index in range(MAX_CACHE_ENTRIES + 3):
            await store_bounded_cache(
                database.dictionary_cache,
                {"normalized_word": f"word-{index}"},
                {
                    "normalized_word": f"word-{index}",
                    "entry": {"definition": f"Definition {index}"},
                    "fetched_at": now,
                    "expires_at": now + timedelta(hours=1),
                },
            )
        return await store_bounded_cache(
            database.dictionary_cache,
            {"normalized_word": "oversized"},
            {
                "normalized_word": "oversized",
                "entry": {"definition": "x" * MAX_CACHE_DOCUMENT_BYTES},
                "fetched_at": now,
                "expires_at": now + timedelta(hours=1),
            },
        )

    oversized_saved = asyncio.run(store_entries())
    words = {item["normalized_word"] for item in database.dictionary_cache.documents}
    assert len(words) == MAX_CACHE_ENTRIES
    assert "word-0" not in words
    assert f"word-{MAX_CACHE_ENTRIES + 2}" in words
    assert oversized_saved is False


@pytest.mark.parametrize("query", [
    "Beautiful", "Education", "Agreement", "Justice", "Evidence",
    "Habeas Corpus", "Mens Rea", "Res Judicata", "Prima Facie", "Locus Standi",
    "Power of Attorney", "Burden of Proof", "Anticipatory Bail", "Doctrine of Estoppel",
    "Bharatiya Nyaya Sanhita", "Public Interest Litigation", "Article 21",
    "Section 138 Negotiable Instruments Act", "Quantum Mechanics", "Artificial Intelligence",
    "Photosynthesis", "Machine Learning", "Blockchain", "न्याय", "संविधान", "अनुबंध",
    "बंदी प्रत्यक्षीकरण",
])
def test_dictionary_query_normalization_accepts_requested_words_phrases_and_hindi(query):
    assert dictionary_search.normalize_query(f"  {query}   ") == query
    assert dictionary_search._validate_query(f"  {query}   ") == query


def test_search_endpoint_accepts_phrases_unicode_and_caches_results(api, monkeypatch):
    client, database, _reminders, _bucket = api
    signup_and_login(client)
    calls = {"wiktionary": 0, "wikipedia": 0}

    async def wiktionary_search(_client, query, language, _agent, _normalizer):
        calls["wiktionary"] += 1
        return {"results": [_definition_result("Wiktionary", query, "A legal concept used as a mock search result.")], "suggestions": []}

    async def wikipedia_search(_client, query, _agent, **_kwargs):
        calls["wikipedia"] += 1
        return {"results": [], "suggestions": []}

    monkeypatch.setattr(dictionary_search.wiktionary, "search", wiktionary_search)
    monkeypatch.setattr(dictionary_search.wikipedia, "search", wikipedia_search)
    response = client.get("/api/dictionary/search", params={"q": "  Mens   Rea  ", "category": "legal", "jurisdiction": "india"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["query"] == "Mens Rea"
    assert any(item["title"] == "Mens Rea" for item in payload["results"])
    assert "India Code" in {item["name"] for item in payload["source_status"]}
    assert "Cornell Wex" not in {item["name"] for item in payload["source_status"]}
    assert calls == {"wiktionary": 1, "wikipedia": 1}

    cached = client.get("/api/dictionary/search", params={"q": "mens rea", "category": "legal", "jurisdiction": "india"})
    assert cached.status_code == 200
    assert cached.json()["cached"] is True
    assert calls == {"wiktionary": 1, "wikipedia": 1}
    assert len(database.dictionary_search_cache.documents) == 1
    assert "query" not in database.dictionary_search_cache.documents[0]


def test_section_reference_and_hindi_search_preserve_complete_queries(api, monkeypatch):
    client, _database, _reminders, _bucket = api
    signup_and_login(client)
    recorded = []

    async def wiktionary_search(_client, query, language, _agent, _normalizer):
        recorded.append((query, language))
        return {"results": [], "suggestions": []}

    async def wikipedia_search(_client, query, _agent, **_kwargs):
        recorded.append((query, "wikipedia"))
        return {"results": [], "suggestions": []}

    async def free_search(_client, query, _normalizer):
        recorded.append((query, "free"))
        return {"results": [], "suggestions": []}

    monkeypatch.setattr(dictionary_search.wiktionary, "search", wiktionary_search)
    monkeypatch.setattr(dictionary_search.wikipedia, "search", wikipedia_search)
    monkeypatch.setattr(dictionary_search.free_dictionary, "search", free_search)
    section = client.get("/api/dictionary/search", params={"q": "Section 138 Negotiable Instruments Act", "jurisdiction": "india"})
    assert section.status_code == 200
    assert section.json()["query"] == "Section 138 Negotiable Instruments Act"
    assert not any(item.get("result_type") == "reference_link" for item in section.json()["results"])
    assert "India Code" in {item["name"] for item in section.json()["source_status"]}

    hindi = client.get("/api/dictionary/search", params={"q": "न्याय"})
    assert hindi.status_code == 200
    assert hindi.json()["language"] == "hi"
    assert ("न्याय", "hi") in recorded
    assert ("न्याय", "free") not in recorded


def test_provider_failure_returns_partial_results_and_is_short_lived(api, monkeypatch):
    client, database, _reminders, _bucket = api
    signup_and_login(client)

    async def failed_wiktionary(*_args, **_kwargs):
        raise RuntimeError("private upstream message must not be returned")

    async def available_wikipedia(_client, query, _agent, **_kwargs):
        result = _definition_result("Wikipedia", query, "An encyclopedia summary.")
        result["result_type"] = "encyclopedia_summary"
        result["summary"] = "An encyclopedia summary."
        return {"results": [result], "suggestions": []}

    monkeypatch.setattr(dictionary_search.wiktionary, "search", failed_wiktionary)
    monkeypatch.setattr(dictionary_search.wikipedia, "search", available_wikipedia)
    response = client.get("/api/dictionary/search", params={"q": "Quantum Mechanics", "category": "scientific"})
    assert response.status_code == 200
    payload = response.json()
    assert any(item["result_type"] == "encyclopedia_summary" for item in payload["results"])
    failed = next(item for item in payload["source_status"] if item["name"] == "Wiktionary")
    assert failed["status"] == "unavailable"
    assert "private upstream" not in response.text
    stored = database.dictionary_search_cache.documents[0]
    assert stored["expires_at"] <= datetime.now(timezone.utc) + timedelta(hours=1, seconds=5)


def test_unknown_result_and_empty_search_have_safe_responses(api, monkeypatch):
    client, database, _reminders, _bucket = api
    signup_and_login(client)

    async def no_result(*_args, **_kwargs):
        return {"results": [], "suggestions": []}

    monkeypatch.setattr(dictionary_search.wiktionary, "search", no_result)
    monkeypatch.setattr(dictionary_search.wikipedia, "search", no_result)
    monkeypatch.setattr(dictionary_search.free_dictionary, "search", no_result)
    empty = client.get("/api/dictionary/search", params={"q": "    "})
    assert empty.status_code == 422
    unknown = client.get("/api/dictionary/search", params={"q": "zzzxxyyunknown"})
    assert unknown.status_code == 200
    assert unknown.json()["no_verified_result"] is True
    assert "No verified definition was found" in unknown.json()["message"]
    assert database.dictionary_search_cache.documents == []


def test_wikipedia_title_relevance_rejects_shuffled_phrase_words():
    assert wikipedia._relevance("Natural Justice", "Natural justice in India") >= 0.72
    assert wikipedia._relevance("Natural Justice", "Justice and natural law") < 0.72


def test_wiktionary_hindi_sections_examples_and_html_are_normalized():
    entry = dictionary._normalise_wiktionary_payload({
        "hi": [{
            "partOfSpeech": "Noun",
            "definitions": [{
                "definition": "A <b>fair</b> result.",
                "parsedExamples": [{"example": "यह एक <i>उदाहरण</i> है।"}],
                "synonyms": ["उचित"],
                "antonyms": ["अनुचित"],
            }],
        }],
    }, "न्याय", language_code="hi")
    definition = entry["meanings"][0]["definitions"][0]
    assert entry["language"] == "hi"
    assert definition["definition"] == "A fair result."
    assert definition["example"] == "यह एक उदाहरण है।"
    assert definition["synonyms"] == ["उचित"]
    assert definition["antonyms"] == ["अनुचित"]


def test_free_dictionary_not_found_spelling_resolution_is_extracted():
    payload = [{"resolution": "Did you mean 'beautiful'?"}]
    assert free_dictionary._spelling_suggestions(payload) == ["beautiful"]


def test_cornell_and_india_code_are_explicitly_link_only_references():
    wex = cornell_wex.reference("Habeas Corpus")
    india = india_code.reference("Section 138 Negotiable Instruments Act")
    assert wex["jurisdiction"] == "United States"
    assert wex["result_type"] == "reference_link"
    assert "enter this term" in wex["definition"]
    assert "query=" not in wex["source"]["entry_url"]
    assert india["jurisdiction"] == "India"
    assert india["result_type"] == "reference_link"
    assert india["source"]["entry_url"].startswith("https://indiacode.gov.in/")


def test_free_dictionary_results_are_returned_but_not_persisted(api, monkeypatch):
    client, database, _reminders, _bucket = api
    signup_and_login(client)
    calls = {"free": 0}

    async def free_search(_client, query, _normalizer):
        calls["free"] += 1
        return {"results": [_definition_result("Free Dictionary API", query, "A mock free dictionary definition.")], "suggestions": []}

    async def no_result(*_args, **_kwargs):
        return {"results": [], "suggestions": []}

    monkeypatch.setattr(dictionary_search.free_dictionary, "search", free_search)
    monkeypatch.setattr(dictionary_search.wiktionary, "search", no_result)
    monkeypatch.setattr(dictionary_search.wikipedia, "search", no_result)
    first = client.get("/api/dictionary/search", params={"q": "Beautiful"})
    assert first.status_code == 200
    assert any(item["source"]["name"] == "Free Dictionary API" for item in first.json()["results"])
    stored = database.dictionary_search_cache.documents[0]["response"]
    assert stored["results"] == []
    assert "Free Dictionary API" in stored["uncached_sources"]

    second = client.get("/api/dictionary/search", params={"q": "beautiful"})
    assert second.status_code == 200
    assert second.json()["cached"] is True
    assert any(item["source"]["name"] == "Free Dictionary API" for item in second.json()["results"])
    assert calls["free"] == 2


def test_high_confidence_spelling_correction_retries_and_labels_the_result(api, monkeypatch):
    client, _database, _reminders, _bucket = api
    signup_and_login(client)
    searched = []

    async def free_search(_client, query, _normalizer):
        searched.append(("free", query))
        suggestions = ["presumption"] if query.casefold() == "persumption" else []
        return {"results": [], "suggestions": suggestions}

    async def wiktionary_search(_client, query, language, _agent, _normalizer):
        searched.append(("wiktionary", query))
        if query.casefold() == "presumption":
            return {"results": [_definition_result("Wiktionary", "presumption", "A conclusion accepted unless rebutted.")], "suggestions": []}
        return {"results": [], "suggestions": []}

    async def wikipedia_search(_client, _query, _agent, **_kwargs):
        return {"results": [], "suggestions": []}

    monkeypatch.setattr(dictionary_search.free_dictionary, "search", free_search)
    monkeypatch.setattr(dictionary_search.wiktionary, "search", wiktionary_search)
    monkeypatch.setattr(dictionary_search.wikipedia, "search", wikipedia_search)
    response = client.get("/api/dictionary/search", params={"q": "Persumption"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["corrected_query"] == "presumption"
    assert payload["correction"]["applied"] is True
    assert payload["did_you_mean"] is None
    assert any(item["title"] == "presumption" for item in payload["results"])
    assert ("wiktionary", "presumption") in searched


def test_spaced_misspelling_is_corrected_as_a_phrase(api, monkeypatch):
    client, _database, _reminders, _bucket = api
    signup_and_login(client)

    async def no_free_result(*_args, **_kwargs):
        return {"results": [], "suggestions": []}

    async def wiktionary_search(_client, query, _language, _agent, _normalizer):
        if query.casefold() == "negligence":
            return {"results": [_definition_result("Wiktionary", "negligence", "Failure to take reasonable care.")], "suggestions": []}
        return {"results": [], "suggestions": []}

    async def wikipedia_search(_client, _query, _agent, **_kwargs):
        return {"results": [], "suggestions": []}

    monkeypatch.setattr(dictionary_search.free_dictionary, "search", no_free_result)
    monkeypatch.setattr(dictionary_search.wiktionary, "search", wiktionary_search)
    monkeypatch.setattr(dictionary_search.wikipedia, "search", wikipedia_search)
    response = client.get("/api/dictionary/search", params={"q": "Ne gligence"})
    assert response.status_code == 200
    assert response.json()["corrected_query"] == "negligence"
    assert response.json()["results"][0]["title"].casefold() == "negligence"


def test_all_provider_failures_return_temporary_error_without_cache(api, monkeypatch):
    client, database, _reminders, _bucket = api
    signup_and_login(client)

    async def unavailable(*_args, **_kwargs):
        raise RuntimeError("upstream error")

    monkeypatch.setattr(dictionary_search.free_dictionary, "search", unavailable)
    monkeypatch.setattr(dictionary_search.wiktionary, "search", unavailable)
    monkeypatch.setattr(dictionary_search.wikipedia, "search", unavailable)
    response = client.get("/api/dictionary/search", params={"q": "Girl"})
    assert response.status_code == 200
    assert response.json()["temporary_error"] is True
    assert response.json()["no_verified_result"] is False
    assert "Try again shortly" in response.json()["message"]
    assert database.dictionary_search_cache.documents == []


def test_wikimedia_calls_are_skipped_but_local_legal_glossary_still_works(api, monkeypatch):
    client, database, _reminders, _bucket = api
    signup_and_login(client)
    monkeypatch.setattr(dictionary_search, "WIKIMEDIA_USER_AGENT", "")

    async def should_not_call(*_args, **_kwargs):
        raise AssertionError("Wikimedia calls must not run without a contact User-Agent")

    monkeypatch.setattr(dictionary_search.wiktionary, "search", should_not_call)
    monkeypatch.setattr(dictionary_search.wikipedia, "search", should_not_call)
    response = client.get("/api/dictionary/search", params={"q": "Habeas Corpus"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["temporary_error"] is False
    assert payload["no_verified_result"] is False
    assert payload["results"][0]["title"] == "Habeas Corpus"
    assert payload["results"][0]["source"]["name"] == "LegalSmart legal glossary"
    assert {item["status"] for item in payload["source_status"] if item["name"] in {"Wiktionary", "Wikipedia"}} == {"not_configured"}
    assert database.dictionary_search_cache.documents


def test_spelling_correction_uses_local_legal_glossary_when_providers_have_no_entry(api, monkeypatch):
    client, _database, _reminders, _bucket = api
    signup_and_login(client)

    async def no_result(*_args, **_kwargs):
        return {"results": [], "suggestions": []}

    monkeypatch.setattr(dictionary_search.wiktionary, "search", no_result)
    monkeypatch.setattr(dictionary_search.wikipedia, "search", no_result)
    monkeypatch.setattr(dictionary_search.free_dictionary, "search", no_result)
    response = client.get("/api/dictionary/search", params={"q": "Persumption"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["corrected_query"] == "presumption"
    assert payload["results"][0]["title"] == "Presumption"
    assert payload["results"][0]["source"]["name"] == "LegalSmart legal glossary"


def test_old_cache_version_is_ignored_and_replaced(api, monkeypatch):
    client, database, _reminders, _bucket = api
    user = signup_and_login(client)
    key = dictionary_search._cache_key("Girl", "en", "all", "all")
    database.dictionary_search_cache.documents.append({
        "cache_key": key,
        "fetched_at": datetime.now(timezone.utc),
        "expires_at": datetime.now(timezone.utc) + timedelta(days=1),
        "response": {"cache_version": 1, "query": "Girl", "results": [], "no_verified_result": True},
    })
    calls = {"free": 0}

    async def free_search(_client, query, _normalizer):
        calls["free"] += 1
        return {"results": [_definition_result("Free Dictionary API", query, "A young female child.")], "suggestions": []}

    async def no_result(*_args, **_kwargs):
        return {"results": [], "suggestions": []}

    monkeypatch.setattr(dictionary_search.free_dictionary, "search", free_search)
    monkeypatch.setattr(dictionary_search.wiktionary, "search", no_result)
    monkeypatch.setattr(dictionary_search.wikipedia, "search", no_result)
    response = client.get("/api/dictionary/search", params={"q": "Girl"})
    assert response.status_code == 200
    assert response.json()["cached"] is False
    assert calls["free"] == 1
