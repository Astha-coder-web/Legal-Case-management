from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from backend import dictionary as dictionary_backend


class FakeCache:
    async def find_one(self, _query):
        return None

    async def update_one(self, *_args, **_kwargs):
        return None

    async def count_documents(self, _query):
        return 0


class FakeDatabase:
    dictionary_cache = FakeCache()


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.payload = payload

    def json(self):
        return self.payload


def test_wiktionary_parser_extracts_english_definitions_and_removes_html():
    entry = dictionary_backend._normalise_wiktionary_payload({
        "en": [{
            "partOfSpeech": "Noun",
            "definitions": [
                {"definition": "A <a href='/wiki/fair'>fair</a> result."},
                {"definition": ""},
            ],
        }],
        "fr": [{
            "partOfSpeech": "noun",
            "definitions": [{"definition": "résultat"}],
        }],
    }, "justice")

    assert entry["meanings"][0]["part_of_speech"] == "noun"
    assert entry["meanings"][0]["definitions"][0]["definition"] == "A fair result."
    assert entry["source"]["name"] == "Wiktionary"
    assert entry["source"]["license"]["name"] == "CC BY-SA 4.0"


def test_english_lookup_falls_back_to_wiktionary_when_primary_is_unavailable(monkeypatch):
    requests = []

    class FakeAsyncClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, url, **_kwargs):
            requests.append(url)
            if "dictionaryapi.dev" in url:
                return FakeResponse(503, {})
            return FakeResponse(200, {
                "en": [{
                    "partOfSpeech": "Noun",
                    "definitions": [{"definition": "The state or characteristic of being <b>just</b> or fair."}],
                }],
            })

    async def allow_quota(*_args, **_kwargs):
        return None

    monkeypatch.setattr(dictionary_backend.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(dictionary_backend, "_consume_provider_quota", allow_quota)
    router = dictionary_backend.create_dictionary_router(None, None, None)
    endpoint = next(route.endpoint for route in router.routes if route.path == "/api/dictionary/english/{word}")

    result = asyncio.run(endpoint("justice", {"email": "test@example.com"}, FakeDatabase()))

    assert len(requests) == 2
    assert "dictionaryapi.dev" in requests[0]
    assert "en.wiktionary.org" in requests[1]
    assert result["word"] == "justice"
    assert result["meanings"][0]["definitions"][0]["definition"] == "The state or characteristic of being just or fair."
    assert result["source"]["name"] == "Wiktionary"


def test_english_lookup_does_not_report_missing_when_both_providers_fail(monkeypatch):
    class FakeAsyncClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, url, **_kwargs):
            return FakeResponse(200, {"unexpected": True}) if "dictionaryapi.dev" in url else FakeResponse(404, {})

    async def allow_quota(*_args, **_kwargs):
        return None

    monkeypatch.setattr(dictionary_backend.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(dictionary_backend, "_consume_provider_quota", allow_quota)
    router = dictionary_backend.create_dictionary_router(None, None, None)
    endpoint = next(route.endpoint for route in router.routes if route.path == "/api/dictionary/english/{word}")

    with pytest.raises(HTTPException) as error:
        asyncio.run(endpoint("fallbackfailure", {"email": "test@example.com"}, FakeDatabase()))

    assert error.value.status_code == 502


@pytest.mark.parametrize(("provider_status", "expected_status"), [(404, 404), (503, 503)])
def test_english_lookup_reports_no_result_or_provider_failure(monkeypatch, provider_status, expected_status):
    class FakeAsyncClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, *_args, **_kwargs):
            return FakeResponse(provider_status, {})

    async def allow_quota(*_args, **_kwargs):
        return None

    monkeypatch.setattr(dictionary_backend.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(dictionary_backend, "_consume_provider_quota", allow_quota)
    router = dictionary_backend.create_dictionary_router(None, None, None)
    endpoint = next(route.endpoint for route in router.routes if route.path == "/api/dictionary/english/{word}")

    with pytest.raises(HTTPException) as error:
        asyncio.run(endpoint("noresult", {"email": "test@example.com"}, FakeDatabase()))

    assert error.value.status_code == expected_status
