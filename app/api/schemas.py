from __future__ import annotations

from datetime import date
from typing import Any, Dict, Optional

from pydantic import BaseModel, Field


class ReconcileRequest(BaseModel):
    period_start: date = Field(..., description="Inclusive start date for the reconciliation window (UTC).")
    period_end: date = Field(..., description="Inclusive end date for the reconciliation window (UTC).")
    seed: int = Field(42, description="Deterministic seed for synthetic data generation.")


class ReconcileResponse(BaseModel):
    run_id: str
    synthetic_run_id: str
    period_start: date
    period_end: date
    status: str
    summary: Dict[str, Any]


class ReconciliationResultsResponse(BaseModel):
    synthetic_run_id: str
    period_start: date
    period_end: date
    status: str
    summary: Dict[str, Any]
    mismatch_summary: Dict[str, Any]
    mismatch_groups: list[Dict[str, Any]]

