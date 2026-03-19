from __future__ import annotations

import asyncio
from datetime import date
import sys
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKSPACE_ROOT))

from app.api.routes import get_reconcile, post_reconcile
from app.api.schemas import ReconcileRequest


async def main() -> None:
    payload = ReconcileRequest(period_start=date(2026, 3, 1), period_end=date(2026, 3, 31), seed=123)
    resp = await post_reconcile(payload)
    resdoc = await get_reconcile(resp.run_id)

    print("run_id:", resp.run_id)
    print("status:", resdoc.status)
    print("mismatch_categories:", list(resdoc.mismatch_summary.keys()))
    print("mismatch_groups_len:", len(resdoc.mismatch_groups))


if __name__ == "__main__":
    asyncio.run(main())

