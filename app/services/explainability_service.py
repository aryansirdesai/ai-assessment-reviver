from __future__ import annotations

from typing import Any, Dict, List


def build_explanation(group: Dict[str, Any]) -> str:
    category = group.get("category")
    evidence = group.get("evidence", {}) or {}

    if category == "DELAYED_SETTLEMENT":
        tx_id = evidence.get("transaction_id")
        tx_date = evidence.get("transaction_date")
        stl_id = evidence.get("settlement_line_id")
        stl_date = evidence.get("settlement_date")
        return (
            f"Payment/refund transaction `{tx_id}` was recorded on `{tx_date}`, "
            f"but the bank settlement posts as statement line `{stl_id}` on `{stl_date}` "
            f"(outside the reconciliation window)."
        )

    if category == "ROUNDING_MISMATCH":
        tx_id = evidence.get("transaction_id")
        stl_id = evidence.get("settlement_line_id")
        delta = evidence.get("amount_delta_minor")
        tol = evidence.get("tolerance_minor_units")
        return (
            f"Matched settlement `{stl_id}` references transaction `{tx_id}`, "
            f"but the net amounts differ by `{delta}` minor units. "
            f"This delta is within the configured tolerance (<= `{tol}`), consistent with per-line vs batch rounding."
        )

    if category == "DUPLICATE_DETECTED":
        idem = evidence.get("idempotency_key")
        dup_ids = evidence.get("unmatched_transaction_ids", [])
        matched_id = evidence.get("matched_transaction_id")
        return (
            f"Duplicate entries detected for idempotency key `{idem}`: "
            f"bank settlement matched transaction `{matched_id}`, but additional platform transaction(s) "
            f"`{', '.join(dup_ids)}` remain unmatched within the window (likely webhook retry / dedupe failure)."
        )

    if category == "ORPHAN_REFUND":
        refund_id = evidence.get("refund_transaction_id")
        original_id = evidence.get("original_transaction_id")
        return (
            f"Refund transaction `{refund_id}` was recorded with reference to original transaction `{original_id}`, "
            f"but that original payment is not present in the reconciliation window. "
            f"This is consistent with ingestion/order delay or a correction arriving without the original."
        )

    # Fallback
    return f"Mismatch classified as `{category}`."

