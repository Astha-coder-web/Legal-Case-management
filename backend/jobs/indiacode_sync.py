from __future__ import annotations

import asyncio
import json
import logging

from backend.jobs.common import open_legal_database
from backend.legal_sources import run_indiacode_monitor


async def _run() -> int:
    client, database = await open_legal_database()
    try:
        result = await run_indiacode_monitor(database)
        print(json.dumps(result, indent=2, default=str, ensure_ascii=False))
        return 0 if result.get("status") == "succeeded" else 1
    finally:
        await client.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(asyncio.run(_run()))


if __name__ == "__main__":
    main()
