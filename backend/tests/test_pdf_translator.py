from __future__ import annotations

import uuid

import fitz
import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

import backend.pdf_translator as pdf_translator


@pytest.fixture(autouse=True)
def clear_temporary_translation_store(monkeypatch):
    with pdf_translator._jobs_lock:
        pdf_translator._jobs.clear()
    monkeypatch.setattr(pdf_translator, "_language_cache", None)

    async def allow_quota(*_args, **_kwargs):
        return None

    monkeypatch.setattr(pdf_translator, "_consume_provider_quota", allow_quota)
    yield
    with pdf_translator._jobs_lock:
        pdf_translator._jobs.clear()


def pdf_with_pages(*texts: str) -> bytes:
    document = fitz.open()
    for text in texts:
        page = document.new_page()
        if text:
            page.insert_text((72, 72), text, fontname="helv", fontsize=12)
    result = document.tobytes()
    document.close()
    return result


def translated_pdf_for(content: bytes, prefix: str) -> bytes:
    source = fitz.open(stream=content, filetype="pdf")
    translated_texts = [f"{prefix}: {page.get_text().strip()}" for page in source]
    source.close()
    return pdf_with_pages(*translated_texts)


class StreamContext:
    def __init__(self, response, error=None):
        self.response = response
        self.error = error

    async def __aenter__(self):
        if self.error:
            raise self.error
        return self.response

    async def __aexit__(self, *_args):
        return False


def install_provider(
    monkeypatch,
    *,
    prefix="Mock translation",
    languages_error=None,
    post_status=200,
    post_payload=None,
    post_error=None,
    download_status=200,
    download_error=None,
    download_bytes=None,
    languages=None,
):
    service_url = "http://libretranslate.internal:5000"
    monkeypatch.setenv("LIBRETRANSLATE_URL", service_url)
    monkeypatch.setenv("LIBRETRANSLATE_API_KEY", "test-only-key")
    monkeypatch.delenv("GOOGLE_TRANSLATE_API_KEY", raising=False)
    observed = {"language_calls": 0, "post_calls": [], "download_calls": []}

    if languages is None:
        languages = [
            {"code": "en", "name": "English", "targets": ["hi"]},
            {"code": "hi", "name": "Hindi", "targets": ["en"]},
        ]

    class StubAsyncClient:
        def __init__(self, *, timeout, follow_redirects):
            observed["timeout"] = timeout
            observed["follow_redirects"] = follow_redirects

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, url, *, params=None):
            observed["language_calls"] += 1
            observed["languages_url"] = url
            observed["languages_params"] = params
            if languages_error:
                raise languages_error
            return httpx.Response(200, json=languages)

        async def post(self, url, *, data=None, files=None):
            observed["post_calls"].append({"url": url, "data": dict(data or {})})
            uploaded = files["file"]
            observed["file_name"] = uploaded[0]
            observed["file_bytes"] = uploaded[1]
            observed["file_content_type"] = uploaded[2]
            if post_error:
                raise post_error
            if post_status >= 400:
                return httpx.Response(post_status, json={"error": "provider detail is not exposed"})
            if post_payload is not None:
                payload = post_payload
            else:
                observed["translated_pdf"] = download_bytes or translated_pdf_for(uploaded[1], prefix)
                payload = {
                    "translatedFileUrl": f"{service_url}/download_file/{uuid.uuid4()}.document.pdf",
                }
            return httpx.Response(200, json=payload)

        def stream(self, method, url):
            observed["download_calls"].append({"method": method, "url": url})
            if download_error:
                return StreamContext(None, download_error)
            content = download_bytes or observed.get("translated_pdf", pdf_with_pages("Translated PDF"))
            response = httpx.Response(
                download_status,
                content=content if download_status < 400 else b"provider error detail",
                headers={"content-type": "application/pdf", "content-length": str(len(content))},
            )
            return StreamContext(response)

    monkeypatch.setattr(pdf_translator.httpx, "AsyncClient", StubAsyncClient)
    return observed


def create_client() -> TestClient:
    test_app = FastAPI()

    async def current_user(request: Request):
        user_id = request.headers.get("x-test-user")
        if not user_id:
            raise HTTPException(status_code=401, detail="Authentication required")
        return {"_id": user_id}

    async def get_database():
        return object()

    test_app.include_router(pdf_translator.create_pdf_translator_router(get_database, current_user))
    return TestClient(test_app)


def _upload(
    client,
    content,
    *,
    user="alice",
    source="auto",
    target="hi",
    consent=True,
    filename="matter.pdf",
    content_type="application/pdf",
):
    return client.post(
        "/api/translator/pdf",
        headers={"x-test-user": user},
        files={"file": (filename, content, content_type)},
        data={
            "source_language": source,
            "target_language": target,
            "confirm_external_processing": str(consent).lower(),
        },
    )


def test_hindi_translation_reader_and_authenticated_download_use_provider_pdf(monkeypatch):
    observed = install_provider(monkeypatch, prefix="Hindi")
    client = create_client()
    original = pdf_with_pages("Section 420: Witness list.", "Hearing date 15 March 2025.")
    response = _upload(client, original, source="en", target="hi")

    assert response.status_code == 202
    job_id = response.json()["job_id"]
    page_one = client.get(f"/api/translator/jobs/{job_id}?page=1", headers={"x-test-user": "alice"})
    page_two = client.get(f"/api/translator/jobs/{job_id}?page=2", headers={"x-test-user": "alice"})

    assert page_one.status_code == 200
    assert page_one.json()["status"] == "completed"
    assert page_one.json()["target_language"] == "hi"
    assert page_one.json()["source_language"] == "en"
    assert page_one.json()["page"]["original_text"] == "Section 420: Witness list."
    assert page_one.json()["page"]["translated_text"] == "Hindi: Section 420: Witness list."
    assert page_two.json()["page"]["number"] == 2
    assert page_two.json()["page"]["original_text"] == "Hearing date 15 March 2025."
    assert observed["file_name"] == "document.pdf"
    assert observed["file_bytes"] == original
    assert observed["file_content_type"] == "application/pdf"
    assert observed["post_calls"][0]["data"] == {"source": "en", "target": "hi", "api_key": "test-only-key"}
    assert observed["download_calls"][0]["method"] == "GET"
    assert "test-only-key" not in observed["download_calls"][0]["url"]

    download = client.get(f"/api/translator/jobs/{job_id}/download", headers={"x-test-user": "alice"})
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/pdf"
    assert "translated_document_hi.pdf" in download.headers["content-disposition"]
    assert download.content == observed["translated_pdf"]


@pytest.mark.parametrize(
    ("source", "target"),
    [("hi", "en"), ("auto", "hi"), ("auto", "en")],
)
def test_hindi_english_and_automatic_sources_are_forwarded(monkeypatch, source, target):
    observed = install_provider(monkeypatch)
    client = create_client()
    response = _upload(client, pdf_with_pages("Section 4: case record."), source=source, target=target)

    assert response.status_code == 202
    job = client.get(f"/api/translator/jobs/{response.json()['job_id']}", headers={"x-test-user": "alice"}).json()
    assert job["status"] == "completed"
    assert job["source_language"] == source
    assert job["target_language"] == target
    assert observed["post_calls"][0]["data"]["source"] == source
    assert observed["post_calls"][0]["data"]["target"] == target


def test_language_endpoint_checks_both_models_and_requires_authentication(monkeypatch):
    observed = install_provider(monkeypatch)
    client = create_client()
    assert client.get("/api/translator/languages").status_code == 401

    response = client.get("/api/translator/languages", headers={"x-test-user": "alice"})
    assert response.status_code == 200
    assert response.json()["languages"] == [
        {"language": "en", "name": "English"},
        {"language": "hi", "name": "Hindi"},
    ]
    assert observed["languages_url"] == "http://libretranslate.internal:5000/languages"
    assert observed["languages_params"] == {"api_key": "test-only-key"}


def test_missing_language_model_pair_is_reported(monkeypatch):
    install_provider(monkeypatch, languages=[
        {"code": "en", "name": "English", "targets": ["hi"]},
        {"code": "hi", "name": "Hindi", "targets": []},
    ])
    response = create_client().get("/api/translator/languages", headers={"x-test-user": "alice"})
    assert response.status_code == 503
    assert "both English-Hindi" in response.json()["detail"]


def test_pdf_translation_does_not_require_google_key(monkeypatch):
    observed = install_provider(monkeypatch)
    monkeypatch.delenv("GOOGLE_TRANSLATE_API_KEY", raising=False)
    response = _upload(create_client(), pdf_with_pages("Section 8: evidence."), source="en", target="hi")
    assert response.status_code == 202
    assert observed["post_calls"]


def test_libretranslate_api_key_is_optional(monkeypatch):
    observed = install_provider(monkeypatch)
    monkeypatch.delenv("LIBRETRANSLATE_API_KEY", raising=False)
    started = _upload(create_client(), pdf_with_pages("Section 8: evidence."), source="en", target="hi")
    assert started.status_code == 202
    assert observed["languages_params"] is None
    assert observed["post_calls"][0]["data"] == {"source": "en", "target": "hi"}


def test_unavailable_libretranslate_service_is_reported_without_leaking_url(monkeypatch):
    install_provider(monkeypatch, languages_error=httpx.ConnectError("private-service.internal"))
    response = create_client().get("/api/translator/languages", headers={"x-test-user": "alice"})
    assert response.status_code == 502
    assert "Could not reach LibreTranslate" in response.json()["detail"]
    assert "private-service.internal" not in response.json()["detail"]


def test_external_processing_requires_explicit_consent(monkeypatch):
    install_provider(monkeypatch)
    response = _upload(create_client(), pdf_with_pages("Section 4."), consent=False)
    assert response.status_code == 428
    assert "LibreTranslate" in response.json()["detail"]


@pytest.mark.parametrize(
    ("filename", "content_type", "expected_status", "expected_message"),
    [
        ("matter.txt", "application/pdf", 422, ".pdf extension"),
        ("matter.pdf", "application/octet-stream", 415, "application/pdf MIME type"),
    ],
)
def test_upload_extension_and_mime_are_checked(monkeypatch, filename, content_type, expected_status, expected_message):
    install_provider(monkeypatch)
    response = _upload(
        create_client(),
        pdf_with_pages("Section 4."),
        filename=filename,
        content_type=content_type,
    )
    assert response.status_code == expected_status
    assert expected_message in response.json()["detail"]


def test_invalid_corrupt_oversized_and_scanned_pdfs_are_rejected_or_reported(monkeypatch):
    install_provider(monkeypatch)
    client = create_client()
    invalid = _upload(client, b"not a PDF")
    corrupt = _upload(client, b"%PDF-1.7\ncorrupt")
    monkeypatch.setattr(pdf_translator, "MAX_PDF_BYTES", 20)
    oversized = _upload(client, b"%PDF-" + b"0" * 50)

    scan = fitz.open()
    page = scan.new_page()
    pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 100, 100))
    pixmap.clear_with(255)
    page.insert_image(page.rect, stream=pixmap.tobytes("png"))
    scanned_content = scan.tobytes()
    scan.close()
    monkeypatch.setattr(pdf_translator, "MAX_PDF_BYTES", 15 * 1024 * 1024)
    monkeypatch.setenv("PDF_TRANSLATOR_OCR_ENABLED", "false")
    scanned = _upload(client, scanned_content)

    assert invalid.status_code == 422
    assert "not a valid PDF" in invalid.json()["detail"]
    assert corrupt.status_code == 422
    assert "invalid or corrupted" in corrupt.json()["detail"]
    assert oversized.status_code == 413
    assert scanned.status_code == 202
    scanned_job = client.get(f"/api/translator/jobs/{scanned.json()['job_id']}", headers={"x-test-user": "alice"})
    assert scanned_job.json()["status"] == "failed"
    assert "appears to be scanned" in scanned_job.json()["error"]


def test_page_limit_and_password_protected_pdf_are_rejected(monkeypatch):
    page_limit_pdf = pdf_with_pages(*[f"Page {number}" for number in range(pdf_translator.MAX_PDF_PAGES + 1)])
    with pytest.raises(HTTPException) as limit_error:
        pdf_translator._validate_pdf_metadata(page_limit_pdf)
    assert "between 1 and 150 pages" in str(limit_error.value)

    document = fitz.open()
    document.new_page().insert_text((72, 72), "Encrypted source text")
    encrypted = document.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="secret")
    document.close()
    with pytest.raises(HTTPException) as encrypted_error:
        pdf_translator._extract_pdf_pages(encrypted)
    assert "password-protected" in str(encrypted_error.value)


@pytest.mark.parametrize(
    ("source", "target"),
    [("fr", "hi"), ("en", "fr"), ("en", "en"), ("hi", "hi")],
)
def test_unsupported_or_identical_language_pairs_are_rejected(monkeypatch, source, target):
    install_provider(monkeypatch)
    response = _upload(create_client(), pdf_with_pages("Section 4."), source=source, target=target)
    assert response.status_code == 422


def test_libretranslate_file_translation_disabled_is_reported(monkeypatch):
    observed = install_provider(monkeypatch, post_status=403)
    client = create_client()
    started = _upload(client, pdf_with_pages("Section 420."), source="en", target="hi")
    job = client.get(f"/api/translator/jobs/{started.json()['job_id']}", headers={"x-test-user": "alice"}).json()

    assert job["status"] == "failed"
    assert "file translation is enabled" in job["error"]
    assert "provider detail" not in job["error"]
    assert observed["post_calls"]


def test_unavailable_service_and_translation_timeout_are_safe(monkeypatch):
    observed = install_provider(monkeypatch, post_error=httpx.ReadTimeout("private transport detail"))
    client = create_client()
    started = _upload(client, pdf_with_pages("Section 420."), source="en", target="hi")
    job = client.get(f"/api/translator/jobs/{started.json()['job_id']}", headers={"x-test-user": "alice"}).json()

    assert job["status"] == "failed"
    assert "timed out" in job["error"]
    assert "private transport detail" not in job["error"]
    assert observed["timeout"].read == pdf_translator.TRANSLATION_TIMEOUT_SECONDS


def test_download_failure_and_timeout_are_reported(monkeypatch):
    install_provider(monkeypatch, download_status=404)
    client = create_client()
    missing = _upload(client, pdf_with_pages("Section 420."), source="en", target="hi")
    missing_job = client.get(f"/api/translator/jobs/{missing.json()['job_id']}", headers={"x-test-user": "alice"}).json()
    assert missing_job["status"] == "failed"
    assert "could not return the translated PDF" in missing_job["error"]

    install_provider(monkeypatch, download_error=httpx.ReadTimeout("private file URL"))
    timed_out = _upload(client, pdf_with_pages("Section 421."), source="en", target="hi")
    timed_out_job = client.get(f"/api/translator/jobs/{timed_out.json()['job_id']}", headers={"x-test-user": "alice"}).json()
    assert timed_out_job["status"] == "failed"
    assert "timed out" in timed_out_job["error"]


@pytest.mark.parametrize(
    "download_url",
    [
        "https://attacker.example/download_file/secret.pdf",
        "http://libretranslate.internal:5000/download_file/../../secret.pdf",
        "http://libretranslate.internal:5000/translate?file=secret.pdf",
        "//attacker.example/download_file/secret.pdf",
    ],
)
def test_provider_download_url_cannot_redirect_backend_to_another_path_or_host(monkeypatch, download_url):
    observed = install_provider(monkeypatch, post_payload={"translatedFileUrl": download_url})
    client = create_client()
    started = _upload(client, pdf_with_pages("Section 420."), source="en", target="hi")
    job = client.get(f"/api/translator/jobs/{started.json()['job_id']}", headers={"x-test-user": "alice"}).json()

    assert job["status"] == "failed"
    assert "invalid translated-file location" in job["error"]
    assert observed["download_calls"] == []
    assert "attacker.example" not in job["error"]


def test_invalid_translated_content_does_not_become_a_download(monkeypatch):
    install_provider(monkeypatch, download_bytes=b"not a PDF")
    client = create_client()
    started = _upload(client, pdf_with_pages("Section 420."), source="en", target="hi")
    job = client.get(f"/api/translator/jobs/{started.json()['job_id']}", headers={"x-test-user": "alice"}).json()
    assert job["status"] == "failed"
    assert "valid translated PDF" in job["error"]
    assert job["pdf_ready"] is False


def test_document_pages_and_download_are_owner_scoped(monkeypatch):
    install_provider(monkeypatch)
    client = create_client()
    content = pdf_with_pages(*[f"Page number {number}: legal record." for number in range(1, 18)])
    started = _upload(client, content, user="alice", source="en", target="hi")
    job_id = started.json()["job_id"]

    page_17 = client.get(f"/api/translator/jobs/{job_id}?page=17", headers={"x-test-user": "alice"})
    missing_page = client.get(f"/api/translator/jobs/{job_id}?page=18", headers={"x-test-user": "alice"})
    other_user_page = client.get(f"/api/translator/jobs/{job_id}?page=1", headers={"x-test-user": "bob"})
    other_user_download = client.get(f"/api/translator/jobs/{job_id}/download", headers={"x-test-user": "bob"})

    assert page_17.json()["page"]["number"] == 17
    assert missing_page.status_code == 404
    assert other_user_page.status_code == 404
    assert other_user_download.status_code == 404


def test_pdf_upload_uses_the_existing_provider_rate_limit(monkeypatch):
    observed = {}

    async def rate_limited(database, user, provider, limit, **kwargs):
        observed.update({"provider": provider, "limit": limit, **kwargs})
        raise HTTPException(status_code=429, detail="PDF translation limit reached.")

    monkeypatch.setattr(pdf_translator, "_consume_provider_quota", rate_limited)
    install_provider(monkeypatch)
    response = _upload(create_client(), pdf_with_pages("Section 4."), source="en", target="hi")
    assert response.status_code == 429
    assert observed["provider"] == "libretranslate-pdf"
    assert observed["limit"] == pdf_translator.PDF_TRANSLATIONS_PER_USER_MINUTE
    assert observed["global_limit"] == pdf_translator.PDF_TRANSLATIONS_PER_MINUTE_GLOBAL


def test_expired_result_is_removed_from_temporary_store():
    client = create_client()
    job_id = "0a7c0000-0000-0000-0000-000000000000"
    pdf_translator._jobs[job_id] = {"owner_id": "alice", "status": "completed", "expires_at": 0}
    response = client.get(f"/api/translator/jobs/{job_id}", headers={"x-test-user": "alice"})
    assert response.status_code == 404
    assert job_id not in pdf_translator._jobs
