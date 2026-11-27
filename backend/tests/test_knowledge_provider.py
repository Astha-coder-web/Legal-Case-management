import asyncio

import httpx
import pytest
from fastapi import HTTPException

import backend.knowledge_hub as knowledge_hub


def install_client(monkeypatch, *, response=None, error=None):
    observed = {}

    class StubAsyncClient:
        def __init__(self, *, timeout):
            observed["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, url, *, params=None, headers=None):
            observed["url"] = url
            observed["params"] = params
            observed["headers"] = headers
            if error:
                raise error
            return response

    monkeypatch.setattr(knowledge_hub.httpx, "AsyncClient", StubAsyncClient)
    return observed


def test_india_code_provider_returns_documented_success_response(monkeypatch):
    response = httpx.Response(200, json={"count": 1, "results": [{"id": "test-record"}]})
    observed = install_client(monkeypatch, response=response)

    payload = asyncio.run(knowledge_hub._provider_json(
        "https://indiacode.ecourtsindia.com/api/v1/subjects",
        provider_name="IndiaCode",
        expected_list_field="results",
    ))

    assert payload == {"count": 1, "results": [{"id": "test-record"}]}
    assert observed["url"].endswith("/api/v1/subjects")
    assert observed["headers"] == {"Accept": "application/json"}
    assert isinstance(observed["timeout"], httpx.Timeout)
    assert observed["timeout"].connect == 5.0


def test_india_code_provider_preserves_empty_result_envelope(monkeypatch):
    empty = {"total": 0, "count": 0, "limit": 20, "offset": 0, "next": None, "results": []}
    install_client(monkeypatch, response=httpx.Response(200, json=empty))

    payload = asyncio.run(knowledge_hub._provider_json(
        "https://indiacode.ecourtsindia.com/api/v1/search",
        params={"q": "no matching record", "limit": 20, "offset": 0},
        provider_name="IndiaCode",
        expected_list_field="results",
    ))

    assert payload == empty
    assert payload["results"] == []


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(200, content=b"not-json"), "unreadable response"),
        (httpx.Response(200, json=["not", "an", "object"]), "unexpected response"),
        (httpx.Response(200, json={"items": []}), "unexpected response format"),
    ],
)
def test_india_code_provider_rejects_malformed_responses(monkeypatch, response, message):
    install_client(monkeypatch, response=response)

    with pytest.raises(HTTPException) as raised:
        asyncio.run(knowledge_hub._provider_json(
            "https://indiacode.ecourtsindia.com/api/v1/search",
            provider_name="IndiaCode",
            expected_list_field="results",
        ))

    assert raised.value.status_code == 502
    assert message in raised.value.detail


def test_india_code_provider_rejects_unexpected_detail_shape(monkeypatch):
    install_client(monkeypatch, response=httpx.Response(200, json={"error": "missing act"}))

    with pytest.raises(HTTPException) as raised:
        asyncio.run(knowledge_hub._provider_json(
            "https://indiacode.ecourtsindia.com/api/v1/acts/example-act",
            provider_name="IndiaCode",
            expected_fields=("act",),
        ))

    assert raised.value.status_code == 502
    assert "unexpected response format" in raised.value.detail


@pytest.mark.parametrize(
    ("status_code", "expected_status", "message"),
    [
        (404, 404, "No matching record"),
        (429, 429, "rate limit"),
        (503, 502, "could not complete"),
    ],
)
def test_india_code_provider_maps_http_failures(monkeypatch, status_code, expected_status, message):
    install_client(monkeypatch, response=httpx.Response(status_code))

    with pytest.raises(HTTPException) as raised:
        asyncio.run(knowledge_hub._provider_json(
            "https://indiacode.ecourtsindia.com/api/v1/search",
            provider_name="IndiaCode",
        ))

    assert raised.value.status_code == expected_status
    assert message.lower() in raised.value.detail.lower()


@pytest.mark.parametrize(
    ("error", "expected_status", "message"),
    [
        (httpx.ReadTimeout("test timeout"), 504, "too long"),
        (httpx.ConnectError("all connection attempts failed"), 502, "server network access"),
        (httpx.ReadError("connection dropped"), 502, "request failed"),
    ],
)
def test_india_code_provider_handles_transport_failures(monkeypatch, error, expected_status, message):
    install_client(monkeypatch, error=error)

    with pytest.raises(HTTPException) as raised:
        asyncio.run(knowledge_hub._provider_json(
            "https://indiacode.ecourtsindia.com/api/v1/search",
            provider_name="IndiaCode",
        ))

    assert raised.value.status_code == expected_status
    assert message.lower() in raised.value.detail.lower()
