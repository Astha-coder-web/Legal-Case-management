"""GridFS storage backend (legacy / fallback).

Used when Cloudinary credentials are not configured and as the source for
GridFS → Cloudinary migration.  New uploads should prefer Cloudinary.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import UploadFile
from gridfs import AsyncGridFSBucket
from gridfs.errors import GridFSError
from pymongo.errors import PyMongoError

from backend.storage.base import StorageService, StoredFile

logger = logging.getLogger(__name__)

UPLOAD_CHUNK_SIZE = 1024 * 1024  # 1 MB


class GridFSService(StorageService):
    def __init__(self, bucket: AsyncGridFSBucket) -> None:
        self._bucket = bucket

    async def upload(
        self,
        upload: UploadFile,
        *,
        folder: str,
        public_id: str | None = None,
        resource_type: str = "auto",
    ) -> StoredFile:
        content_type = (upload.content_type or "application/octet-stream").lower()
        if not content_type.startswith("image/"):
            from fastapi import HTTPException, status
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail=f"{upload.filename or 'Uploaded file'} is not an image",
            )
        filename = Path(upload.filename or "file").name
        # Metadata stored in GridFS file document
        metadata: dict[str, Any] = {
            "content_type": content_type,
            "folder": folder,
        }
        grid_file = self._bucket.open_upload_stream(filename, metadata=metadata)
        total_size = 0
        try:
            while chunk := await upload.read(UPLOAD_CHUNK_SIZE):
                await grid_file.write(chunk)
                total_size += len(chunk)
            await grid_file.close()
        except (GridFSError, PyMongoError, OSError):
            await grid_file.abort()
            raise

        return StoredFile(
            storage_id=str(grid_file._id),
            original_filename=filename,
            content_type=content_type,
            size=total_size,
            extra={"gridfs": True},
        )

    async def delete(self, storage_id: str, resource_type: str = "auto") -> None:
        from bson import ObjectId
        try:
            await self._bucket.delete(ObjectId(storage_id))
        except Exception as exc:
            logger.error("GridFS delete failed: %s", exc)

    async def get_download_url(
        self,
        storage_id: str,
        *,
        expires_in: int = 300,
        resource_type: str = "auto",
    ) -> str:
        # GridFS serves through the backend directly; return the backend URL.
        return f"/api/attachments/{storage_id}/download"
