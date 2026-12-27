"""Streamlit controls for authenticated customers and support staff."""

import streamlit as st

from .approval import REVIEWABLE, TRANSITIONS, authenticate, authorize, directory
from .decisions import money
from .executor import inspect_return
from .hitl import process
from .ledger import configure, controls, events, history, queue
from .review import assign, customer, decide_request


def login():
    if not st.user.get("is_logged_in", False):
        st.title("VoxCart")
        st.write("Sign in to manage orders or review requests.")
        if "is_logged_in" not in st.user:
            st.info(
                "Configure OpenID Connect in .streamlit/secrets.toml to enable sign-in. See docs/phase3.md."
            )
            st.stop()
        if st.button("Sign in", type="primary"):
            st.login()
        st.stop()
    if st.sidebar.button("Sign out"):
        st.logout()
    user = authenticate(st.user.to_dict())
    st.sidebar.caption(f"{user.id} · {user.role.replace('_', ' ').title()}")
    return user


def summary(r):
    st.subheader(
        f"{r.transaction_type.title()} · #{r.order_id}"
        + (f" · Item {r.item_id}" if r.item_id else "")
    )
    st.badge(r.status.replace("_", " ").title())
    st.caption(f"Request {r.id} · Version {r.version}")
    if r.investigation:
        st.warning("Investigation only. This review cannot authorize a transaction.")
    st.text(r.eligibility["explanation"])
    if r.job["request"].get("partial") and not r.job["request"].get("adjustment"):
        st.caption(
            "Partial refund requested. The displayed estimate is the maximum. Staff must propose an amount before final confirmation."
        )
    st.text(
        f"Quantity {r.quantity} · "
        + ("Staff review required" if r.required_role else "Customer confirmation only")
    )
    if r.reasons:
        st.text(", ".join(x.replace("_", " ").title() for x in r.reasons))
    if r.job.get("refund"):
        st.metric("Estimated refund", money(r.estimated_refund) + " " + r.currency)
        calc = r.job["refund"]
        st.table(
            [
                {"Component": k.title(), "Amount": money(calc[k])}
                for k in ("original", "discount", "tax", "fee", "prior", "estimated")
            ],
            alt="Refund components and adjusted estimate",
        )
        st.caption("Payment requires a received and inspected return.")
    if stock := r.job.get("inventory"):
        st.text(
            f"{stock['requested']} · {stock['atp']} available · Difference {money(stock['difference'] or 0)}"
        )
    if r.transaction_type == "address":
        st.text(
            f"Destination {str(r.proposed_action.get('destination') or 'unknown')[:10]} · Shipping change "
            + money(r.proposed_action.get("shipping_delta", 0))
        )
    st.text(" · ".join(r.eligibility["references"]))
    if r.message:
        st.info(r.message)


def submit(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except (ValueError, PermissionError) as exc:
        st.error(
            str(exc)
            if not isinstance(exc, ValueError) or len(str(exc)) < 100
            else "Invalid input. Check the request and try again."
        )
        return False
    return True


def customer_panel(db, user, tid, *, on_submit=None):
    authorize(user, "CUSTOMER")
    st.button("Refresh status", icon=":material/refresh:")
    actions = queue(db, user, conversation=tid)
    if actions:
        completed = sum(r.status == "COMPLETED" for r in actions)
        st.caption(
            f"{completed} of {len(actions)} actions completed · Each request progresses separately"
        )
    for r in actions:
        with st.container(border=True):
            summary(r)
            key = f"{r.id}-{r.version}"
            if r.status in {
                "CUSTOMER_CONFIRMATION_PENDING",
                "ADDITIONAL_INFORMATION_REQUIRED",
            }:
                more = r.status == "ADDITIONAL_INFORMATION_REQUIRED"
                with st.form(key):
                    detail = st.text_input(
                        "Supporting information or evidence reference", max_chars=500
                    )
                    with st.container(horizontal=True):
                        confirm = st.form_submit_button(
                            "Send information" if more else "Confirm request",
                            type="primary",
                        )
                        decline = False if more else st.form_submit_button("Decline")
                    if (confirm or decline) and submit(
                        customer,
                        db,
                        user,
                        r.id,
                        r.version,
                        accept=confirm,
                        information=detail,
                    ):
                        process(db, r.id)
                        if on_submit:
                            on_submit(r.id)
                        st.rerun()
            if r.status in REVIEWABLE:
                st.caption(
                    "You can start another request while this one is under review."
                )
            with st.expander("Request history", on_change="rerun") as panel:
                if panel.open:
                    for stamp, message in history(db, user, r.id)["notifications"]:
                        st.caption(stamp)
                        st.text(message)


def admin_panel(db, user):
    authorize(user, "ADMIN")
    with db.transaction() as run:
        cfg = controls(run)
    with st.expander("Approval controls"):
        st.caption(
            f"Revision {cfg.revision} · Monetary limits use cents. The refund policy sets its own threshold."
        )
        with st.form("controls"):
            changes = {
                field: st.number_input(
                    label, min_value=minimum, value=getattr(cfg, field)
                )
                for field, label, minimum in [
                    ("agent_limit", "Agent limit", 0),
                    ("exchange_limit", "Exchange limit", 0),
                    ("cutoff_margin", "Cutoff margin in hours", 0),
                    ("ttl_hours", "Approval lifetime in hours", 1),
                ]
            }
            changes["risk_categories"] = st.multiselect(
                "Risk categories",
                ["apparel", "accessories", "footwear"],
                default=cfg.risk_categories,
            )
            if st.form_submit_button("Publish controls") and submit(
                configure, db, user, cfg.revision, **changes
            ):
                st.rerun()
    if st.toggle("Search audit history"):
        query = st.text_input(
            "Event, order, actor, correlation, request or workflow ID"
        )
        st.dataframe(
            events(db, user, query),
            hide_index=True,
            alt="Matching audit events in reverse chronological order",
        )


def review_panel(db, user, r):
    with st.container(border=True):
        summary(r)
        st.caption(f"Customer {r.customer_id} · {r.priority} · Expires {r.expires_at}")
        st.text(
            f"Assigned to {r.assigned or 'queue'} · Required role {r.required_role or 'none'}"
        )
        st.json(
            {
                "order": r.job["order"],
                "evidence": r.evidence,
                "action": r.proposed_action,
                "history": history(db, user, r.id),
            },
            expanded=False,
        )
        if user.role == "ADMIN":
            if r.status in REVIEWABLE:
                staff = [
                    p.id
                    for p in directory().values()
                    if p.role in {r.required_role, "SUPPORT_MANAGER"}
                ]
                reviewer = st.selectbox("Assign reviewer", staff)
                if st.button("Assign") and submit(
                    assign, db, user, r.id, r.version, reviewer
                ):
                    st.rerun()
            if (
                r.status == "COMPLETED"
                and r.transaction_type == "return"
                and st.button("Record receipt and passed inspection")
                and submit(inspect_return, db, user, r.id)
            ):
                st.success(
                    "Inspection recorded. A separate refund request is required."
                )
            return
        if r.status not in REVIEWABLE:
            return
        choices = ["REJECTED", "MORE_INFORMATION_REQUIRED"]
        if not r.investigation:
            choices.insert(0, "APPROVED")
            if r.item_id:
                choices.append("MODIFIED")
        key = r.id + str(r.version)
        outcome = st.selectbox(
            "Decision",
            choices,
            index=None,
            key="choice" + key,
            format_func=lambda x: {
                "APPROVED": "Approve",
                "REJECTED": "Reject",
                "MODIFIED": "Modify",
                "MORE_INFORMATION_REQUIRED": "Request more information",
            }[x],
        )
        with st.form("review" + key):
            change = None
            if outcome == "MODIFIED":
                change = {
                    "quantity": st.number_input(
                        "Revised quantity", min_value=1, value=r.quantity
                    )
                }
                if r.transaction_type == "refund":
                    change["amount"] = st.number_input(
                        "Revised refund in cents", min_value=1, value=r.estimated_refund
                    )
                if r.transaction_type == "exchange":
                    change["sku"] = st.text_input(
                        "Replacement SKU", r.proposed_action["sku"]
                    )
            note = st.text_area(
                "Reviewer comments",
                max_chars=500,
                help="Use customer-safe language. Required for rejection, modification, evidence requests and exceptions.",
            )
            if st.form_submit_button(
                "Submit decision", type="primary", disabled=not outcome
            ) and submit(
                decide_request, db, user, r.id, r.version, outcome, note, change
            ):
                process(db, r.id)
                st.rerun()


def dashboard(db, user):
    authorize(user, "ADMIN", "SUPPORT_AGENT", "SUPPORT_MANAGER")
    st.title("Approval dashboard")
    if user.role == "ADMIN":
        admin_panel(db, user)
    st.button("Refresh queue", icon=":material/refresh:")
    search = st.text_input("Order, customer or request ID")
    with st.container(horizontal=True):
        status = st.selectbox(
            "Status",
            [
                "Awaiting review",
                "All",
                *sorted(set(TRANSITIONS).union(*TRANSITIONS.values())),
            ],
        )
        kind = st.selectbox(
            "Transaction",
            ["All", "return", "refund", "exchange", "damage", "address", "cancel"],
        )
        priority = st.selectbox("Priority", ["All", "HIGH", "NORMAL"])
        day = st.date_input("Created on (UTC)", value=None)
    rows = queue(
        db,
        user,
        status=None if status in {"All", "Awaiting review"} else status,
        kind=None if kind == "All" else kind,
        priority=None if priority == "All" else priority,
        day=day,
        search=search.strip(),
    )
    if status == "Awaiting review":
        rows = [r for r in rows if r.status in REVIEWABLE]
    if not rows:
        st.info("No requests match these filters.")
        return
    by_id = {r.id: r for r in rows}
    rid = st.selectbox(
        f"Requests ({len(rows)})",
        list(by_id),
        format_func=lambda i: (
            f"#{by_id[i].order_id} · {by_id[i].transaction_type.title()} · {by_id[i].priority} · {i[:8]}"
        ),
    )
    review_panel(db, user, by_id[rid])
