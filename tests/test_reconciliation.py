from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.core.matching import reconcile_strict_window
from app.services.classification_service import classify_mismatches
from app.api.routes import post_reconcile
from app.api.schemas import ReconcileRequest


TOL = 2


def _dt(day_offset: int) -> datetime:
    base = datetime(2026, 3, 1, tzinfo=timezone.utc)
    return base + timedelta(days=day_offset, hours=12)


@pytest.mark.asyncio
async def test_perfect_match_no_mismatches():
    period_start = datetime(2026, 3, 1, tzinfo=timezone.utc)
    period_end = datetime(2026, 3, 31, tzinfo=timezone.utc)

    txs = [
        {
            "transaction_id": "t1",
            "transaction_date": _dt(5),
            "customer_id": "cust_1",
            "currency": "USD",
            "principal_minor": 1000,
            "net_minor": 1000,
            "event_type": "payment",
            "original_transaction_id": None,
            "idempotency_key": "idem_1",
            "metadata": {},
        }
    ]
    stls = [
        {
            "settlement_line_id": "s1",
            "settlement_date": _dt(6),
            "customer_id": "cust_1",
            "currency": "USD",
            "gross_minor": 1000,
            "net_minor": 1000,
            "fee_minor": 0,
            "tax_minor": 0,
            "reference_transaction_id": "t1",
            "batch_id": "batch_x",
            "metadata": {},
        }
    ]

    strict = reconcile_strict_window(
        transactions=txs,
        settlements=stls,
        amount_tolerance_minor_units=TOL,
    )

    classified = await classify_mismatches(
        synthetic_run_id="mem",
        period_start=period_start,
        period_end=period_end,
        strict_window=strict,
        out_of_window_settlements=[],
        out_of_window_transactions_by_id={},
    )

    assert classified["mismatch_groups"] == []


@pytest.mark.asyncio
async def test_delayed_settlement_classified():
    period_start = datetime(2026, 3, 1, tzinfo=timezone.utc)
    period_end = datetime(2026, 3, 31, tzinfo=timezone.utc)

    txs_in_window = [
        {
            "transaction_id": "t_delayed",
            "transaction_date": _dt(28),
            "customer_id": "cust_1",
            "currency": "USD",
            "principal_minor": 2000,
            "net_minor": 1980,
            "event_type": "payment",
            "original_transaction_id": None,
            "idempotency_key": "idem_delayed",
            "metadata": {},
        }
    ]
    stls_in_window = []  # strict-window can't match it

    strict = reconcile_strict_window(
        transactions=txs_in_window,
        settlements=stls_in_window,
        amount_tolerance_minor_units=TOL,
    )

    # Explanation-only settlement in next month
    out_of_window_settlements = [
        {
            "settlement_line_id": "s_out",
            "settlement_date": datetime(2026, 4, 2, 12, 0, 0, tzinfo=timezone.utc),
            "customer_id": "cust_1",
            "currency": "USD",
            "net_minor": 1980,
            "reference_transaction_id": "t_delayed",
        }
    ]

    classified = await classify_mismatches(
        synthetic_run_id="mem",
        period_start=period_start,
        period_end=period_end,
        strict_window=strict,
        out_of_window_settlements=out_of_window_settlements,
        out_of_window_transactions_by_id={},
    )

    assert any(g["category"] == "DELAYED_SETTLEMENT" for g in classified["mismatch_groups"])


@pytest.mark.asyncio
async def test_rounding_mismatch_classified():
    period_start = datetime(2026, 3, 1, tzinfo=timezone.utc)
    period_end = datetime(2026, 3, 31, tzinfo=timezone.utc)

    txs = [
        {
            "transaction_id": "t_round",
            "transaction_date": _dt(5),
            "customer_id": "cust_1",
            "currency": "USD",
            "principal_minor": 5000,
            "net_minor": 4950,
            "event_type": "payment",
            "original_transaction_id": None,
            "idempotency_key": "idem_round",
            "metadata": {},
        }
    ]
    stls = [
        {
            "settlement_line_id": "s_round",
            "settlement_date": _dt(6),
            "customer_id": "cust_1",
            "currency": "USD",
            "gross_minor": 5000,
            "net_minor": 4952,  # delta = +2 (within tol), non-zero
            "fee_minor": 0,
            "tax_minor": 0,
            "reference_transaction_id": "t_round",
            "batch_id": "batch_x",
            "metadata": {"injected_anomaly": "rounding_mismatch", "rounding_delta_minor": 2},
        }
    ]

    strict = reconcile_strict_window(transactions=txs, settlements=stls, amount_tolerance_minor_units=TOL)
    classified = await classify_mismatches(
        synthetic_run_id="mem",
        period_start=period_start,
        period_end=period_end,
        strict_window=strict,
        out_of_window_settlements=[],
        out_of_window_transactions_by_id={},
    )

    assert any(g["category"] == "ROUNDING_MISMATCH" for g in classified["mismatch_groups"])


@pytest.mark.asyncio
async def test_duplicate_detection_classified():
    period_start = datetime(2026, 3, 1, tzinfo=timezone.utc)
    period_end = datetime(2026, 3, 31, tzinfo=timezone.utc)

    # Two platform transactions with same idempotency key; bank settlement references only one.
    txs = [
        {
            "transaction_id": "t_dup_canonical",
            "transaction_date": _dt(5),
            "customer_id": "cust_1",
            "currency": "USD",
            "principal_minor": 1000,
            "net_minor": 1000,
            "event_type": "payment",
            "original_transaction_id": None,
            "idempotency_key": "idem_dup",
            "metadata": {},
        },
        {
            "transaction_id": "t_dup_extra",
            "transaction_date": _dt(5) + timedelta(minutes=10),
            "customer_id": "cust_1",
            "currency": "USD",
            "principal_minor": 1000,
            "net_minor": 1000,
            "event_type": "payment",
            "original_transaction_id": None,
            "idempotency_key": "idem_dup",
            "metadata": {},
        },
    ]
    stls = [
        {
            "settlement_line_id": "s_dup",
            "settlement_date": _dt(6),
            "customer_id": "cust_1",
            "currency": "USD",
            "gross_minor": 1000,
            "net_minor": 1000,
            "fee_minor": 0,
            "tax_minor": 0,
            "reference_transaction_id": "t_dup_canonical",
            "batch_id": "batch_x",
            "metadata": {},
        }
    ]

    strict = reconcile_strict_window(transactions=txs, settlements=stls, amount_tolerance_minor_units=TOL)
    classified = await classify_mismatches(
        synthetic_run_id="mem",
        period_start=period_start,
        period_end=period_end,
        strict_window=strict,
        out_of_window_settlements=[],
        out_of_window_transactions_by_id={},
    )

    assert any(g["category"] == "DUPLICATE_DETECTED" for g in classified["mismatch_groups"])


@pytest.mark.asyncio
async def test_orphan_refund_classified():
    period_start = datetime(2026, 3, 1, tzinfo=timezone.utc)
    period_end = datetime(2026, 3, 31, tzinfo=timezone.utc)

    txs = [
        {
            "transaction_id": "t_refund_orphan",
            "transaction_date": _dt(10),
            "customer_id": "cust_1",
            "currency": "USD",
            "principal_minor": -500,
            "net_minor": -500,
            "event_type": "refund",
            "original_transaction_id": "orig_missing_1",
            "idempotency_key": "idem_refund",
            "metadata": {"injected_anomaly": "orphan_refund"},
        }
    ]
    # Bank settlement references the refund transaction itself (so refund is matched in strict totals),
    # but the refund_original_checks indicates the original payment is not in-window.
    stls = [
        {
            "settlement_line_id": "s_refund",
            "settlement_date": _dt(11),
            "customer_id": "cust_1",
            "currency": "USD",
            "gross_minor": -500,
            "net_minor": -500,
            "fee_minor": 0,
            "tax_minor": 0,
            "reference_transaction_id": "t_refund_orphan",
            "batch_id": "batch_x",
            "metadata": {},
        }
    ]

    strict = reconcile_strict_window(transactions=txs, settlements=stls, amount_tolerance_minor_units=TOL)
    classified = await classify_mismatches(
        synthetic_run_id="mem",
        period_start=period_start,
        period_end=period_end,
        strict_window=strict,
        out_of_window_settlements=[],
        out_of_window_transactions_by_id={},
    )

    assert any(g["category"] == "ORPHAN_REFUND" for g in classified["mismatch_groups"])


@pytest.mark.asyncio
async def test_api_post_reconcile_returns_run_id_with_mocks(monkeypatch):
    """
    Lightweight API test: avoid Mongo by mocking the dependencies called by the handler.
    """

    class _FakeResultsCollection:
        async def find_one(self, query, projection=None):
            # Handler requests {"reconciliation_run_id": run_id} and projection {"_id":0}
            return {"status": "classified_completed", "summary": {"strict_delta_minor": 0}}

    async def _fake_generate_and_persist(self, params):
        return {"reconciliation_run_db_id": "run_123", "synthetic_run_id": params.synthetic_run_id}

    async def _fake_strict(*args, **kwargs):
        return {}

    async def _fake_classify(*args, **kwargs):
        return {}

    # Patch generator + reconciliation steps + Mongo collection accessor.
    from app import api as _api  # noqa: F401
    import app.api.routes as routes_mod
    from app.services.synthetic_data_generator import SyntheticDataGenerator

    monkeypatch.setattr(SyntheticDataGenerator, "generate_and_persist", _fake_generate_and_persist, raising=True)
    monkeypatch.setattr(routes_mod, "run_strict_window_reconciliation", _fake_strict, raising=True)
    monkeypatch.setattr(routes_mod, "run_classification_and_explanations", _fake_classify, raising=True)
    monkeypatch.setattr(routes_mod, "get_reconciliation_results_collection", lambda: _FakeResultsCollection())

    payload = ReconcileRequest(period_start=datetime(2026, 3, 1).date(), period_end=datetime(2026, 3, 31).date(), seed=1)
    resp = await post_reconcile(payload)

    assert resp.run_id == "run_123"
    assert resp.status == "classified_completed"
    assert resp.summary["strict_delta_minor"] == 0

