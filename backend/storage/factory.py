"""Storage service factory.

Returns a CloudinaryService when Cloudinary credentials are present, or falls
back to GridFSService for local development without Cloudinary configured.
"""
from __future__ import annotations

import logging

from backend import config
from backend.storage.base import StorageService

logger = logging.getLogger(__name__)

_storage_service: StorageService | None = None


def get_storage_service() -> StorageService:
    """Return the configured storage service (singleton)."""
    global _storage_service
    if _storage_service is not None:
        return _storage_service

    if all(
        [
            config.CLOUDINARY_CLOUD_NAME,
            config.CLOUDINARY_API_KEY,
            config.CLOUDINARY_API_SECRET,
        ]
    ):
        from backend.storage.cloudinary_service import CloudinaryService

        _storage_service = CloudinaryService()
        logger.info("Storage backend: Cloudinary (cloud=%s)", config.CLOUDINARY_CLOUD_NAME)
    else:
        from backend.database import get_attachments_bucket
        from backend.storage.gridfs_service import GridFSService

        _storage_service = GridFSService(get_attachments_bucket())
        logger.warning(
            "Storage backend: GridFS (local fallback). "
            "Configure Cloudinary credentials for production use."
        )

    return _storage_service


def reset_storage_service(service: StorageService | None = None) -> None:
    """Replace the singleton — used in tests."""
    global _storage_service
    _storage_service = service
