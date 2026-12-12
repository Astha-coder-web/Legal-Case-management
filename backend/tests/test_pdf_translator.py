from __future__ import annotations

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


def install_provider(
    monkeypatch,
    *,
    prefix="Mock translation",
    languages_error=None,
    translate_status=200,
    translate_payload=None,
    translate_error=None,
    translated_texts=None,
    languages=None,
):
    service_url = "http://libretranslate.internal:5000"
    monkeypatch.setenv("LIBRETRANSLATE_URL", service_url)
    monkeypatch.setenv("LIBRETRANSLATE_API_KEY", "test-only-key")
    monkeypatch.delenv("GOOGLE_TRANSLATE_API_KEY", raising=False)
    observed = {"language_calls": 0, "post_calls": []}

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

        async def post(self, url, *, json=None):
            observed["post_calls"].append({"url": url, "json": json})
            if translate_error:
                raise translate_error
            if translate_status >= 400:
                return httpx.Response(translate_status, json={"error": "provider detail is not exposed"})
            if translate_payload is not None:
                payload = translate_payload
            else:
                source_texts = json["q"]
                payload = {
                    "translatedText": translated_texts
                    if translated_texts is not None
                    else [f"{prefix}: {text}" for text in source_texts],
                }
            return httpx.Response(200, json=payload)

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


def test_hindi_translation_reader_and_authenticated_download_use_embedded_unicode_font(monkeypatch):
    expected_translations = ["धारा 420: गवाहों की सूची।", "सुनवाई की तारीख 15 मार्च 2025।"]
    observed = install_provider(monkeypatch, translated_texts=expected_translations)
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
    assert page_one.json()["page"]["translated_text"] == expected_translations[0]
    assert page_two.json()["page"]["number"] == 2
    assert page_two.json()["page"]["original_text"] == "Hearing date 15 March 2025."
    assert observed["post_calls"][0]["url"] == "http://libretranslate.internal:5000/translate"
    assert observed["post_calls"][0]["json"] == {
        "q": ["Section 420: Witness list.", "Hearing date 15 March 2025."],
        "source": "en",
        "target": "hi",
        "format": "text",
        "api_key": "test-only-key",
    }

    download = client.get(f"/api/translator/jobs/{job_id}/download", headers={"x-test-user": "alice"})
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/pdf"
    assert "translated_document_hi.pdf" in download.headers["content-disposition"]
    with fitz.open(stream=download.content, filetype="pdf") as translated_pdf:
        assert translated_pdf.page_count == 2
        assert translated_pdf[0].get_text().strip() == expected_translations[0]
        assert translated_pdf[1].get_text().strip() == expected_translations[1]
        embedded_font_names = {font[3] for font in translated_pdf[0].get_fonts(full=True)}
        assert any("Noto Sans Devanagari" in name for name in embedded_font_names)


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
    assert observed["post_calls"][0]["json"]["source"] == source
    assert observed["post_calls"][0]["json"]["target"] == target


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
    assert observed["post_calls"][0]["json"] == {
        "q": ["Section 8: evidence."],
        "source": "en",
        "target": "hi",
        "format": "text",
    }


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


def test_libretranslate_text_translation_rejection_is_reported(monkeypatch):
    observed = install_provider(monkeypatch, translate_status=403)
    client = create_client()
    started = _upload(client, pdf_with_pages("Section 420."), source="en", target="hi")
    job = client.get(f"/api/translator/jobs/{started.json()['job_id']}", headers={"x-test-user": "alice"}).json()

    assert job["status"] == "failed"
    assert "rejected text translation" in job["error"]
    assert "provider detail" not in job["error"]
    assert observed["post_calls"]


def test_unavailable_service_and_translation_timeout_are_safe(monkeypatch):
    observed = install_provider(monkeypatch, translate_error=httpx.ReadTimeout("private transport detail"))
    client = create_client()
    started = _upload(client, pdf_with_pages("Section 420."), source="en", target="hi")
    job = client.get(f"/api/translator/jobs/{started.json()['job_id']}", headers={"x-test-user": "alice"}).json()

    assert job["status"] == "failed"
    assert "timed out" in job["error"]
    assert "private transport detail" not in job["error"]
    assert observed["timeout"].read == pdf_translator.TRANSLATION_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    "translation_payload",
    [
        {"translatedText": "not a list"},
        {"translatedText": [""]},
        {"translatedText": ["", "second page"]},
        {"translatedText": ["only one page"]},
    ],
)
def test_invalid_or_empty_translation_response_does_not_create_pdf(monkeypatch, translation_payload):
    install_provider(monkeypatch, translate_payload=translation_payload)
    client = create_client()
    started = _upload(client, pdf_with_pages("Section 420.", "Witness statement."), source="en", target="hi")
    job = client.get(f"/api/translator/jobs/{started.json()['job_id']}", headers={"x-test-user": "alice"}).json()

    assert job["status"] == "failed"
    assert "LibreTranslate returned" in job["error"]
    assert job["pdf_ready"] is False


def test_translation_keeps_blank_pages_and_page_boundaries(monkeypatch):
    translations = ["धारा 4: साक्ष्य।", "गवाह का बयान।"]
    observed = install_provider(monkeypatch, translated_texts=translations)
    client = create_client()
    content = pdf_with_pages("Section 4: evidence.", "", "Witness statement.")
    started = _upload(client, content, source="en", target="hi")
    job = client.get(f"/api/translator/jobs/{started.json()['job_id']}", headers={"x-test-user": "alice"}).json()
    downloaded = client.get(
        f"/api/translator/jobs/{started.json()['job_id']}/download",
        headers={"x-test-user": "alice"},
    )

    assert job["status"] == "completed"
    assert job["page_count"] == 3
    assert observed["post_calls"][0]["json"]["q"] == ["Section 4: evidence.", "Witness statement."]
    assert job["page"]["translated_text"] == translations[0]
    with fitz.open(stream=downloaded.content, filetype="pdf") as translated_pdf:
        assert translated_pdf.page_count == 3
        assert translated_pdf[0].get_text().strip() == translations[0]
        assert translated_pdf[1].get_text().strip() == ""
        assert translated_pdf[2].get_text().strip() == translations[1]


def test_generated_pdf_rejects_text_that_would_overflow_a_page():
    source = pdf_with_pages("Short source page.")
    long_translation = "Translated legal text. " * 1200

    with pytest.raises(HTTPException) as error:
        pdf_translator._generate_translated_pdf(source, [long_translation])

    assert error.value.status_code == 422
    assert "does not fit on page 1" in error.value.detail


def test_generated_pdf_preserves_text_across_wrapped_lines():
    source = pdf_with_pages("Short source page.")
    translation = "Translated legal text. " * 60
    result = pdf_translator._generate_translated_pdf(source, [translation])

    with fitz.open(stream=result, filetype="pdf") as translated_pdf:
        extracted = translated_pdf[0].get_text()

    assert " ".join(extracted.split()) == " ".join(translation.split())


def test_generated_pdf_preserves_latin_names_inside_hindi_text():
    source = pdf_with_pages("Short source page.")
    translation = "धारा 420: John Smith ने Rs. 500 का भुगतान किया।"
    result = pdf_translator._generate_translated_pdf(source, [translation])

    with fitz.open(stream=result, filetype="pdf") as translated_pdf:
        page = translated_pdf[0]
        assert " ".join(page.get_text().split()) == translation
        font_names = {font[3] for font in page.get_fonts(full=True)}

    assert "Noto Sans Devanagari Regular" in font_names
    assert "Helvetica" in font_names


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
