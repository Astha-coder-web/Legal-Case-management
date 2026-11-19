"""Abstract storage service interface.

All storage backends (Cloudinary, GridFS-legacy) implement this interface.
Route handlers only depend on this abstraction; they never import a concrete
backend directly.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from fastapi import UploadFile


@dataclass
class StoredFile:
    """Metadata returned after a successful upload."""

    # The opaque identifier used to retrieve or delete the file later.
    # For Cloudinary this is the public_id; for GridFS it is the ObjectId string.
    storage_id: str

    # The original filename as supplied by the uploader.
    original_filename: str

    # Detected / confirmed MIME type.
    content_type: str

    # Size in bytes.
    size: int

    # Backend-specific extras (format, resource_type, url, …)
    extra: dict[str, Any]


class StorageService(ABC):
    """Interface that every storage backend must satisfy."""

    @abstractmethod
    async def upload(
        self,
        upload: UploadFile,
        *,
        folder: str,
        public_id: str | None = None,
        resource_type: str = "auto",
    ) -> StoredFile:
        """Upload a file and return its stored metadata."""

    @abstractmethod
    async def delete(self, storage_id: str, resource_type: str = "auto") -> None:
        """Permanently delete a file by its storage_id."""

    @abstractmethod
    async def get_download_url(
        self,
        storage_id: str,
        *,
        expires_in: int = 300,
        resource_type: str = "auto",
    ) -> str:
        """Return a short-lived authenticated download URL."""
