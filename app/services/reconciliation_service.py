from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from app.core.config import settings
from app.core.matching import reconcile_strict_window
from app.db.mongo import (
    get_reconciliation_results_collection,
    get_reconciliation_runs_collection,
    get_settlements_collection,
    get_transactions_collection,
)

from app.services.classification_service import classify_mismatches


async def run_strict_window_reconciliation(
    *,
    synthetic_run_id: str,
    period_start: datetime,
    period_end: datetime,
) -> Dict[str, Any]:
    """
    Compute strict-window reconciliation evidence:
    - Transactions/settlements are filtered strictly to the provided month window.
    - Uses reference_transaction_id to match bank settlement lines to platform transactions.
    - Persists strict evidence into `reconciliation_results`.
    """

    tx_col = get_transactions_collection()
    stl_col = get_settlements_collection()

    # Inclusive bounds; docs have timezone-aware datetimes.
    tx_filter = {
        "synthetic_run_id": synthetic_run_id,
        "transaction_date": {"$gte": period_start, "$lte": period_end},
    }
    stl_filter = {
        "synthetic_run_id": synthetic_run_id,
        "settlement_date": {"$gte": period_start, "$lte": period_end},
    }

    # Keep projections tight to reduce payload and speed up serverless queries.
    tx_projection = {
        "_id": 0,
        "transaction_id": 1,
        "transaction_date": 1,
        "customer_id": 1,
        "currency": 1,
        "principal_minor": 1,
        "net_minor": 1,
        "event_type": 1,
        "original_transaction_id": 1,
        "idempotency_key": 1,
        "metadata": 1,
    }
    stl_projection = {
        "_id": 0,
        "settlement_line_id": 1,
        "settlement_date": 1,
        "customer_id": 1,
        "currency": 1,
        "gross_minor": 1,
        "net_minor": 1,
        "fee_minor": 1,
        "tax_minor": 1,
        "reference_transaction_id": 1,
        "batch_id": 1,
        "metadata": 1,
    }

    transactions: List[Dict[str, Any]] = list(await tx_col.find(tx_filter, tx_projection).to_list(length=10000))
    settlements: List[Dict[str, Any]] = list(await stl_col.find(stl_filter, stl_projection).to_list(length=10000))

    strict = reconcile_strict_window(
        transactions=transactions,
        settlements=settlements,
        amount_tolerance_minor_units=settings.amount_tolerance_minor_units,
    )

    # Persist strict evidence. Keep it under `strict_window` so later steps can add categories/explanations.
    results_col = get_reconciliation_results_collection()
    await results_col.update_one(
        {"synthetic_run_id": synthetic_run_id},
        {
            "$set": {
                "period_start": period_start,
                "period_end": period_end,
                "status": "strict_completed",
                "summary": {
                    "platform_total_minor": strict["platform_total_minor"],
                    "bank_total_minor": strict["bank_total_minor"],
                    "strict_delta_minor": strict["strict_delta_minor"],
                    "matched_bank_total_minor": strict["matched_bank_total_minor"],
                    "unmatched_bank_total_minor": strict["unmatched_bank_total_minor"],
                    "unmatched_platform_total_minor": strict["unmatched_platform_total_minor"],
                },
                "strict_window": {
                    "matched_settlement_lines": strict["matched_settlement_lines"],
                    "unmatched_settlement_lines": strict["unmatched_settlement_lines"],
                    "unmatched_transactions": strict["unmatched_transactions"],
                    "duplicate_candidates": strict["duplicate_candidates"],
                    "refund_original_checks": strict["refund_original_checks"],
                },
            }
        },
        upsert=False,
    )

    return strict


async def run_classification_and_explanations(
    *,
    synthetic_run_id: str,
    period_start: datetime,
    period_end: datetime,
) -> Dict[str, Any]:
    """
    Read strict-window evidence from MongoDB, classify mismatches, build explanations,
    and persist them under `mismatch_groups` + `mismatch_summary`.
    """

    results_col = get_reconciliation_results_collection()
    results_doc = await results_col.find_one({"synthetic_run_id": synthetic_run_id})
    if not results_doc:
        raise RuntimeError(f"Missing reconciliation_results doc for synthetic_run_id={synthetic_run_id}")

    strict_window = results_doc.get("strict_window") or {}

    # For delayed settlement explanations, we query settlements outside the strict window.
    stl_col = get_settlements_collection()
    unmatched_transactions = strict_window.get("unmatched_transactions") or []
    unmatched_tx_ids = [utx.get("transaction_id") for utx in unmatched_transactions if utx.get("transaction_id")]

    explanation_end = period_end + timedelta(days=45)
    if not unmatched_tx_ids:
        out_of_window_settlements: List[Dict[str, Any]] = []
    else:
        out_of_window_settlements = list(
            await stl_col.find(
                {
                    "synthetic_run_id": synthetic_run_id,
                    "settlement_date": {"$gt": period_end, "$lte": explanation_end},
                    "reference_transaction_id": {"$in": unmatched_tx_ids},
                },
                {
                    "_id": 0,
                    "settlement_line_id": 1,
                    "settlement_date": 1,
                    "net_minor": 1,
                    "reference_transaction_id": 1,
                },
            ).to_list(length=10000)
        )

    # Not needed for current delayed-settlement explanation logic, but kept for API symmetry.
    out_of_window_transactions_by_id: Dict[str, Dict[str, Any]] = {}

    classified = await classify_mismatches(
        synthetic_run_id=synthetic_run_id,
        period_start=period_start,
        period_end=period_end,
        strict_window=strict_window,
        out_of_window_settlements=out_of_window_settlements,
        out_of_window_transactions_by_id=out_of_window_transactions_by_id,
    )

    await results_col.update_one(
        {"synthetic_run_id": synthetic_run_id},
        {
            "$set": {
                "status": "classified_completed",
                "mismatch_groups": classified.get("mismatch_groups", []),
                "mismatch_summary": classified.get("mismatch_summary", {}),
            }
        },
    )

    return classified

