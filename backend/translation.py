from __future__ import annotations

import logging
import os
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.knowledge_hub import _consume_provider_quota

logger = logging.getLogger(__name__)
MAX_TRANSLATION_CHARS = 1000
TRANSLATIONS_PER_USER_MINUTE = 20


class TranslationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=MAX_TRANSLATION_CHARS)
    source: Literal["auto", "en", "hi"]
    target: Literal["en", "hi"]
    confirm_non_sensitive: bool = False

    @field_validator("text")
    @classmethod
    def clean_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Enter text to translate")
        return value

    @model_validator(mode="after")
    def validate_language_pair(self) -> TranslationRequest:
        if self.source != "auto" and self.source == self.target:
            raise ValueError("Choose different source and target languages")
        return self


class TranslationResponse(BaseModel):
    translatedText: str
    source: Literal["en", "hi"]
    target: Literal["en", "hi"]
    detectedLanguage: str | None = None


def create_translation_router(get_database: Any, current_user: Any) -> APIRouter:
    router = APIRouter(tags=["Translation"])

    @router.post("/api/translate", response_model=TranslationResponse)
    async def translate_text(
        body: TranslationRequest,
        user: dict[str, Any] = Depends(current_user),
        database: Any = Depends(get_database),
    ) -> TranslationResponse:
        if not body.confirm_non_sensitive:
            raise HTTPException(
                status_code=428,
                detail=(
                    "Confirm that the text contains no confidential, privileged, "
                    "or personal case information before using the translation service."
                ),
            )

        service_url = os.getenv("LIBRETRANSLATE_URL", "").strip().rstrip("/")
        try:
            parsed_url = urlsplit(service_url)
        except ValueError:
            parsed_url = None
        if not parsed_url or parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise HTTPException(
                status_code=503,
                detail="The translation service is not configured. Contact your administrator.",
            )

        await _consume_provider_quota(
            database,
            user,
            "libretranslate-text",
            TRANSLATIONS_PER_USER_MINUTE,
            limit_message="Translation limit reached. Try again in a minute.",
        )

        form_data = {
            "q": body.text,
            "source": body.source,
            "target": body.target,
            "format": "text",
        }
        api_key = os.getenv("LIBRETRANSLATE_API_KEY", "").strip()
        if api_key:
            form_data["api_key"] = api_key

        timeout = httpx.Timeout(15.0, connect=5.0)
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    f"{service_url}/translate",
                    data=form_data,
                )
        except httpx.TimeoutException:
            logger.warning("LibreTranslate request timed out")
            raise HTTPException(
                status_code=504,
                detail="Translation took too long to respond. Try again.",
            ) from None
        except httpx.HTTPError as error:
            logger.warning("LibreTranslate request failed (%s)", type(error).__name__)
            raise HTTPException(
                status_code=502,
                detail="Could not reach the translation service. Try again later.",
            ) from None

        if response.status_code == 429:
            raise HTTPException(
                status_code=429,
                detail="The translation service is busy. Try again shortly.",
            )
        if response.status_code >= 400:
            logger.warning("LibreTranslate returned HTTP %s", response.status_code)
            raise HTTPException(
                status_code=502,
                detail="The translation service could not complete the request.",
            )

        try:
            payload = response.json()
        except ValueError:
            raise HTTPException(
                status_code=502,
                detail="The translation service returned an unreadable response.",
            ) from None

        if not isinstance(payload, dict):
            raise HTTPException(
                status_code=502,
                detail="The translation service returned an unexpected response.",
            )

        translated_text = payload.get("translatedText")
        if not isinstance(translated_text, str) or not translated_text.strip():
            raise HTTPException(
                status_code=502,
                detail="The translation service returned an unexpected response.",
            )

        detected = payload.get("detectedLanguage")
        if isinstance(detected, dict):
            detected = detected.get("language")
        if isinstance(detected, str):
            detected = detected.strip().casefold().split("-", 1)[0]
        else:
            detected = None

        if body.source == "auto":
            if detected not in {"en", "hi"}:
                raise HTTPException(
                    status_code=422,
                    detail="Auto-detection supports English and Hindi text only. Choose a source language.",
                )
            source = detected
        else:
            source = body.source

        return TranslationResponse(
            translatedText=translated_text,
            source=source,
            target=body.target,
            detectedLanguage=detected,
        )

    return router
