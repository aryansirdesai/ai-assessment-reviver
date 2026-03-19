from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple


def reconcile_strict_window(
    *,
    transactions: List[Dict[str, Any]],
    settlements: List[Dict[str, Any]],
    amount_tolerance_minor_units: int,
) -> Dict[str, Any]:
    """
    Strict-window reconciliation:
    - Inputs must already be filtered to the target period by the caller.
    - Match settlements to transactions strictly by reference_transaction_id when available.
    - If a settlement can't find its referenced transaction in-window, it's unmatched.
    - Include amount deltas for matched pairs to enable rounding mismatch detection later.
    """

    platform_total_minor = sum(int(tx.get("net_minor", 0)) for tx in transactions)
    bank_total_minor = sum(int(stl.get("net_minor", 0)) for stl in settlements)

    tx_by_id: Dict[str, Dict[str, Any]] = {}
    for tx in transactions:
        tx_id = tx.get("transaction_id")
        if not tx_id:
            continue
        # If duplicates share a transaction_id (shouldn't happen), keep the first to stay deterministic.
        tx_by_id.setdefault(tx_id, tx)

    matched_settlement_lines: List[Dict[str, Any]] = []
    unmatched_settlement_lines: List[Dict[str, Any]] = []
    matched_transaction_ids: Set[str] = set()

    for stl in settlements:
        ref_tx_id = stl.get("reference_transaction_id")
        if ref_tx_id and ref_tx_id in tx_by_id:
            tx = tx_by_id[ref_tx_id]
            tx_net = int(tx.get("net_minor", 0))
            stl_net = int(stl.get("net_minor", 0))
            delta = stl_net - tx_net
            matched_transaction_ids.add(ref_tx_id)
            matched_settlement_lines.append(
                {
                    "settlement_line_id": stl.get("settlement_line_id"),
                    "settlement_net_minor": stl_net,
                    "transaction_id": ref_tx_id,
                    "transaction_net_minor": tx_net,
                    "amount_delta_minor": delta,
                    "amount_delta_abs_minor": abs(delta),
                    "amount_within_tolerance": abs(delta) <= amount_tolerance_minor_units,
                    "match_method": "reference_transaction_id",
                    "customer_id": stl.get("customer_id") or tx.get("customer_id"),
                    "settlement_date": stl.get("settlement_date"),
                    "transaction_date": tx.get("transaction_date"),
                    "batch_id": stl.get("batch_id"),
                    "metadata": {
                        "injected_anomaly": stl.get("metadata", {}).get("injected_anomaly")
                        or tx.get("metadata", {}).get("injected_anomaly"),
                        "rounding_delta_minor": stl.get("metadata", {}).get("rounding_delta_minor"),
                    },
                }
            )
        else:
            unmatched_settlement_lines.append(
                {
                    "settlement_line_id": stl.get("settlement_line_id"),
                    "settlement_net_minor": int(stl.get("net_minor", 0)),
                    "reference_transaction_id": ref_tx_id,
                    "settlement_date": stl.get("settlement_date"),
                    "batch_id": stl.get("batch_id"),
                }
            )

    unmatched_transactions: List[Dict[str, Any]] = []
    tx_ids_in_window: Set[str] = set(tx_by_id.keys())
    for tx_id in tx_ids_in_window:
        if tx_id not in matched_transaction_ids:
            tx = tx_by_id[tx_id]
            unmatched_transactions.append(
                {
                    "transaction_id": tx_id,
                    "transaction_net_minor": int(tx.get("net_minor", 0)),
                    "event_type": tx.get("event_type"),
                    "transaction_date": tx.get("transaction_date"),
                    "customer_id": tx.get("customer_id"),
                    "idempotency_key": tx.get("idempotency_key"),
                    "original_transaction_id": tx.get("original_transaction_id"),
                    "metadata": tx.get("metadata", {}),
                }
            )

    # Refund orphan checks: can a refund's original_transaction_id be found in the same strict window?
    tx_id_set = set(tx_by_id.keys())
    refund_original_checks: List[Dict[str, Any]] = []
    for tx in transactions:
        if tx.get("event_type") != "refund":
            continue
        refund_tx_id = tx.get("transaction_id")
        original_id = tx.get("original_transaction_id")
        original_exists = bool(original_id and original_id in tx_id_set)
        refund_original_checks.append(
            {
                "refund_transaction_id": refund_tx_id,
                "original_transaction_id": original_id,
                "original_exists_in_window": original_exists,
                "refund_net_minor": int(tx.get("net_minor", 0)),
                "refund_transaction_date": tx.get("transaction_date"),
                "refund_injected_anomaly": tx.get("metadata", {}).get("injected_anomaly"),
            }
        )

    # Duplicate candidate evidence: identify unmatched transactions that share an idempotency key.
    idem_to_tx_ids: Dict[str, List[str]] = {}
    for tx in transactions:
        idem = tx.get("idempotency_key")
        tx_id = tx.get("transaction_id")
        if not idem or not tx_id:
            continue
        idem_to_tx_ids.setdefault(idem, []).append(tx_id)

    duplicate_candidates: List[Dict[str, Any]] = []
    for utx in unmatched_transactions:
        idem = utx.get("idempotency_key")
        tx_list = idem_to_tx_ids.get(idem, [])
        if idem and len(tx_list) > 1:
            duplicate_candidates.append(
                {
                    "idempotency_key": idem,
                    "unmatched_transaction_id": utx.get("transaction_id"),
                    "all_transaction_ids_for_key": tx_list,
                }
            )

    matched_bank_total_minor = sum(int(m.get("settlement_net_minor", 0)) for m in matched_settlement_lines)
    unmatched_bank_total_minor = bank_total_minor - matched_bank_total_minor
    unmatched_platform_total_minor = sum(int(utx.get("transaction_net_minor", 0)) for utx in unmatched_transactions)

    return {
        "platform_total_minor": platform_total_minor,
        "bank_total_minor": bank_total_minor,
        "strict_delta_minor": bank_total_minor - platform_total_minor,
        "matched_bank_total_minor": matched_bank_total_minor,
        "unmatched_bank_total_minor": unmatched_bank_total_minor,
        "unmatched_platform_total_minor": unmatched_platform_total_minor,
        "matched_settlement_lines": matched_settlement_lines,
        "unmatched_settlement_lines": unmatched_settlement_lines,
        "unmatched_transactions": unmatched_transactions,
        "duplicate_candidates": duplicate_candidates,
        "refund_original_checks": refund_original_checks,
    }

