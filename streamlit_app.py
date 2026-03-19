from __future__ import annotations

import os
from typing import Any, Dict, List

import httpx
import streamlit as st
from datetime import date


st.set_page_config(page_title="Financial Reconciliation", layout="wide")

st.title("Financial Reconciliation (MVP)")

API_BASE_URL_DEFAULT = os.getenv("API_BASE_URL", "http://127.0.0.1:8000")
api_base = st.sidebar.text_input("API Base URL", API_BASE_URL_DEFAULT)

seed = st.sidebar.number_input("Seed", min_value=0, max_value=10_000_000, value=123, step=1)

today = date.today()
default_start = today.replace(day=1)
default_end = today

period_start = st.sidebar.date_input("Period start (UTC)", value=default_start)
period_end = st.sidebar.date_input("Period end (UTC)", value=default_end)

run_clicked = st.button("Run reconciliation")


def post_reconcile(
    *,
    api_base_url: str,
    period_start_date,
    period_end_date,
    seed_value: int,
) -> Dict[str, Any]:
    url = f"{api_base_url.rstrip('/')}/api/reconcile"
    payload = {
        "period_start": period_start_date.strftime("%Y-%m-%d"),
        "period_end": period_end_date.strftime("%Y-%m-%d"),
        "seed": int(seed_value),
    }
    with httpx.Client(timeout=60.0) as client:
        r = client.post(url, json=payload)
        r.raise_for_status()
        return r.json()


def get_results(*, api_base_url: str, run_id: str) -> Dict[str, Any]:
    url = f"{api_base_url.rstrip('/')}/api/reconcile/{run_id}"
    with httpx.Client(timeout=30.0) as client:
        r = client.get(url)
        r.raise_for_status()
        return r.json()


if run_clicked:
    if period_start is None or period_end is None:
        st.error("Please set both Period start and Period end.")
        st.stop()

    with st.spinner("Generating synthetic data + reconciling (POST /api/reconcile)..."):
        post_resp = post_reconcile(
            api_base_url=api_base,
            period_start_date=period_start,
            period_end_date=period_end,
            seed_value=seed,
        )

    run_id = post_resp.get("run_id")
    st.session_state["run_id"] = run_id

    if not run_id:
        st.error("POST succeeded but no run_id was returned.")
        st.stop()

    with st.spinner("Fetching results (GET /api/reconcile/{run_id})..."):
        results = get_results(api_base_url=api_base, run_id=run_id)

    st.subheader(f"Run: `{run_id}`")
    st.write(f"Status: `{results.get('status')}`")

    mismatch_summary = results.get("mismatch_summary") or {}
    categories = list(mismatch_summary.keys())

    col1, col2 = st.columns(2)
    with col1:
        st.markdown("### Mismatch summary (by category)")
        if mismatch_summary:
            # show count + impact per category
            for cat, meta in mismatch_summary.items():
                count = meta.get("count", 0)
                impact = meta.get("impact_minor", 0)
                st.write(f"- {cat}: count={count}, impact_minor={impact}")
        else:
            st.info("No mismatch summary returned.")

    with col2:
        st.markdown("### Mismatch explanations (top results)")
        groups: List[Dict[str, Any]] = results.get("mismatch_groups") or []
        if not groups:
            st.info("No mismatch groups returned.")
        else:
            # Keep UI concise: show first 10 items.
            for g in groups[:10]:
                st.markdown(f"**{g.get('category')}** (`{g.get('group_id')}`)")
                expl = g.get("explanation") or ""
                st.write(expl)
                st.divider()

