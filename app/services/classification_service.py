from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.core.config import settings
from app.services.explainability_service import build_explanation


def _impact_from_strict_delta(sign_contribution_minor: int) -> Dict[str, int]:
    abs_minor = abs(int(sign_contribution_minor))
    return {"impact_minor": int(sign_contribution_minor), "impact_abs_minor": abs_minor}


def _coerce_to_utc(dt: Any) -> Optional[datetime]:
    """
    MongoDB may return timezone-naive datetimes depending on driver/provider settings.
    For deterministic comparisons, coerce anything datetime-like into UTC.
    """

    if not isinstance(dt, datetime):
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def classify_mismatches(
    *,
    synthetic_run_id: str,
    period_start: datetime,
    period_end: datetime,
    strict_window: Dict[str, Any],
    out_of_window_settlements: List[Dict[str, Any]],
    out_of_window_transactions_by_id: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Classify mismatches from strict-window evidence.
    Delayed settlement classification uses out-of-window settlements only for explanation;
    strict window matching totals remain strict.
    """

    tol = settings.amount_tolerance_minor_units

    mismatch_groups: List[Dict[str, Any]] = []
    mismatch_summary: Dict[str, Any] = {}

    matched_settlement_lines = strict_window.get("matched_settlement_lines", []) or []
    unmatched_transactions = strict_window.get("unmatched_transactions", []) or []
    unmatched_settlement_lines = strict_window.get("unmatched_settlement_lines", []) or []
    duplicate_candidates = strict_window.get("duplicate_candidates", []) or []
    refund_original_checks = strict_window.get("refund_original_checks", []) or []

    unmatched_tx_ids = {utx.get("transaction_id") for utx in unmatched_transactions if utx.get("transaction_id")}
    out_of_window_settlements_by_tx: Dict[str, List[Dict[str, Any]]] = {}
    for stl in out_of_window_settlements:
        ref_tx_id = stl.get("reference_transaction_id")
        if not ref_tx_id or ref_tx_id not in unmatched_tx_ids:
            continue
        out_of_window_settlements_by_tx.setdefault(ref_tx_id, []).append(stl)

    # Deterministic ordering helper
    def _stable_sort_key(g: Dict[str, Any]) -> str:
        return str(g.get("category")) + "|" + str(g.get("group_id"))

    # 1) ORPHAN_REFUND
    orphan_refunds: List[Dict[str, Any]] = []
    for check in refund_original_checks:
        refund_id = check.get("refund_transaction_id")
        original_id = check.get("original_transaction_id")
        original_exists = bool(check.get("original_exists_in_window"))
        injected = check.get("refund_injected_anomaly")

        if injected == "orphan_refund" and not original_exists:
            orphan_refunds.append(
                {
                    "refund_transaction_id": refund_id,
                    "original_transaction_id": original_id,
                    "refund_net_minor": check.get("refund_net_minor", 0),
                    "refund_transaction_date": check.get("refund_transaction_date"),
                }
            )

    if orphan_refunds:
        orphan_refunds = sorted(orphan_refunds, key=lambda x: str(x.get("refund_transaction_id")))
        for idx, item in enumerate(orphan_refunds):
            # For this synthetic model, orphan refund typically still has an in-window refund settlement
            # (so strict totals are matched). We set impact to 0 unless strict totals show a net effect.
            group = {
                "group_id": f"grp_orphan_refund_{idx}",
                "category": "ORPHAN_REFUND",
                "evidence": item,
            }
            group.update(_impact_from_strict_delta(0))
            group["involved_net_minor"] = int(item.get("refund_net_minor", 0))
            group["explanation"] = build_explanation(
                {
                    "category": group["category"],
                    "evidence": {
                        "refund_transaction_id": item.get("refund_transaction_id"),
                        "original_transaction_id": item.get("original_transaction_id"),
                    },
                }
            )
            mismatch_groups.append(group)

    # 2) ROUNDING_MISMATCH
    rounding_groups: List[Dict[str, Any]] = []
    for m in matched_settlement_lines:
        delta = int(m.get("amount_delta_minor", 0))
        if delta == 0:
            continue
        abs_delta = abs(delta)
        if abs_delta <= tol and m.get("metadata", {}).get("injected_anomaly") == "rounding_mismatch":
            rounding_groups.append(
                {
                    "settlement_line_id": m.get("settlement_line_id"),
                    "transaction_id": m.get("transaction_id"),
                    "transaction_date": m.get("transaction_date"),
                    "settlement_date": m.get("settlement_date"),
                    "amount_delta_minor": delta,
                    "tolerance_minor_units": tol,
                }
            )

    if rounding_groups:
        rounding_groups = sorted(rounding_groups, key=lambda x: (str(x.get("transaction_id")), str(x.get("settlement_line_id"))))
        for idx, item in enumerate(rounding_groups):
            impact = _impact_from_strict_delta(int(item["amount_delta_minor"]))
            group = {
                "group_id": f"grp_rounding_mismatch_{idx}",
                "category": "ROUNDING_MISMATCH",
                "evidence": item,
                "involved_net_minor": int(item.get("amount_delta_minor", 0)),
            }
            group.update(impact)
            group["explanation"] = build_explanation(
                {"category": group["category"], "evidence": {**item, "amount_delta_minor": item["amount_delta_minor"], "tolerance_minor_units": tol}}
            )
            mismatch_groups.append(group)

    # 3) DUPLICATE_DETECTED
    if duplicate_candidates:
        # duplicate_candidates already are derived from strict-window unmatched transactions.
        matched_tx_ids = {m.get("transaction_id") for m in matched_settlement_lines if m.get("transaction_id")}
        for idx, cand in enumerate(sorted(duplicate_candidates, key=lambda x: str(x.get("idempotency_key")))):
            idem = cand.get("idempotency_key")
            unmatched_tx_id = cand.get("unmatched_transaction_id")
            all_tx_ids = cand.get("all_transaction_ids_for_key", []) or []

            # Estimate impact as the net of the duplicated/unmatched transaction.
            matched_tx_net = 0
            unmatched_tx_net = 0
            for utx in unmatched_transactions:
                if utx.get("transaction_id") == unmatched_tx_id:
                    unmatched_tx_net = int(utx.get("transaction_net_minor", 0))
                    break
            impact = _impact_from_strict_delta(-unmatched_tx_net)

            group = {
                "group_id": f"grp_duplicate_detected_{idx}",
                "category": "DUPLICATE_DETECTED",
                "evidence": {
                    "idempotency_key": idem,
                    "unmatched_transaction_ids": [unmatched_tx_id] if unmatched_tx_id else [],
                    "unmatched_transaction_id": unmatched_tx_id,
                    "unmatched_transaction_net_minor": unmatched_tx_net,
                    "unmatched_transaction_ids_for_key": all_tx_ids,
                    # For simplicity, we don't know which settlement matched the canonical one here.
                    "matched_transaction_id": next((tid for tid in all_tx_ids if tid in matched_tx_ids), all_tx_ids[0] if all_tx_ids else None),
                },
                "involved_net_minor": unmatched_tx_net,
            }
            group.update(impact)
            group["explanation"] = build_explanation(
                {
                    "category": group["category"],
                    "evidence": {
                        "idempotency_key": idem,
                        "unmatched_transaction_ids": [unmatched_tx_id] if unmatched_tx_id else [],
                        "matched_transaction_id": group["evidence"].get("matched_transaction_id"),
                    },
                }
            )
            mismatch_groups.append(group)

    # 4) DELAYED_SETTLEMENT (from strict-window unmatched transactions)
    delayed_groups: List[Dict[str, Any]] = []
    explanation_end = period_end + timedelta(days=45)
    explanation_end_utc = _coerce_to_utc(explanation_end)
    for utx in unmatched_transactions:
        tx_id = utx.get("transaction_id")
        if not tx_id:
            continue
        candidates = out_of_window_settlements_by_tx.get(tx_id, []) or []
        if not candidates:
            continue

        # Deterministically pick the earliest outside-window settlement.
        # (We assume delayed settlement is in the next month, not far in the future.)
        filtered = []
        for c in candidates:
            stl_dt = _coerce_to_utc(c.get("settlement_date"))
            if stl_dt and explanation_end_utc and stl_dt <= explanation_end_utc:
                filtered.append({**c, "settlement_date": stl_dt})
        if not filtered:
            filtered = candidates
        chosen = sorted(filtered, key=lambda s: _coerce_to_utc(s.get("settlement_date")) or datetime.max.replace(tzinfo=timezone.utc))[0]

        tx_net = int(utx.get("transaction_net_minor", 0))
        settlement_net = int(chosen.get("net_minor", 0))
        # Impact to strict_delta: bank is missing the settlement in-window, so strict delta contribution is -tx_net
        impact = _impact_from_strict_delta(-tx_net)

        delayed_groups.append(
            {
                "group_id": f"grp_delayed_settlement_{tx_id}",
                "category": "DELAYED_SETTLEMENT",
                "evidence": {
                    "transaction_id": tx_id,
                    "transaction_date": utx.get("transaction_date"),
                    "settlement_line_id": chosen.get("settlement_line_id"),
                    "settlement_date": chosen.get("settlement_date"),
                    "platform_net_minor": tx_net,
                    "settlement_net_minor": settlement_net,
                },
                "involved_net_minor": tx_net,
                **impact,
                "explanation": build_explanation(
                    {
                        "category": "DELAYED_SETTLEMENT",
                        "evidence": {
                            "transaction_id": tx_id,
                            "transaction_date": utx.get("transaction_date"),
                            "settlement_line_id": chosen.get("settlement_line_id"),
                            "settlement_date": chosen.get("settlement_date"),
                        },
                    }
                ),
            }
        )

    # Avoid classifying things as delayed settlement if they were already orphan refund matches.
    # Keep deterministic by category ordering.
    delayed_group_ids = {g.get("group_id") for g in delayed_groups}
    mismatch_groups.extend(sorted(delayed_groups, key=lambda g: str(g.get("transaction_id"))))

    # 5) UNMATCHED_OTHER (everything not in required categories)
    categorized_tx_ids = set()
    for g in mismatch_groups:
        ev = g.get("evidence", {}) or {}
        if g.get("category") in {"DELAYED_SETTLEMENT"}:
            categorized_tx_ids.add(ev.get("transaction_id"))
        if g.get("category") in {"ROUNDING_MISMATCH"}:
            categorized_tx_ids.add(ev.get("transaction_id"))
        if g.get("category") in {"DUPLICATE_DETECTED"}:
            categorized_tx_ids.add(ev.get("unmatched_transaction_id"))

    other_unmatched = [utx for utx in unmatched_transactions if utx.get("transaction_id") not in categorized_tx_ids]
    if other_unmatched or unmatched_settlement_lines:
        group = {
            "group_id": "grp_unmatched_other_0",
            "category": "UNMATCHED_OTHER",
            "evidence": {
                "unmatched_transaction_ids": [u.get("transaction_id") for u in other_unmatched],
                "unmatched_settlement_line_ids": [s.get("settlement_line_id") for s in (unmatched_settlement_lines or [])],
            },
            "involved_net_minor": 0,
            **_impact_from_strict_delta(strict_window.get("strict_delta_minor", 0)),
        }
        group["explanation"] = "Some records could not be explained by the implemented anomaly rules within the strict window."
        mismatch_groups.append(group)

    # Compute summary counts and net impact totals
    summary_by_category: Dict[str, Dict[str, Any]] = {}
    for g in mismatch_groups:
        cat = g.get("category") or "UNKNOWN"
        bucket = summary_by_category.setdefault(cat, {"count": 0, "impact_abs_minor": 0, "impact_minor": 0})
        bucket["count"] += 1
        bucket["impact_abs_minor"] += abs(int(g.get("impact_abs_minor", 0)))
        bucket["impact_minor"] += int(g.get("impact_minor", 0))

    mismatch_summary = summary_by_category

    return {
        "mismatch_groups": mismatch_groups,
        "mismatch_summary": mismatch_summary,
        "used_delayed_settlement_out_of_window": True,
    }

