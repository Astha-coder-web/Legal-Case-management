from __future__ import annotations

import httpx
import pytest

from backend import indian_laws
from backend.tests.conftest import signup_and_login


@pytest.fixture(autouse=True)
def configured_user_agent(monkeypatch):
    monkeypatch.setattr(indian_laws, "WIKIMEDIA_USER_AGENT", "LegalSmartTest/1.0 (https://example.test/contact)")


class FakeWikiClient:
    def __init__(self, *_args, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


def test_search_returns_ranked_articles_and_spelling_suggestion(api, monkeypatch):
    client, *_ = api
    signup_and_login(client)

    async def wiki_get(_client, _url, *, params, **_kwargs):
        assert params["srsearch"] == "Information Technology Act, 2000"
        return httpx.Response(200, request=httpx.Request("GET", _url), json={"query": {
            "searchinfo": {"suggestion": "Information Technology Act, 2000"},
            "search": [{"title": "Information Technology Act, 2000", "pageid": 123, "snippet": "Electronic records and signatures."}],
        }})

    monkeypatch.setattr(indian_laws.httpx, "AsyncClient", FakeWikiClient)
    monkeypatch.setattr(indian_laws, "get_with_retry", wiki_get)
    response = client.get("/api/knowledge/laws/search", params={"q": "Information Technology Act, 2000"})

    assert response.status_code == 200
    assert response.json()["items"][0]["page_id"] == 123
    assert response.json()["items"][0]["title"] == "Information Technology Act, 2000"
    assert response.json()["items"][0]["year"] == "2000"
    assert response.json()["suggestion"] is None


def test_spelling_suggestions_do_not_change_a_law_year():
    assert indian_laws._search_suggestion(
        "Negotiable Instruments Acct, 1881",
        {"suggestion": "Negotiable Instruments Act, 1881"},
    ) == "Negotiable Instruments Act, 1881"
    assert indian_laws._search_suggestion(
        "Central Motor Vehicles Rules, 1989",
        {"suggestion": "Central Motor Vehicle Rules, 1986"},
    ) is None


def test_article_details_survive_optional_heading_api_failure(api, monkeypatch):
    client, *_ = api
    signup_and_login(client)

    async def wiki_get(_client, _url, *, params, **_kwargs):
        if params["action"] == "parse":
            raise httpx.ConnectError("headings endpoint unavailable")
        return httpx.Response(200, request=httpx.Request("GET", _url), json={"query": {"pages": [{
            "pageid": 123,
            "title": "Indian Contract Act, 1872",
            "extract": "An Act relating to contracts.",
            "pageprops": {},
        }]}})

    monkeypatch.setattr(indian_laws.httpx, "AsyncClient", FakeWikiClient)
    monkeypatch.setattr(indian_laws, "get_with_retry", wiki_get)
    response = client.get("/api/knowledge/laws/articles/123")

    assert response.status_code == 200
    assert response.json()["article_text"] == "An Act relating to contracts."
    assert response.json()["section_headings"] == []


def test_article_includes_available_headings_attribution_and_official_reference(api, monkeypatch):
    client, *_ = api
    signup_and_login(client)

    async def wiki_get(_client, _url, *, params, **_kwargs):
        if params["action"] == "query":
            return httpx.Response(200, request=httpx.Request("GET", _url), json={"query": {"pages": [{
                "pageid": 123,
                "title": "Information Technology Act, 2000",
                "fullurl": "https://en.wikipedia.org/wiki/Information_Technology_Act,_2000",
                "extract": "The Act provides legal recognition to electronic records.\n\n== Provisions ==\nSection provisions are described here.",
                "pageprops": {},
                "categories": [{"title": "Category:Indian legislation"}],
                "extlinks": [{"url": "https://www.indiacode.nic.in/indiacode/handle/123456789/1999"}],
                "revisions": [{"timestamp": "2026-01-01T00:00:00Z"}],
            }]}})
        return httpx.Response(200, request=httpx.Request("GET", _url), json={"parse": {"sections": [{"line": "Provisions", "level": "2"}]}})

    monkeypatch.setattr(indian_laws.httpx, "AsyncClient", FakeWikiClient)
    monkeypatch.setattr(indian_laws, "get_with_retry", wiki_get)
    response = client.get("/api/knowledge/laws/articles/123")

    assert response.status_code == 200
    article = response.json()
    assert article["year"] == "2000"
    assert article["available_topics"]["provisions"] == ["Provisions"]
    assert article["official_links"][0]["url"].startswith("https://www.indiacode.nic.in/")
    assert "informational" in article["notice"].casefold()
    assert "article_text" in article


def test_saved_law_keeps_only_reference_and_reading_progress(api):
    client, database, *_ = api
    signup_and_login(client)
    payload = {
        "page_id": 123,
        "title": "Information Technology Act, 2000",
        "wikipedia_url": "https://en.wikipedia.org/wiki/Information_Technology_Act,_2000",
    }

    saved = client.put("/api/knowledge/laws/saved", json=payload)
    progress = client.patch("/api/knowledge/laws/saved/123/progress", json={"progress_percent": 50})
    listed = client.get("/api/knowledge/laws/saved")

    assert saved.status_code == 200
    assert progress.status_code == 200
    assert progress.json()["progress_percent"] == 50
    assert listed.json()["total"] == 1
    assert set(database.saved_laws.documents[0]) == {
        "save_key", "user_id", "page_id", "title", "wikipedia_url", "saved_at", "updated_at", "progress_percent", "_id",
    }
    assert client.delete("/api/knowledge/laws/saved/123").status_code == 204
    assert client.get("/api/knowledge/laws/saved").json()["total"] == 0


def test_saved_law_summaries_are_live_and_not_stored(api, monkeypatch):
    client, database, *_ = api
    signup_and_login(client)
    client.put("/api/knowledge/laws/saved", json={
        "page_id": 123,
        "title": "Information Technology Act, 2000",
        "wikipedia_url": "https://en.wikipedia.org/wiki/Information_Technology_Act,_2000",
    })

    async def wiki_get(_client, _url, *, params, **_kwargs):
        assert params["pageids"] == "123"
        return httpx.Response(200, request=httpx.Request("GET", _url), json={"query": {"pages": [{
            "pageid": 123,
            "extract": "The Act gives legal recognition to electronic records and signatures.",
        }]}})

    monkeypatch.setattr(indian_laws.httpx, "AsyncClient", FakeWikiClient)
    monkeypatch.setattr(indian_laws, "get_with_retry", wiki_get)
    response = client.get("/api/knowledge/laws/saved/summaries")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert "electronic records" in response.json()["items"][0]["description"]
    assert "description" not in database.saved_laws.documents[0]
    assert "article_text" not in database.saved_laws.documents[0]


def test_saved_laws_are_idempotent_private_and_persist_after_login(api):
    client, database, *_ = api
    signup_and_login(client)
    payload = {
        "page_id": 123,
        "title": "Information Technology Act, 2000",
        "wikipedia_url": "https://en.wikipedia.org/wiki/Information_Technology_Act,_2000",
    }

    first = client.put("/api/knowledge/laws/saved", json=payload)
    repeated = client.put("/api/knowledge/laws/saved", json=payload)
    assert first.status_code == repeated.status_code == 200
    assert first.json()["saved_at"] == repeated.json()["saved_at"]
    assert len(database.saved_laws.documents) == 1

    assert client.post("/api/auth/logout").status_code == 204
    signup_and_login(client, email="other@example.com", name="Other User")
    assert client.get("/api/knowledge/laws/saved").json()["total"] == 0

    assert client.post("/api/auth/logout").status_code == 204
    login = client.post("/api/auth/login", json={"email": "avery@example.com", "password": "correct-horse-battery"})
    assert login.status_code == 200
    assert client.get("/api/knowledge/laws/saved").json()["total"] == 1


def test_wikipedia_failure_returns_a_safe_gateway_error(api, monkeypatch):
    client, *_ = api
    signup_and_login(client)

    async def offline(*_args, **_kwargs):
        raise httpx.ConnectError("private network details")

    monkeypatch.setattr(indian_laws.httpx, "AsyncClient", FakeWikiClient)
    monkeypatch.setattr(indian_laws, "get_with_retry", offline)
    response = client.get("/api/knowledge/laws/search", params={"q": "Indian Contract Act, 1872"})

    assert response.status_code == 502
    assert "temporarily unavailable" in response.json()["detail"]
    assert "private network details" not in response.text


def test_saved_law_rejects_non_wikipedia_urls(api):
    client, *_ = api
    signup_and_login(client)
    response = client.put("/api/knowledge/laws/saved", json={
        "page_id": 1,
        "title": "Not Wikipedia",
        "wikipedia_url": "https://example.test/article",
    })
    assert response.status_code == 422
