from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone

from backend.jobs.common import open_legal_database
from backend.legal_data import activate_due_law_versions


async def reconcile(database) -> dict:
    run = {
        "source_name": "legal-data-reconciliation",
        "region": "all",
        "started_at": datetime.now(timezone.utc),
        "status": "running",
        "records_scanned": 0,
        "changes_detected": 0,
        "records_updated": 0,
        "errors": [],
    }
    result = await database.legal_update_runs.insert_one(run)
    try:
        activated = await activate_due_law_versions(database)
        acts = await database.laws.count_documents({})
        sections = await database.law_sections.count_documents({})
        pending = await database.legal_update_candidates.count_documents({"review_status": {"$in": ["pending", "manual_review"]}})
        missing_source = await database.laws.count_documents({"$or": [{"source_url": {"$exists": False}}, {"source_url": ""}]})
        empty_text = await database.law_sections.count_documents({"$or": [{"original_text": {"$exists": False}}, {"original_text": ""}]})
        laws = await database.laws.find({}, {"act_id": 1, "section_count": 1}).to_list(length=100_000)
        section_counts_by_act = {
            item["_id"]: item["count"]
            for item in await database.law_sections.aggregate([
                {"$group": {"_id": "$act_id", "count": {"$sum": 1}}},
            ]).to_list(length=100_000)
        }
        repaired_section_counts = 0
        for law in laws:
            actual_sections = section_counts_by_act.get(law["act_id"], 0)
            if law.get("section_count", 0) != actual_sections:
                await database.laws.update_one({"act_id": law["act_id"]}, {"$set": {"section_count": actual_sections}})
                repaired_section_counts += 1
        coverage: list[dict] = []
        states = await database.laws.distinct("jurisdiction")
        for state_name in states:
            if not state_name:
                continue
            act_count = await database.laws.count_documents({"jurisdiction": state_name})
            latest_import = await database.laws.find({"jurisdiction": state_name}).sort("last_imported_at", -1).limit(1).to_list(length=1)
            verified = await database.laws.find({"jurisdiction": state_name, "last_verified_at": {"$ne": None}}).sort("last_verified_at", -1).limit(1).to_list(length=1)
            unverified = await database.laws.count_documents({"jurisdiction": state_name, "last_verified_at": None})
            coverage.append({"region": state_name, "acts": act_count, "latest_snapshot_imported_at": latest_import[0].get("last_imported_at") if latest_import else None, "last_official_review_at": verified[0].get("last_verified_at") if verified else None, "acts_without_official_review": unverified})
        report = {
            "acts": acts,
            "sections": sections,
            "pending_candidates": pending,
            "acts_without_direct_source_url": missing_source,
            "sections_without_text": empty_text,
            "law_section_counts_repaired": repaired_section_counts,
            "versions_activated": activated["activated"],
            "versions_marked_for_review": activated["manual_review"],
            "coverage_by_region": coverage,
            "checked_at": datetime.now(timezone.utc),
        }
        await database.legal_data_meta.update_one(
            {"key": "reconciliation"},
            {"$set": {"key": "reconciliation", "last_report": report, "completed_at": report["checked_at"]}},
            upsert=True,
        )
        run.update({"status": "succeeded", "completed_at": report["checked_at"], "records_scanned": acts + sections, "records_updated": activated["activated"], "report": report})
    except Exception as error:
        run.update({"status": "failed", "completed_at": datetime.now(timezone.utc), "errors": [f"{type(error).__name__}: {str(error)[:500]}"]})
        logging.getLogger(__name__).exception("Legal data reconciliation failed")
    await database.legal_update_runs.update_one({"_id": result.inserted_id}, {"$set": run})
    return run


async def _run() -> int:
    client, database = await open_legal_database()
    try:
        result = await reconcile(database)
        print(json.dumps(result, indent=2, default=str, ensure_ascii=False))
        return 0 if result.get("status") == "succeeded" else 1
    finally:
        await client.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(asyncio.run(_run()))


if __name__ == "__main__":
    main()
