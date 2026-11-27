from __future__ import annotations

from typing import Any

from backend.jobs.dataset_sync import run_dataset_monitor
from backend.legal_sources import run_gazette_monitor, run_indiacode_monitor


async def run_source_check(database: Any, source: str) -> dict[str, Any]:
    if source == "egazette":
        return await run_gazette_monitor(database)
    if source == "indiacode":
        return await run_indiacode_monitor(database)
    if source == "dataset":
        return await run_dataset_monitor(database)
    raise ValueError(f"Unknown legal-data source: {source}")
