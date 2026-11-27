from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import httpx

from backend.jobs.common import open_legal_database
from backend.legal_import import UPSTREAM_INDEX_URL, fetch_latest_manifest, run_import


async def run_dataset_monitor(database) -> dict:
    run = {
        "source_name": "open-india-law",
        "region": "all",
        "started_at": datetime.now(timezone.utc),
        "status": "running",
        "records_scanned": 0,
        "changes_detected": 0,
        "records_updated": 0,
        "errors": [],
        "source_version": UPSTREAM_INDEX_URL,
    }
    result = await database.legal_update_runs.insert_one(run)
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=15.0), follow_redirects=True, headers={"User-Agent": "LegalSmart-DatasetMonitor/1.0"}) as client:
            manifest, raw = await fetch_latest_manifest(client)
        latest_version = manifest["version"]
        manifest_hash = __import__("hashlib").sha256(raw).hexdigest()
        meta = await database.legal_data_meta.find_one({"key": "dataset"}) or {}
        active_version = meta.get("version")
        compared_version = meta.get("compared_version")
        run["latest_version"] = latest_version
        run["manifest_sha256"] = manifest_hash
        if not active_version:
            run["status"] = "baseline_required"
            run["message"] = "Complete the initial dataset import before running snapshot comparisons."
            run["completed_at"] = datetime.now(timezone.utc)
            await database.legal_data_meta.update_one(
                {"key": "dataset"},
                {"$set": {"latest_checked_version": latest_version, "latest_checked_at": run["completed_at"], "latest_manifest_sha256": manifest_hash}, "$setOnInsert": {"key": "dataset"}},
                upsert=True,
            )
        elif latest_version == active_version and meta.get("manifest_sha256") != manifest_hash:
            run["status"] = "manual_review"
            run["message"] = "The upstream manifest changed without a new immutable dataset version. No data was imported."
            run["completed_at"] = datetime.now(timezone.utc)
        elif latest_version == active_version and compared_version in {None, latest_version}:
            run["status"] = "succeeded"
            run["message"] = "The published snapshot matches the active imported version."
            run["completed_at"] = datetime.now(timezone.utc)
            await database.legal_data_meta.update_one(
                {"key": "dataset"},
                {"$set": {"latest_checked_version": latest_version, "latest_checked_at": run["completed_at"], "latest_manifest_sha256": manifest_hash, "compared_version": latest_version}},
            )
        elif compared_version == latest_version:
            run["status"] = "succeeded"
            run["message"] = "This published version was already compared with the active snapshot."
            run["completed_at"] = datetime.now(timezone.utc)
        else:
            args = argparse.Namespace(
                collection="both",
                file=None,
                limit_records=None,
                batch_size=1000,
                cache_dir=str(Path(__file__).resolve().parents[1] / "data" / "open-india-law"),
                report_dir=str(Path(__file__).resolve().parents[1] / "reports"),
                resume_run_id=None,
                apply=False,
                dry_run=False,
                propose_updates=True,
            )
            report = await run_import(args)
            run["status"] = "partial" if report.get("partial") else "succeeded"
            run["records_scanned"] = report["records_scanned"]
            run["changes_detected"] = report["candidates"]
            run["errors"] = report.get("errors", [])[:100]
            run["message"] = "Snapshot comparison completed; changes are pending administrator review." if run["status"] == "succeeded" else "Some snapshot records could not be processed. The comparison watermark was not advanced; retry after review."
            run["completed_at"] = datetime.now(timezone.utc)
        await database.legal_source_state.update_one(
            {"source_name": "open-india-law", "region": "all"},
            {"$set": {"source_name": "open-india-law", "region": "all", "status": run["status"], "last_successful_at": run.get("completed_at") if run["status"] == "succeeded" else meta.get("last_successful_at"), "active_version": active_version, "latest_version": latest_version, "compared_version": latest_version if run["status"] == "succeeded" else compared_version, "last_error": None if run["status"] == "succeeded" else run["message"]}},
            upsert=True,
        )
    except Exception as error:
        run["status"] = "failed"
        run["completed_at"] = datetime.now(timezone.utc)
        run["errors"].append(f"{type(error).__name__}: {str(error)[:500]}")
        await database.legal_source_state.update_one(
            {"source_name": "open-india-law", "region": "all"},
            {"$set": {"source_name": "open-india-law", "region": "all", "status": "failed", "last_attempt_at": run["completed_at"], "last_error": str(error)[:500]}},
            upsert=True,
        )
        logging.getLogger(__name__).exception("Open India Law dataset sync failed")
    await database.legal_update_runs.update_one({"_id": result.inserted_id}, {"$set": run})
    return run


async def _run() -> int:
    client, database = await open_legal_database()
    try:
        result = await run_dataset_monitor(database)
        print(json.dumps(result, indent=2, default=str, ensure_ascii=False))
        return 0 if result.get("status") == "succeeded" else 1
    finally:
        await client.close()


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    raise SystemExit(asyncio.run(_run()))


if __name__ == "__main__":
    main()
