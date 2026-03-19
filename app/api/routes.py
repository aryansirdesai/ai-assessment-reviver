from __future__ import annotations

from datetime import datetime, time, timezone
from typing import Any, Dict
from uuid import uuid4

from fastapi import APIRouter, HTTPException

from app.api.schemas import ReconcileRequest, ReconcileResponse, ReconciliationResultsResponse
from app.db.mongo import get_reconciliation_results_collection
from app.services.classification_service import classify_mismatches  # noqa: F401
from app.services.reconciliation_service import (
    run_classification_and_explanations,
    run_strict_window_reconciliation,
)
from app.services.synthetic_data_generator import SyntheticDataGenerator, SyntheticGenerateParams

router = APIRouter(prefix="/api", tags=["reconciliation"])


def _to_utc_bounds(period_start: Any, period_end: Any) -> tuple[datetime, datetime]:
    start_dt = datetime.combine(period_start, time.min, tzinfo=timezone.utc)
    # Ensure inclusivity for $lte queries.
    end_dt = datetime.combine(period_end, time(23, 59, 59), tzinfo=timezone.utc)
    return start_dt, end_dt


@router.post("/reconcile", response_model=ReconcileResponse)
async def post_reconcile(payload: ReconcileRequest) -> ReconcileResponse:
    period_start_dt, period_end_dt = _to_utc_bounds(payload.period_start, payload.period_end)

    synthetic_run_id = f"synthetic_{uuid4().hex}"
    params = SyntheticGenerateParams(
        period_start=period_start_dt,
        period_end=period_end_dt,
        seed=payload.seed,
        synthetic_run_id=synthetic_run_id,
        persist_to_mongo=True,
    )

    # 1) Generate synthetic data and create placeholder result docs.
    try:
        generator = SyntheticDataGenerator()
        gen_data = await generator.generate_and_persist(params)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Data generation failed: {e}")

    # 2) Strict window reconciliation (creates strict_window evidence + summary).
    try:
        await run_strict_window_reconciliation(
            synthetic_run_id=synthetic_run_id,
            period_start=period_start_dt,
            period_end=period_end_dt,
        )
        # 3) Classification + explanations (updates mismatch groups + mismatch summary).
        await run_classification_and_explanations(
            synthetic_run_id=synthetic_run_id,
            period_start=period_start_dt,
            period_end=period_end_dt,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Reconciliation failed: {e}")

    run_id = str(gen_data.get("reconciliation_run_db_id"))

    # 4) Return the persisted summary.
    results_col = get_reconciliation_results_collection()
    results_doc = await results_col.find_one(
        {"reconciliation_run_id": run_id},
        {"_id": 0},
    )
    if not results_doc:
        raise HTTPException(status_code=500, detail="Reconciliation results not found after processing.")

    return ReconcileResponse(
        run_id=run_id,
        synthetic_run_id=synthetic_run_id,
        period_start=payload.period_start,
        period_end=payload.period_end,
        status=str(results_doc.get("status") or "completed"),
        summary=results_doc.get("summary") or {},
    )


@router.get("/reconcile/{run_id}", response_model=ReconciliationResultsResponse)
async def get_reconcile(run_id: str) -> ReconciliationResultsResponse:
    results_col = get_reconciliation_results_collection()
    doc = await results_col.find_one({"reconciliation_run_id": run_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Reconciliation run not found.")

    return ReconciliationResultsResponse(
        synthetic_run_id=doc.get("synthetic_run_id"),
        period_start=doc.get("period_start").date() if isinstance(doc.get("period_start"), datetime) else doc.get("period_start"),
        period_end=doc.get("period_end").date() if isinstance(doc.get("period_end"), datetime) else doc.get("period_end"),
        status=str(doc.get("status") or "unknown"),
        summary=doc.get("summary") or {},
        mismatch_summary=doc.get("mismatch_summary") or {},
        mismatch_groups=doc.get("mismatch_groups") or [],
    )

