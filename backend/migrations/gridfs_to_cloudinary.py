"""GridFS → Cloudinary attachment migration utility.

Run this script after configuring Cloudinary credentials.  It is safe to
re-run; already-migrated attachments (those with a cloudinary_public_id) are
skipped automatically (idempotent).

Usage
-----
    # From the project root with the backend venv active:
    python -m backend.migrations.gridfs_to_cloudinary

Environment
-----------
Requires the same backend/.env as the application.  Both MONGODB_URI and
all three CLOUDINARY_* variables must be set.

What it does
------------
1. Scans the case_attachments GridFS bucket for all files.
2. For each file, checks whether the corresponding attachment metadata doc
   in db.attachments already has a cloudinary_public_id — if so, skips it.
3. Downloads the GridFS file into memory.
4. Uploads it to Cloudinary (authenticated delivery, in the configured folder).
5. Updates the attachment metadata doc with Cloudinary fields.
6. Reports final counts.

It does NOT delete GridFS files.  Run the cleanup command separately after
you have verified the migration.

Cleanup
-------
To delete migrated GridFS files after verification:
    python -m backend.migrations.gridfs_to_cloudinary --cleanup
"""
from __future__ import annotations

import asyncio
import io
import logging
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Bootstrap: load .env from backend directory before importing config
# ---------------------------------------------------------------------------
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

import cloudinary  # noqa: E402
import cloudinary.uploader  # noqa: E402
from bson import ObjectId  # noqa: E402
from pymongo import AsyncMongoClient  # noqa: E402

from backend import config  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
logger = logging.getLogger(__name__)

CHUNK_SIZE = 1024 * 1024  # 1 MB


async def _read_gridfs_file(grid_file: object) -> bytes:
    """Read a GridFS file completely into bytes."""
    chunks: list[bytes] = []
    while True:
        chunk = await grid_file.readchunk()  # type: ignore[attr-defined]
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


async def migrate(cleanup: bool = False) -> None:
    if not config.MONGODB_URI:
        logger.error("MONGODB_URI is not set.  Abort.")
        sys.exit(1)
    if not all(
        [
            config.CLOUDINARY_CLOUD_NAME,
            config.CLOUDINARY_API_KEY,
            config.CLOUDINARY_API_SECRET,
        ]
    ):
        logger.error(
            "Cloudinary credentials are not set.  "
            "Set CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET.  Abort."
        )
        sys.exit(1)

    cloudinary.config(
        cloud_name=config.CLOUDINARY_CLOUD_NAME,
        api_key=config.CLOUDINARY_API_KEY,
        api_secret=config.CLOUDINARY_API_SECRET,
        secure=config.CLOUDINARY_SECURE,
    )

    client = AsyncMongoClient(config.MONGODB_URI, tz_aware=True)
    try:
        await client.admin.command("ping")
        logger.info("MongoDB connected.")
    except Exception as exc:
        logger.error("MongoDB connection failed: %s", exc)
        sys.exit(1)

    db = client[config.MONGODB_DATABASE]

    from gridfs import AsyncGridFSBucket

    bucket = AsyncGridFSBucket(db, bucket_name="case_attachments")

    migrated = 0
    skipped = 0
    failed = 0
    to_cleanup: list[ObjectId] = []

    logger.info("Scanning GridFS bucket …")
    grid_files = await bucket.find({}).to_list(length=None)
    total = len(grid_files)
    logger.info("Found %d GridFS file(s).", total)

    for idx, grid_file in enumerate(grid_files, start=1):
        file_id: ObjectId = grid_file._id
        filename: str = grid_file.filename or "file"
        metadata: dict = grid_file.metadata or {}
        content_type: str = metadata.get("content_type", "application/octet-stream")
        case_id: ObjectId | None = metadata.get("case_id")
        user_id: ObjectId | None = metadata.get("user_id")

        logger.info(
            "[%d/%d] Processing GridFS file: id=%s filename=%s",
            idx, total, file_id, filename,
        )

        # Check whether already migrated
        existing = await db.attachments.find_one({"gridfs_id": str(file_id)})
        if existing and existing.get("cloudinary_public_id"):
            logger.info("  Already migrated — skip.")
            skipped += 1
            to_cleanup.append(file_id)
            continue

        # Read file content
        try:
            stream = await bucket.open_download_stream(file_id)
            raw = await _read_gridfs_file(stream)
        except Exception as exc:
            logger.error("  Read failed: %s", exc)
            failed += 1
            continue

        # Upload to Cloudinary
        folder = f"{config.CLOUDINARY_FOLDER}/cases/{case_id or 'unknown'}"
        try:
            cld_resource_type = "image" if content_type.startswith("image/") else "raw"
            result = cloudinary.uploader.upload(
                io.BytesIO(raw),
                folder=folder,
                resource_type=cld_resource_type,
                type="authenticated",
                overwrite=False,
            )
            cld_public_id: str = result["public_id"]
        except Exception as exc:
            logger.error("  Cloudinary upload failed: %s", exc)
            failed += 1
            continue

        # Upsert attachment metadata doc
        attachment_doc = {
            "gridfs_id": str(file_id),
            "cloudinary_public_id": cld_public_id,
            "cloudinary_resource_type": cld_resource_type,
            "original_filename": filename,
            "content_type": content_type,
            "size": grid_file.length,
            "case_id": case_id,
            "user_id": user_id,
            "migrated": True,
        }
        await db.attachments.update_one(
            {"gridfs_id": str(file_id)},
            {"$set": attachment_doc},
            upsert=True,
        )
        logger.info("  Migrated → Cloudinary public_id=%s", cld_public_id)
        migrated += 1
        to_cleanup.append(file_id)

    logger.info(
        "Migration complete.  migrated=%d  skipped=%d  failed=%d",
        migrated, skipped, failed,
    )

    if cleanup and to_cleanup:
        logger.info(
            "Cleanup requested.  Deleting %d GridFS files …", len(to_cleanup)
        )
        deleted = 0
        for file_id in to_cleanup:
            try:
                await bucket.delete(file_id)
                deleted += 1
            except Exception as exc:
                logger.warning("  GridFS delete failed for %s: %s", file_id, exc)
        logger.info("Cleanup done.  deleted=%d", deleted)
    elif to_cleanup:
        logger.info(
            "GridFS files NOT deleted.  Re-run with --cleanup to remove them "
            "after you have verified the migration."
        )

    await client.close()


async def mongodb_atlas_migrate(
    source_uri: str,
    dest_uri: str,
    database_name: str,
) -> None:
    """Migrate a local MongoDB database to MongoDB Atlas.

    Copies every document in every collection from source to destination.
    Preserves document _id values.  Safe to re-run (uses upsert).

    Usage
    -----
    Set SOURCE_MONGODB_URI and DEST_MONGODB_URI in your shell, then:
        python -m backend.migrations.gridfs_to_cloudinary --atlas-migrate
    """
    logger.info("Atlas migration: %s → %s / %s", source_uri, dest_uri, database_name)
    source_client = AsyncMongoClient(source_uri, tz_aware=True)
    dest_client = AsyncMongoClient(dest_uri, tz_aware=True)

    try:
        source_db = source_client[database_name]
        dest_db = dest_client[database_name]

        collections = await source_db.list_collection_names()
        logger.info("Collections: %s", collections)

        for col_name in collections:
            source_col = source_db[col_name]
            dest_col = dest_db[col_name]

            docs = await source_col.find({}).to_list(length=None)
            if not docs:
                logger.info("  %s: empty, skip.", col_name)
                continue

            imported = 0
            for doc in docs:
                await dest_col.update_one(
                    {"_id": doc["_id"]},
                    {"$setOnInsert": doc},
                    upsert=True,
                )
                imported += 1

            # Verify
            source_count = await source_col.count_documents({})
            dest_count = await dest_col.count_documents({})
            logger.info(
                "  %s: source=%d  dest=%d  imported=%d",
                col_name, source_count, dest_count, imported,
            )

        logger.info("Atlas migration complete.")
    finally:
        await source_client.close()
        await dest_client.close()


if __name__ == "__main__":
    cleanup_flag = "--cleanup" in sys.argv
    atlas_flag = "--atlas-migrate" in sys.argv

    if atlas_flag:
        import os
        source = os.getenv("SOURCE_MONGODB_URI", "")
        dest = os.getenv("DEST_MONGODB_URI", "")
        db_name = os.getenv("MONGODB_DATABASE", "LegalCases")
        if not source or not dest:
            logger.error(
                "Set SOURCE_MONGODB_URI and DEST_MONGODB_URI environment variables."
            )
            sys.exit(1)
        asyncio.run(mongodb_atlas_migrate(source, dest, db_name))
    else:
        asyncio.run(migrate(cleanup=cleanup_flag))
