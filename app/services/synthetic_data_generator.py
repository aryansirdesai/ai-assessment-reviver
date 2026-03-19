from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set

from app.core.config import settings
from app.db.mongo import (
    get_reconciliation_results_collection,
    get_reconciliation_runs_collection,
    get_settlements_collection,
    get_transactions_collection,
)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _dt_to_ymd(dt: datetime) -> str:
    return dt.strftime("%Y%m%d")


def _time_in_day_seconds(rng: random.Random) -> int:
    # Keep timestamps deterministic but realistic (no sub-second needed).
    return rng.randint(0, 23 * 3600 + 59 * 60 + 59)


def _make_transaction_id(synthetic_run_id: str, idx: int, suffix: str = "") -> str:
    suffix_part = f"_{suffix}" if suffix else ""
    return f"tx_{synthetic_run_id}_{idx}{suffix_part}"


def _make_idempotency_key(synthetic_run_id: str, idx: int, event_type: str) -> str:
    # Emulates payment gateway idempotency keys.
    return f"idem_{synthetic_run_id}_{event_type}_{idx}"


def _make_fake_original_transaction_id(synthetic_run_id: str, idx: int) -> str:
    # This id is intentionally not generated in the window; used for orphan refund anomaly.
    return f"orig_missing_{synthetic_run_id}_{idx}"


@dataclass(frozen=True)
class SyntheticGenerateParams:
    period_start: datetime
    period_end: datetime
    seed: int
    synthetic_run_id: str

    num_customers: int = 30
    num_payments: int = 60
    num_refunds: int = 12

    # Required anomaly injections (guaranteed at least once each).
    delayed_settlement_count: int = 8
    rounding_mismatch_count: int = 8
    duplicate_entries_count: int = 8
    orphan_refund_count: int = 6

    # If True, insert generated docs into MongoDB.
    persist_to_mongo: bool = True


class SyntheticDataGenerator:
    """
    Generates synthetic transactions + settlement lines for a given reconciliation month window.
    It deterministically injects:
      1) delayed settlements (statement posts in next month)
      2) rounding differences (small net deltas within tolerance)
      3) duplicate entries (duplicate idempotency signature)
      4) refund without original transaction (orphan refund linkage)
    """

    def __init__(self) -> None:
        # Keep random seed usage inside generate() so tests can reproduce exactly.
        pass

    def generate(self, params: SyntheticGenerateParams) -> Dict[str, Any]:
        period_start = _ensure_utc(params.period_start)
        period_end = _ensure_utc(params.period_end)
        if period_end < period_start:
            raise ValueError("period_end must be >= period_start")

        rng = random.Random(params.seed)

        total_days = (period_end.date() - period_start.date()).days
        if total_days < 3:
            raise ValueError("period window too small for realistic synthetic simulation")

        customers = [f"cust_{i:05d}" for i in range(params.num_customers)]

        # Select anomaly indices within the payments set (keep sets disjoint for deterministic classification).
        payment_indices = list(range(params.num_payments))
        k_delayed = min(params.delayed_settlement_count, max(1, params.num_payments // 6))
        k_rounding = min(params.rounding_mismatch_count, max(1, params.num_payments // 6))
        k_duplicate = min(params.duplicate_entries_count, max(1, params.num_payments // 6))

        delayed_indices: Set[int] = set(rng.sample(payment_indices, k_delayed))
        remaining_after_delayed = [i for i in payment_indices if i not in delayed_indices]
        rounding_indices: Set[int] = set(
            rng.sample(remaining_after_delayed, min(k_rounding, max(1, len(remaining_after_delayed) // 5)))
        )
        remaining_after_rounding = [i for i in remaining_after_delayed if i not in rounding_indices]
        duplicate_indices: Set[int] = set(
            rng.sample(remaining_after_rounding, min(k_duplicate, max(1, len(remaining_after_rounding) // 5)))
        )

        # refunds in-window; select orphan originals by linking to non-existent ids
        refund_indices = list(range(params.num_refunds))
        orphan_refund_indices: Set[int] = set(
            rng.sample(refund_indices, min(params.orphan_refund_count, max(1, params.num_refunds // 2)))
        )

        # Next-month window for explanation-only delayed settlement.
        next_month_start = (period_end.replace(day=1) + timedelta(days=32)).replace(day=1)
        # Keep statement settlement within next month by up to 2 days.
        max_next_month_settlement_day = next_month_start + timedelta(days=2)

        transactions: List[Dict[str, Any]] = []
        settlements: List[Dict[str, Any]] = []

        # Track one canonical payment id per i; duplicate anomaly uses a duplicate idempotency signature
        # but references only one transaction id from the settlement to create unmatched duplicates.
        payment_transaction_ids: List[str] = []
        payment_idempotency_keys: List[str] = []

        # --- Payments ---
        # Ensure most non-delayed payments settle inside the window.
        for i in range(params.num_payments):
            tx_day_offset = rng.randint(0, max(0, total_days - 3))  # keep safely away from boundary
            if i in delayed_indices:
                # Force transaction late in the month so settlement posts in next month.
                tx_day_offset = rng.randint(max(0, total_days - 2), total_days - 1)

            tx_base_date = period_start + timedelta(days=tx_day_offset)
            tx_seconds = _time_in_day_seconds(rng)
            tx_ts = _ensure_utc(datetime.fromtimestamp(tx_base_date.replace(tzinfo=timezone.utc).timestamp() + tx_seconds, tz=timezone.utc))

            customer_id = rng.choice(customers)
            currency = "USD"

            principal_minor = rng.randint(5000, 250_000)

            # Use a simple net model: principal - fee. We'll inject rounding mismatch by small net deltas.
            # Platform net is the canonical transaction net used for settlement reference.
            platform_fee_minor = int(principal_minor * rng.uniform(0.015, 0.045))
            platform_net_minor = principal_minor - platform_fee_minor

            event_type = "payment"
            transaction_id = _make_transaction_id(params.synthetic_run_id, i)
            idempotency_key = _make_idempotency_key(params.synthetic_run_id, i, event_type)

            payment_transaction_ids.append(transaction_id)
            payment_idempotency_keys.append(idempotency_key)

            tx_doc: Dict[str, Any] = {
                "transaction_id": transaction_id,
                "transaction_date": tx_ts,
                "customer_id": customer_id,
                "currency": currency,
                "principal_minor": principal_minor,
                "net_minor": platform_net_minor,
                "event_type": event_type,
                "original_transaction_id": None,
                "idempotency_key": idempotency_key,
                "synthetic_run_id": params.synthetic_run_id,
                "metadata": {
                    "injected_anomaly": "delayed_settlement" if i in delayed_indices else None,
                },
            }

            transactions.append(tx_doc)

            # Duplicate anomaly: create a duplicate platform transaction record with same idempotency_key.
            # Settlement will reference only the canonical transaction_id, leaving the duplicate unmatched.
            if i in duplicate_indices:
                dup_tx_id = _make_transaction_id(params.synthetic_run_id, i, suffix="dup")
                dup_tx_seconds = tx_seconds + rng.randint(1, 120)
                dup_ts = _ensure_utc(
                    datetime.fromtimestamp(
                        tx_base_date.replace(tzinfo=timezone.utc).timestamp() + dup_tx_seconds,
                        tz=timezone.utc,
                    )
                )
                transactions.append(
                    {
                        **tx_doc,
                        "transaction_id": dup_tx_id,
                        "transaction_date": dup_ts,
                        "metadata": {**tx_doc["metadata"], "injected_anomaly": "duplicate_entries"},
                    }
                )

            # Choose settlement date.
            # Non-delayed: force inside window (0..2 days).
            # Delayed: force into next month (>= next_month_start).
            lag_days = rng.randint(0, 2)
            if i in delayed_indices:
                # Ensure we cross into next month.
                tx_date = tx_ts.date()
                # pick lag such that settlement_date is in [next_month_start, next_month_start+2]
                target_settlement_date = next_month_start + timedelta(days=rng.randint(0, 2))
                # Convert to timestamp with reasonable settlement time.
                settlement_seconds = _time_in_day_seconds(rng)
                settlement_ts = _ensure_utc(
                    datetime.fromtimestamp(
                        datetime(
                            target_settlement_date.year,
                            target_settlement_date.month,
                            target_settlement_date.day,
                            tzinfo=timezone.utc,
                        ).timestamp()
                        + settlement_seconds,
                        tz=timezone.utc,
                    )
                )
            else:
                settlement_dt = tx_base_date + timedelta(days=lag_days)
                if settlement_dt.date() > period_end.date():
                    # Safety: keep inside window.
                    settlement_dt = datetime.combine(period_end.date(), datetime.min.time(), tzinfo=timezone.utc)
                settlement_seconds = _time_in_day_seconds(rng)
                settlement_ts = _ensure_utc(
                    datetime.fromtimestamp(
                        datetime(
                            settlement_dt.year, settlement_dt.month, settlement_dt.day, tzinfo=timezone.utc
                        ).timestamp()
                        + settlement_seconds,
                        tz=timezone.utc,
                    )
                )

            # Inject rounding mismatch: small net delta within tolerance.
            net_minor_for_settlement = platform_net_minor
            rounding_delta = 0
            if i in rounding_indices:
                rounding_delta = rng.choice([-2, -1, 1, 2])
                net_minor_for_settlement = platform_net_minor + rounding_delta

            batch_id = f"batch_{_dt_to_ymd(settlement_ts)}"
            settlements.append(
                {
                    "settlement_line_id": f"stl_{params.synthetic_run_id}_{i}",
                    "settlement_date": settlement_ts,
                    "customer_id": customer_id,
                    "currency": currency,
                    "net_minor": net_minor_for_settlement,
                    "gross_minor": principal_minor,
                    "fee_minor": principal_minor - net_minor_for_settlement,
                    "tax_minor": 0,
                    # This reference points to the canonical payment transaction_id.
                    "reference_transaction_id": transaction_id,
                    "batch_id": batch_id,
                    "synthetic_run_id": params.synthetic_run_id,
                    "metadata": {
                        "injected_anomaly": "rounding_mismatch" if i in rounding_indices else None,
                        "rounding_delta_minor": rounding_delta,
                    },
                }
            )

        # --- Refunds ---
        for j in range(params.num_refunds):
            # Refund transactions happen within the period window.
            refund_day_offset = rng.randint(0, max(0, total_days - 1))
            refund_base_date = period_start + timedelta(days=refund_day_offset)
            refund_seconds = _time_in_day_seconds(rng)
            refund_ts = _ensure_utc(
                datetime.fromtimestamp(
                    refund_base_date.replace(tzinfo=timezone.utc).timestamp() + refund_seconds,
                    tz=timezone.utc,
                )
            )

            customer_id = rng.choice(customers)
            currency = "USD"
            refund_amount_minor = rng.randint(1000, 50_000)
            refund_net_minor = -refund_amount_minor

            refund_tx_id = f"tx_{params.synthetic_run_id}_refund_{j}"
            refund_event_type = "refund"
            refund_idempotency_key = _make_idempotency_key(params.synthetic_run_id, params.num_payments + j, refund_event_type)

            if j in orphan_refund_indices:
                original_transaction_id = _make_fake_original_transaction_id(params.synthetic_run_id, j)
            else:
                # Link to an existing payment transaction id (can be inside the window or not later depending on reconciliation filtering).
                original_transaction_id = rng.choice(payment_transaction_ids)

            transactions.append(
                {
                    "transaction_id": refund_tx_id,
                    "transaction_date": refund_ts,
                    "customer_id": customer_id,
                    "currency": currency,
                    "principal_minor": refund_net_minor,
                    "net_minor": refund_net_minor,
                    "event_type": refund_event_type,
                    "original_transaction_id": original_transaction_id,
                    "idempotency_key": refund_idempotency_key,
                    "synthetic_run_id": params.synthetic_run_id,
                    "metadata": {
                        "injected_anomaly": "orphan_refund" if j in orphan_refund_indices else None,
                    },
                }
            )

            # Settlement for refunds: keep within the window so it appears as a reconciliation issue, not just delayed.
            settlement_dt = refund_base_date + timedelta(days=rng.randint(0, 2))
            settlement_day = settlement_dt.date()
            if settlement_day > period_end.date():
                settlement_day = period_end.date()
            settlement_seconds = _time_in_day_seconds(rng)
            settlement_ts = _ensure_utc(
                datetime.fromtimestamp(
                    datetime(
                        settlement_day.year, settlement_day.month, settlement_day.day, tzinfo=timezone.utc
                    ).timestamp()
                    + settlement_seconds,
                    tz=timezone.utc,
                )
            )

            settlements.append(
                {
                    "settlement_line_id": f"stl_{params.synthetic_run_id}_refund_{j}",
                    "settlement_date": settlement_ts,
                    "customer_id": customer_id,
                    "currency": currency,
                    "net_minor": refund_net_minor,
                    "gross_minor": refund_net_minor,
                    "fee_minor": 0,
                    "tax_minor": 0,
                    # Reference points to the refund transaction itself.
                    "reference_transaction_id": refund_tx_id,
                    "batch_id": f"batch_{_dt_to_ymd(settlement_ts)}",
                    "synthetic_run_id": params.synthetic_run_id,
                    "metadata": {"injected_anomaly": "orphan_refund" if j in orphan_refund_indices else None},
                }
            )

        return {
            "synthetic_run_id": params.synthetic_run_id,
            "period_start": period_start,
            "period_end": period_end,
            "generated_at": datetime.now(timezone.utc),
            "transactions": transactions,
            "settlements": settlements,
        }

    async def generate_and_persist(self, params: SyntheticGenerateParams) -> Dict[str, Any]:
        data = self.generate(params)

        if not params.persist_to_mongo:
            return data

        # Basic purge for deterministic runs: delete previous synthetic docs for this run id.
        # This keeps reconciliation runs stable during dev/testing.
        await get_transactions_collection().delete_many({"synthetic_run_id": params.synthetic_run_id})
        await get_settlements_collection().delete_many({"synthetic_run_id": params.synthetic_run_id})

        if data["transactions"]:
            await get_transactions_collection().insert_many(data["transactions"])
        if data["settlements"]:
            await get_settlements_collection().insert_many(data["settlements"])

        # Record a reconciliation_results placeholder (actual mismatch results filled in later phases).
        # This is optional but provides a ready audit trail.
        run_doc = {
            "synthetic_run_id": params.synthetic_run_id,
            "period_start": data["period_start"],
            "period_end": data["period_end"],
            "created_at": datetime.now(timezone.utc),
            "status": "generated",
            "config": {
                "amount_tolerance_minor_units": settings.amount_tolerance_minor_units,
                "seed": params.seed,
            },
        }
        insert_res = await get_reconciliation_runs_collection().insert_one(run_doc)
        data["reconciliation_run_db_id"] = str(insert_res.inserted_id)

        # Persist an empty results doc to be updated later.
        results_doc = {
            "synthetic_run_id": params.synthetic_run_id,
            "reconciliation_run_id": data.get("reconciliation_run_db_id"),
            "created_at": datetime.now(timezone.utc),
            "status": "generated",
            "period_start": data["period_start"],
            "period_end": data["period_end"],
            "summary": {},
            "mismatch_summary": {},
            "mismatch_groups": [],
        }
        await get_reconciliation_results_collection().insert_one(results_doc)

        return data

