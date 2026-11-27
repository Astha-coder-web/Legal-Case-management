from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response

from backend.knowledge_hub import _consume_provider_quota

logger = logging.getLogger(__name__)

MAX_PDF_BYTES = 15 * 1024 * 1024
MAX_TRANSLATED_PDF_BYTES = 30 * 1024 * 1024
MAX_PDF_PAGES = 150
MAX_PDF_CHARS = 300_000
JOB_TTL_SECONDS = 60 * 60
MAX_ACTIVE_JOBS_PER_USER = 2
MAX_ACTIVE_JOBS_TOTAL = 8
MAX_RETAINED_JOBS_PER_USER = 4
MAX_RETAINED_JOBS_TOTAL = 16
PDF_TRANSLATIONS_PER_USER_MINUTE = 3
PDF_TRANSLATIONS_PER_MINUTE_GLOBAL = 12
LANGUAGE_CACHE_SECONDS = 60 * 60
TRANSLATION_TIMEOUT_SECONDS = 300.0

_LANGUAGE_NAMES = {"en": "English", "hi": "Hindi"}
_jobs: dict[str, dict[str, Any]] = {}
_jobs_lock = threading.RLock()
_language_cache: tuple[float, str, list[dict[str, str]]] | None = None


def _service_config() -> tuple[str, Any, str]:
    service_url = os.getenv("LIBRETRANSLATE_URL", "").strip().rstrip("/")
    try:
        parsed = urlsplit(service_url)
        _ = parsed.port
    except ValueError:
        parsed = None
    if (
        not parsed
        or parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or "\\" in parsed.path
        or "%" in parsed.path
        or any(part in {".", ".."} for part in parsed.path.split("/"))
    ):
        raise HTTPException(
            status_code=503,
            detail="PDF translation is not configured. Check LIBRETRANSLATE_URL on the backend.",
        )
    api_key = os.getenv("LIBRETRANSLATE_API_KEY", "").strip()
    return service_url, parsed, api_key


def _cleanup_expired_jobs() -> None:
    now = time.time()
    with _jobs_lock:
        for job_id in [
            key for key, value in _jobs.items()
            if value["status"] in {"completed", "failed"} and value["expires_at"] <= now
        ]:
            del _jobs[job_id]


def cleanup_expired_pdf_jobs() -> None:
    """Periodic cleanup entry point used by the API's existing scheduler."""
    _cleanup_expired_jobs()


def _owned_job(job_id: str, user: dict[str, Any]) -> dict[str, Any]:
    _cleanup_expired_jobs()
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job or job["owner_id"] != str(user["_id"]):
            raise HTTPException(status_code=404, detail="Translation job not found or expired.")
        return job


def _set_job(job_id: str, **changes: Any) -> None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is not None:
            job.update(changes)


def _validate_pdf_metadata(content: bytes) -> None:
    """Reject damaged, encrypted, or out-of-range PDFs before calling LibreTranslate."""
    try:
        import fitz
    except ImportError:
        raise HTTPException(status_code=503, detail="PDF support is unavailable. Install the backend PDF dependencies.") from None
    if not content.startswith(b"%PDF-"):
        raise HTTPException(status_code=422, detail="The uploaded file is not a valid PDF.")
    try:
        document = fitz.open(stream=content, filetype="pdf")
    except Exception:
        raise HTTPException(status_code=422, detail="The PDF is invalid or corrupted and could not be opened.") from None
    with document:
        if document.needs_pass:
            raise HTTPException(status_code=422, detail="This PDF is password-protected. Remove its password before uploading.")
        if not 1 <= document.page_count <= MAX_PDF_PAGES:
            raise HTTPException(status_code=422, detail=f"PDFs must contain between 1 and {MAX_PDF_PAGES} pages.")


def _provider_http_error(status_code: int, *, downloading: bool = False) -> HTTPException:
    if status_code == 429:
        return HTTPException(status_code=429, detail="LibreTranslate is rate limited. Wait a moment and try again.")
    if status_code in (401, 403):
        return HTTPException(
            status_code=503,
            detail="LibreTranslate rejected file translation. Check its API key and ensure file translation is enabled on the service.",
        )
    if status_code == 400:
        return HTTPException(
            status_code=422,
            detail="LibreTranslate could not process this PDF or language pair. Check PDF support and the installed Hindi-English models.",
        )
    if status_code == 404 and downloading:
        return HTTPException(status_code=502, detail="LibreTranslate could not return the translated PDF. Try the translation again.")
    if status_code == 404:
        return HTTPException(status_code=503, detail="LibreTranslate file translation is unavailable. Check the service endpoint configuration.")
    return HTTPException(status_code=502, detail="LibreTranslate could not complete the PDF translation.")


async def get_supported_languages() -> list[dict[str, str]]:
    """Verify the configured service has both English-Hindi model directions."""
    global _language_cache
    service_url, _, api_key = _service_config()
    if _language_cache and _language_cache[0] > time.time() and _language_cache[1] == service_url:
        return [dict(item) for item in _language_cache[2]]

    params = {"api_key": api_key} if api_key else None
    timeout = httpx.Timeout(15.0, connect=5.0)
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            response = await client.get(f"{service_url}/languages", params=params)
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="LibreTranslate timed out while checking available languages.") from None
    except httpx.HTTPError as error:
        logger.warning("LibreTranslate language request failed (%s)", type(error).__name__)
        raise HTTPException(status_code=502, detail="Could not reach LibreTranslate. Check the service address and retry.") from None

    if response.status_code != 200:
        logger.warning("LibreTranslate language endpoint returned HTTP %s", response.status_code)
        raise _provider_http_error(response.status_code)
    try:
        payload = response.json()
    except ValueError:
        raise HTTPException(status_code=502, detail="LibreTranslate returned an unreadable language list.") from None
    if not isinstance(payload, list):
        raise HTTPException(status_code=502, detail="LibreTranslate returned an unexpected language list.")

    language_map: dict[str, dict[str, Any]] = {}
    for item in payload:
        if not isinstance(item, dict) or not isinstance(item.get("code"), str):
            continue
        code = item["code"].casefold()
        if code in _LANGUAGE_NAMES:
            language_map[code] = item

    english_targets = language_map.get("en", {}).get("targets", [])
    hindi_targets = language_map.get("hi", {}).get("targets", [])
    if not isinstance(english_targets, list) or not isinstance(hindi_targets, list):
        english_targets, hindi_targets = [], []
    if "hi" not in [str(code).casefold() for code in english_targets] or "en" not in [str(code).casefold() for code in hindi_targets]:
        raise HTTPException(
            status_code=503,
            detail="LibreTranslate is reachable, but both English-Hindi translation models are not installed. Install en-to-hi and hi-to-en models, then retry.",
        )

    normalized = [
        {
            "language": code,
            "name": language_map[code].get("name") if isinstance(language_map[code].get("name"), str) else _LANGUAGE_NAMES[code],
        }
        for code in ("en", "hi")
    ]
    _language_cache = (time.time() + LANGUAGE_CACHE_SECONDS, service_url, normalized)
    return [dict(item) for item in normalized]


def _validated_download_url(download_url: str, service_url: str, service: Any) -> str:
    """Accept only a same-origin, same-prefix LibreTranslate download file path."""
    if not isinstance(download_url, str) or not download_url or len(download_url) > 2048:
        raise HTTPException(status_code=502, detail="LibreTranslate returned an invalid translated-file location.")
    try:
        candidate = urlsplit(download_url)
        _ = candidate.port
        resolved = urlsplit(urljoin(f"{service_url}/", download_url))
    except ValueError:
        raise HTTPException(status_code=502, detail="LibreTranslate returned an invalid translated-file location.") from None

    expected_port = service.port or (443 if service.scheme == "https" else 80)
    try:
        candidate_port = resolved.port or (443 if resolved.scheme == "https" else 80)
    except ValueError:
        candidate_port = None
    if (
        resolved.scheme != service.scheme
        or (resolved.hostname or "").casefold() != (service.hostname or "").casefold()
        or candidate_port != expected_port
        or resolved.username
        or resolved.password
        or resolved.query
        or resolved.fragment
        or "\\" in resolved.path
        or "%" in resolved.path
    ):
        raise HTTPException(status_code=502, detail="LibreTranslate returned an invalid translated-file location.")

    decoded_path = unquote(resolved.path)
    base_path = service.path.rstrip("/")
    expected_path = f"{base_path}/download_file/"
    if decoded_path != resolved.path or not resolved.path.startswith(expected_path):
        raise HTTPException(status_code=502, detail="LibreTranslate returned an invalid translated-file location.")
    filename = resolved.path[len(expected_path):]
    if (
        not filename
        or "/" in filename
        or filename.startswith(".")
        or not filename.lower().endswith(".pdf")
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,180}", filename)
    ):
        raise HTTPException(status_code=502, detail="LibreTranslate returned an invalid translated-file location.")

    # Build the URL from trusted service configuration, never from provider-returned origin data.
    return f"{service.scheme}://{service.netloc}{resolved.path}"


async def _translate_pdf_file(content: bytes, source_language: str, target_language: str) -> bytes:
    service_url, service, api_key = _service_config()
    form_data = {"source": source_language, "target": target_language}
    if api_key:
        form_data["api_key"] = api_key
    timeout = httpx.Timeout(TRANSLATION_TIMEOUT_SECONDS, connect=5.0)

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            response = await client.post(
                f"{service_url}/translate_file",
                data=form_data,
                files={"file": ("document.pdf", content, "application/pdf")},
            )
            if response.status_code != 200:
                logger.warning("LibreTranslate file endpoint returned HTTP %s", response.status_code)
                raise _provider_http_error(response.status_code)
            if len(response.content) > 16 * 1024:
                raise HTTPException(status_code=502, detail="LibreTranslate returned an unexpected translation response.")
            try:
                payload = response.json()
            except ValueError:
                raise HTTPException(status_code=502, detail="LibreTranslate returned an unreadable translation response.") from None
            if not isinstance(payload, dict) or not isinstance(payload.get("translatedFileUrl"), str):
                raise HTTPException(status_code=502, detail="LibreTranslate returned an unexpected translation response.")

            download_url = _validated_download_url(payload["translatedFileUrl"], service_url, service)
            async with client.stream("GET", download_url) as download_response:
                if download_response.status_code != 200:
                    logger.warning("LibreTranslate file download returned HTTP %s", download_response.status_code)
                    raise _provider_http_error(download_response.status_code, downloading=True)
                length = download_response.headers.get("content-length")
                if length:
                    try:
                        if int(length) > MAX_TRANSLATED_PDF_BYTES:
                            raise HTTPException(status_code=502, detail="The translated PDF exceeds the download size limit.")
                    except ValueError:
                        pass
                translated = bytearray()
                async for chunk in download_response.aiter_bytes():
                    if len(translated) + len(chunk) > MAX_TRANSLATED_PDF_BYTES:
                        raise HTTPException(status_code=502, detail="The translated PDF exceeds the download size limit.")
                    translated.extend(chunk)
    except HTTPException:
        raise
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="LibreTranslate file translation timed out. Retry the translation.") from None
    except httpx.HTTPError as error:
        logger.warning("LibreTranslate file request failed (%s)", type(error).__name__)
        raise HTTPException(status_code=502, detail="Could not reach LibreTranslate. Check the service and retry.") from None

    content_bytes = bytes(translated)
    if not content_bytes.startswith(b"%PDF-"):
        raise HTTPException(status_code=502, detail="LibreTranslate did not return a valid translated PDF.")
    return content_bytes


def _extract_pdf_pages(content: bytes, language: str = "en", require_text: bool = True) -> list[str]:
    try:
        import fitz
    except ImportError:
        raise HTTPException(status_code=503, detail="PDF support is unavailable. Install the backend PDF dependencies.") from None

    if not content.startswith(b"%PDF-"):
        raise HTTPException(status_code=422, detail="The uploaded file is not a valid PDF.")
    try:
        document = fitz.open(stream=content, filetype="pdf")
    except Exception:
        raise HTTPException(status_code=422, detail="The PDF is invalid or corrupted and could not be opened.") from None

    with document:
        if document.needs_pass:
            raise HTTPException(status_code=422, detail="This PDF is password-protected. Remove its password before uploading.")
        if not 1 <= document.page_count <= MAX_PDF_PAGES:
            raise HTTPException(status_code=422, detail=f"PDFs must contain between 1 and {MAX_PDF_PAGES} pages.")

        ocr_enabled = os.getenv("PDF_TRANSLATOR_OCR_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
        tesseract_cmd = os.getenv("TESSERACT_CMD", "").strip()
        if tesseract_cmd:
            executable = Path(tesseract_cmd).expanduser()
            if executable.is_file():
                os.environ["PATH"] = f"{executable.parent}{os.pathsep}{os.environ.get('PATH', '')}"
            elif not shutil.which(tesseract_cmd):
                raise HTTPException(status_code=503, detail="The configured Tesseract executable was not found. Check TESSERACT_CMD.")
        tesseract_available = bool(shutil.which("tesseract"))
        tessdata = os.getenv("PDF_TRANSLATOR_TESSDATA_PATH", "").strip() or None
        ocr_language = {"en": "eng", "hi": "hin", "auto": "eng+hin"}.get(language, "eng")
        pages: list[str] = []
        extracted_chars = 0
        for page_number, page in enumerate(document, start=1):
            text = page.get_text("text", sort=True).strip()
            has_images = bool(page.get_images(full=True))
            if len(text) < 20 and has_images:
                if not ocr_enabled:
                    raise HTTPException(status_code=422, detail=f"Page {page_number} appears to be scanned. Enable OCR with Tesseract or upload a searchable PDF.")
                if not tesseract_available:
                    raise HTTPException(status_code=503, detail="OCR is enabled but Tesseract was not found. Install it and set TESSERACT_CMD or add it to PATH.")
                try:
                    text = page.get_textpage_ocr(language=ocr_language, dpi=200, full=True, tessdata=tessdata).extractText().strip()
                except Exception:
                    logger.warning("PDF OCR failed on page %s", page_number)
                    raise HTTPException(status_code=422, detail=f"OCR could not read page {page_number}. Check the Tesseract language data for {language} or upload a searchable PDF.") from None
            pages.append(text)
            extracted_chars += len(text)
            if extracted_chars > MAX_PDF_CHARS:
                raise HTTPException(status_code=413, detail=f"Extracted text exceeds the {MAX_PDF_CHARS:,}-character limit.")
        if require_text and not any(page.strip() for page in pages):
            raise HTTPException(status_code=422, detail="No selectable text was found in this PDF. Enable OCR for scanned documents or use a searchable PDF.")
        return pages


async def _run_translation(job_id: str, content: bytes, source_language: str, target_language: str) -> None:
    try:
        _set_job(job_id, status="processing", stage="extracting", current_page=0)
        original_pages = await asyncio.to_thread(_extract_pdf_pages, content, source_language, True)
        _set_job(job_id, page_count=len(original_pages), stage="translating", current_page=0)
        translated_pdf = await _translate_pdf_file(content, source_language, target_language)
        _set_job(job_id, stage="reading")
        translated_pages = await asyncio.to_thread(_extract_pdf_pages, translated_pdf, target_language, False)

        page_count = max(len(original_pages), len(translated_pages))
        page_rows = [
            {
                "original_text": original_pages[index] if index < len(original_pages) else "",
                "translated_text": translated_pages[index] if index < len(translated_pages) else "",
            }
            for index in range(page_count)
        ]
        _set_job(
            job_id,
            status="completed",
            stage="complete",
            current_page=page_count,
            page_count=page_count,
            pages=page_rows,
            pdf_bytes=translated_pdf,
            error=None,
            pdf_error=None,
            expires_at=time.time() + JOB_TTL_SECONDS,
            source_pdf=None,
        )
    except HTTPException as error:
        logger.warning("PDF translation job %s failed during processing (HTTP %s)", job_id, error.status_code)
        _set_job(job_id, status="failed", stage="failed", error=error.detail, source_pdf=None, expires_at=time.time() + JOB_TTL_SECONDS)
    except Exception as error:
        logger.warning("PDF translation job %s failed (%s)", job_id, type(error).__name__)
        _set_job(
            job_id,
            status="failed",
            stage="failed",
            error="PDF translation failed unexpectedly. Check the PDF and LibreTranslate configuration, then retry.",
            source_pdf=None,
            expires_at=time.time() + JOB_TTL_SECONDS,
        )


def create_pdf_translator_router(get_database: Any, current_user: Any) -> APIRouter:
    router = APIRouter(prefix="/api/translator", tags=["PDF Translator"])
    user_dependency = Depends(current_user)
    database_dependency = Depends(get_database)

    @router.get("/languages")
    async def languages(user: dict[str, Any] = user_dependency) -> dict[str, Any]:
        return {"languages": await get_supported_languages()}

    @router.post("/pdf", status_code=202)
    async def start_pdf_translation(
        background_tasks: BackgroundTasks,
        user: dict[str, Any] = user_dependency,
        database: Any = database_dependency,
        file: UploadFile = File(...),
        source_language: str = Form(default="auto"),
        target_language: str = Form(default="hi"),
        confirm_external_processing: bool = Form(default=False),
    ) -> dict[str, Any]:
        source_language = source_language.strip().casefold()
        target_language = target_language.strip().casefold()
        if source_language not in {"auto", "en", "hi"}:
            raise HTTPException(status_code=422, detail="Choose English, Hindi, or automatic source detection.")
        if target_language not in {"en", "hi"}:
            raise HTTPException(status_code=422, detail="Choose English or Hindi as the target language.")
        if source_language != "auto" and source_language == target_language:
            raise HTTPException(status_code=422, detail="Choose different source and target languages.")
        if not confirm_external_processing:
            raise HTTPException(status_code=428, detail="Confirm that you are authorized to send this document to the configured LibreTranslate service before continuing.")
        if not file.filename or Path(file.filename).suffix.casefold() != ".pdf":
            await file.close()
            raise HTTPException(status_code=422, detail="Choose a file with a .pdf extension.")
        if (file.content_type or "").split(";", 1)[0].strip().casefold() != "application/pdf":
            await file.close()
            raise HTTPException(status_code=415, detail="The uploaded file must use the application/pdf MIME type.")

        try:
            await file.seek(0)
            content = await file.read(MAX_PDF_BYTES + 1)
        finally:
            await file.close()
        if len(content) > MAX_PDF_BYTES:
            raise HTTPException(status_code=413, detail=f"PDF file exceeds the {MAX_PDF_BYTES // (1024 * 1024)} MB upload limit.")
        if not content.startswith(b"%PDF-"):
            raise HTTPException(status_code=422, detail="The uploaded file is not a valid PDF.")
        await asyncio.to_thread(_validate_pdf_metadata, content)

        supported = await get_supported_languages()
        if {item["language"] for item in supported} != {"en", "hi"}:
            raise HTTPException(status_code=503, detail="LibreTranslate does not have the required Hindi-English language models installed.")

        await _consume_provider_quota(
            database,
            user,
            "libretranslate-pdf",
            PDF_TRANSLATIONS_PER_USER_MINUTE,
            global_limit=PDF_TRANSLATIONS_PER_MINUTE_GLOBAL,
            limit_message="PDF translation limit reached. Wait a minute before uploading another document.",
        )

        _cleanup_expired_jobs()
        owner_id = str(user["_id"])
        job_id = str(uuid.uuid4())
        with _jobs_lock:
            active = [job for job in _jobs.values() if job["status"] in {"queued", "processing"}]
            if len(active) >= MAX_ACTIVE_JOBS_TOTAL or sum(job["owner_id"] == owner_id for job in active) >= MAX_ACTIVE_JOBS_PER_USER:
                raise HTTPException(status_code=429, detail="Too many PDF translations are already running. Wait for one to finish before uploading another.")
            retained = [job for job in _jobs.values() if job["owner_id"] == owner_id]
            if len(_jobs) >= MAX_RETAINED_JOBS_TOTAL or len(retained) >= MAX_RETAINED_JOBS_PER_USER:
                raise HTTPException(status_code=429, detail="Your temporary PDF result limit is full. Wait for an earlier result to expire before uploading another document.")
            _jobs[job_id] = {
                "owner_id": owner_id,
                "status": "queued",
                "stage": "queued",
                "source_language": source_language,
                "target_language": target_language,
                "page_count": 0,
                "current_page": 0,
                "pages": None,
                "pdf_bytes": None,
                "error": None,
                "pdf_error": None,
                "expires_at": time.time() + JOB_TTL_SECONDS,
                "source_pdf": content,
            }
        background_tasks.add_task(_run_translation, job_id, content, source_language, target_language)
        return {"job_id": job_id, "status": "queued", "message": "Your PDF is queued for translation.", "expires_in_seconds": JOB_TTL_SECONDS}

    @router.get("/jobs/{job_id}")
    async def job_status(
        job_id: str,
        user: dict[str, Any] = user_dependency,
        page: int = Query(default=1, ge=1),
    ) -> dict[str, Any]:
        if not re.fullmatch(r"[0-9a-f-]{36}", job_id):
            raise HTTPException(status_code=404, detail="Translation job not found or expired.")
        job = _owned_job(job_id, user)
        result: dict[str, Any] = {
            "job_id": job_id,
            "status": job["status"],
            "stage": job["stage"],
            "current_page": job["current_page"],
            "page_count": job["page_count"],
            "source_language": job["source_language"],
            "target_language": job["target_language"],
            "expires_in_seconds": max(0, int(job["expires_at"] - time.time())),
            "error": job["error"],
            "pdf_error": job["pdf_error"],
            "pdf_ready": bool(job["pdf_bytes"]),
        }
        if job["pages"] is not None:
            if page > job["page_count"]:
                raise HTTPException(status_code=404, detail="That document page does not exist.")
            result["page"] = {"number": page, **job["pages"][page - 1]}
        return result

    @router.get("/jobs/{job_id}/download")
    async def download_pdf(job_id: str, user: dict[str, Any] = user_dependency) -> Response:
        if not re.fullmatch(r"[0-9a-f-]{36}", job_id):
            raise HTTPException(status_code=404, detail="Translation job not found or expired.")
        job = _owned_job(job_id, user)
        if job["status"] != "completed" or not job["pdf_bytes"]:
            raise HTTPException(status_code=409, detail="The translated PDF is not ready yet.")
        filename = f"translated_document_{job['target_language']}.pdf"
        return Response(
            content=job["pdf_bytes"],
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            },
        )

    return router
