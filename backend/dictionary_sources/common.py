from __future__ import annotations

import asyncio
import re
import unicodedata
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

import httpx


class _PlainTextParser(HTMLParser):
    _BLOCK_TAGS = {"br", "dd", "div", "li", "ol", "p", "section", "ul"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._ignored = 0

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "template"}:
            self._ignored += 1
        elif not self._ignored and tag in self._BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "template"}:
            self._ignored = max(0, self._ignored - 1)
        elif not self._ignored and tag in self._BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._ignored:
            self.parts.append(data)


def plain_text(value: Any, *, max_length: int = 5000) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    parser = _PlainTextParser()
    parser.feed(value[: max_length * 4])
    parser.close()
    return re.sub(r"\s+", " ", " ".join(parser.parts)).strip()[:max_length]


def normalized_title(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(re.findall(r"[\w]+", value, flags=re.UNICODE))


def safe_official_url(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = urlparse(value)
    except ValueError:
        return None
    hostname = (parsed.hostname or "").casefold().rstrip(".")
    is_official = (
        hostname in {"indiacode.gov.in", "egazette.gov.in", "legislative.gov.in"}
        or hostname.endswith(".gov.in")
        or hostname.endswith(".nic.in")
    )
    return value if parsed.scheme == "https" and is_official else None


def wikimedia_headers(user_agent: str) -> dict[str, str]:
    return {
        "Accept": "application/json",
        "Api-User-Agent": user_agent,
        "User-Agent": user_agent,
    }


async def get_with_retry(
    client: Any,
    url: str,
    *,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    attempts: int = 2,
) -> Any:
    """Retry one transient read failure with a short, bounded exponential delay."""
    max_attempts = max(1, min(attempts, 3))
    for attempt in range(max_attempts):
        try:
            response = await client.get(url, params=params, headers=headers)
        except httpx.TransportError:
            if attempt + 1 >= max_attempts:
                raise
            await asyncio.sleep(0.15 * (2**attempt))
            continue
        if response.status_code in {429, 500, 502, 503, 504} and attempt + 1 < max_attempts:
            retry_after = response.headers.get("Retry-After", "").strip()
            delay: float | None = None
            if retry_after:
                try:
                    delay = max(0.0, float(retry_after))
                except ValueError:
                    try:
                        retry_at = parsedate_to_datetime(retry_after)
                        if retry_at.tzinfo is None:
                            retry_at = retry_at.replace(tzinfo=timezone.utc)
                        delay = max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
                    except (TypeError, ValueError, OverflowError):
                        delay = None
            if delay is None:
                delay = 1.0 if response.status_code == 429 else 0.2 * (2**attempt)
            # Do not retry earlier than the server asks. If it asks us to wait
            # longer than this short request budget, return the original response.
            if delay > 3.0:
                return response
            await asyncio.sleep(delay)
            continue
        if response.status_code < 400 and len(response.content) > 1_500_000:
            raise ValueError("Dictionary provider response exceeded the size limit")
        return response
    return response
