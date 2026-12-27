"""Public walkthrough of recorded mock outcomes. No accounts or database access."""

import json

import streamlit as st

from .decisions import money
from .knowledge import ROOT


def navigate_preview(enabled):
    if enabled:
        st.query_params["preview"] = "phase3"
    elif "preview" in st.query_params:
        del st.query_params["preview"]


def walkthrough():
    sample = json.loads(
        (ROOT / "config/approval_preview.json").read_text(encoding="utf-8")
    )
    initial = sample["initial"]
    st.button(
        "Back to VoxCart",
        icon=":material/arrow_back:",
        on_click=navigate_preview,
        args=(False,),
    )
    st.caption("VOXCART  /  PHASE 3 PREVIEW")
    st.title("Refund approval")
    st.write(
        "Explore one recorded request from customer confirmation through staff review. This preview uses fictional data and cannot change orders."
    )
    with st.container(border=True):
        st.subheader("Order #2003")
        st.caption("3 canvas weekenders · Received and inspected")
        a, b = st.columns(2)
        a.metric("Requested refund", money(initial["estimate"]))
        b.metric("Manager review above", money(initial["limit"]))
        st.text(" · ".join(initial["refs"]))
    st.subheader("1. Customer confirmation")
    st.write(
        "The customer confirms the refund to the original payment method. The request pauses for manager review."
    )
    st.subheader("2. Manager review")
    labels = {
        "APPROVED": "Approve",
        "REJECTED": "Reject",
        "MODIFIED": "Modify",
        "MORE_INFORMATION_REQUIRED": "Request information",
    }
    choice = (
        st.segmented_control(
            "Explore a decision",
            list(labels),
            format_func=labels.__getitem__,
            default="APPROVED",
        )
        or "APPROVED"
    )
    result = sample[choice]
    with st.container(border=True):
        st.subheader("3. Customer update")
        st.badge(result["status"].replace("_", " ").title())
        if choice == "MODIFIED":
            st.metric("Revised refund", money(result["amount"]))
        st.text(result["message"])
        if choice == "MODIFIED":
            st.caption(
                "The customer must confirm the revised amount before another staff review."
            )
    with st.expander("Sample audit history"):
        st.dataframe(
            result["events"],
            hide_index=True,
            alt="Recorded workflow events for the selected review decision",
        )
    st.caption(
        "Live reviews require Phase 3 and an authorized sign-in. Setup instructions are in docs/phase3.md."
    )
