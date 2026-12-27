import hmac
import os

import streamlit as st

from .decisions import money


def diagnostics_access():
    token = os.getenv("DIAGNOSTICS_TOKEN", "")
    if not token:
        return False
    supplied = st.text_input("Developer access token", type="password")
    return hmac.compare_digest(token.encode(), supplied.encode())


def results(state, admin, *, controlled=False):
    if not state.get("decisions"):
        return
    st.caption(
        "Assessment at proposal time"
        if controlled
        else "LATEST ASSESSMENT   /   No payment, reservation or order change"
    )
    for decision, job in zip(state["decisions"], state["jobs"], strict=True):
        with st.container(border=True):
            label = decision["intent"].title()
            if decision["order_id"]:
                label += f" #{decision['order_id']}"
            if decision["item_id"]:
                label += f" · Item {decision['item_id']}"
            st.markdown(f"**{label}**")
            status = decision["status"]
            color = {
                "ELIGIBLE": "green",
                "APPROVAL_REQUIRED": "orange",
                "NOT_ELIGIBLE": "red",
            }.get(status, "blue")
            st.badge(status.replace("_", " ").title(), color=color)
            st.text(decision["explanation"])
            st.caption(decision["next_action"])
            if decision["approval"] and not controlled:
                st.warning(
                    "Human review required. This demo cannot submit an approval."
                )
            refund = decision["refund"]
            if refund:
                st.metric(
                    "Estimated refund",
                    money(refund["estimated"]) + " " + refund["currency"],
                )
                st.table(
                    [
                        {"Component": k.title(), "Amount": money(refund[k])}
                        for k in ("original", "discount", "tax", "fee", "prior")
                    ],
                    alt="Refund breakdown",
                )
                st.caption("Prior refunds reduce the remaining payment balance.")
            stock = decision["inventory"]
            if stock:
                st.text(f"{stock['requested']} · {stock['atp']} available to promise")
                if stock["alternatives"]:
                    st.text("Alternatives · " + ", ".join(stock["alternatives"]))
            for c in job["evidence"]["clauses"]:
                if decision["references"] and c["content"]:
                    with st.expander(
                        f"{c['policy_id']} v{c['version']} · {c['clause']}"
                    ):
                        st.text(c["content"])
                        st.caption(c["source"])
    st.caption("Assessment complete. Open a policy citation to see the source.")
    if admin:
        st.caption(
            "Completed · " + " → ".join(state["timings"]) + f" · {state['latency']} ms"
        )
        with st.expander("Developer diagnostics"):
            st.json(
                {
                    "correlation": state["correlation"],
                    "nodes_ms": state["timings"],
                    "total_ms": state["latency"],
                    "results": [
                        {
                            "intent": d["intent"],
                            "rules": d["reasons"],
                            "status": d["status"],
                            "retrieval": [
                                {
                                    key: c[key]
                                    for key in (
                                        "source",
                                        "policy_id",
                                        "version",
                                        "rank",
                                        "semantic",
                                        "keyword",
                                        "score",
                                    )
                                }
                                for c in job["evidence"]["clauses"]
                            ],
                        }
                        for d, job in zip(
                            state["decisions"], state["jobs"], strict=True
                        )
                    ],
                }
            )
