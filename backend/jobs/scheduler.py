from __future__ import annotations

import asyncio
import logging
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from backend.jobs.common import open_legal_database
from backend.jobs.dataset_sync import run_dataset_monitor
from backend.jobs.indiacode_sync import run_indiacode_monitor
from backend.jobs.gazette_monitor import run_gazette_monitor
from backend.jobs.legal_data_reconciliation import reconcile


async def _serve() -> None:
    client, database = await open_legal_database()
    scheduler = AsyncIOScheduler(timezone=ZoneInfo("Asia/Kolkata"))
    scheduler.add_job(run_gazette_monitor, "cron", hour=2, minute=15, args=[database], id="daily-egazette-monitor", replace_existing=True, coalesce=True, max_instances=1)
    scheduler.add_job(run_indiacode_monitor, "cron", day_of_week="sat", hour=3, minute=15, args=[database], id="weekly-indiacode-monitor", replace_existing=True, coalesce=True, max_instances=1)
    scheduler.add_job(run_dataset_monitor, "cron", day_of_week="mon", hour=4, minute=15, args=[database], id="weekly-dataset-monitor", replace_existing=True, coalesce=True, max_instances=1)
    scheduler.add_job(reconcile, "cron", day=1, hour=5, minute=15, args=[database], id="monthly-legal-data-reconciliation", replace_existing=True, coalesce=True, max_instances=1)
    scheduler.start()
    logging.getLogger(__name__).info("Legal-data scheduler started in Asia/Kolkata")
    try:
        await asyncio.Event().wait()
    finally:
        scheduler.shutdown(wait=False)
        await client.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_serve())


if __name__ == "__main__":
    main()
