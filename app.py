import logging
import os
import sqlite3
from uuid import uuid4

import psycopg
import streamlit as st
from dotenv import load_dotenv
from langgraph.types import Command
from openai import OpenAIError

from voxcart.commerce import commerce, seed_examples
from voxcart.context import prepare
from voxcart.dashboard import customer_panel, dashboard, login
from voxcart.decisions import money
from voxcart.graph import build
from voxcart.hitl import recover
from voxcart.knowledge import ingest, migrate
from voxcart.ledger import setup
from voxcart.preview import navigate_preview, walkthrough
from voxcart.store import CUSTOMERS, PRODUCTS, Store
from voxcart.views import diagnostics_access, results

load_dotenv()
st.set_page_config(
    page_title="VoxCart | Order care",
    page_icon=":material/shopping_bag:",
    layout="centered",
)


@st.cache_resource
def connect(url, phase):
    db = Store(url)
    db.setup()
    if phase >= 2:
        seed_examples(db)
        if os.getenv("AUTO_INGEST", "0" if db.pg else "1") == "1":
            ingest(db)
        else:
            migrate(db)
    if phase == 3:
        setup(db)
    return db


def main():
    phase = int(os.getenv("VOXCART_PHASE", "2"))
    if phase not in (1, 2, 3):
        raise ValueError("Unknown application phase")
    if st.query_params.get("preview") == "phase3":
        walkthrough()
        return
    user = login() if phase == 3 else None
    db = connect(os.getenv("DATABASE_URL") or "voxcart.sqlite", phase)
    if user:
        if recover(db):
            st.warning(
                "Some actions are awaiting recovery. Refresh status before submitting a new request."
            )
        if user.role != "CUSTOMER":
            dashboard(db, user)
            return
    session = st.session_state

    def select_thread(tid=None):
        session.thread = tid

    with st.sidebar:
        st.markdown("## :material/shopping_bag: VoxCart")
        cid = (
            user.customer
            if user
            else st.selectbox(
                "Demo customer",
                list(CUSTOMERS),
                format_func=lambda key: CUSTOMERS[key],
                on_change=select_thread,
            )
        )
        st.button(
            "New conversation",
            icon=":material/add:",
            width="stretch",
            on_click=select_thread,
        )
        admin = diagnostics_access() if phase == 2 else False
        prefix = f"[P{phase}] " if phase >= 2 else ""
        threads = {
            k: v.removeprefix(prefix)
            for k, v in db.threads(cid).items()
            if (
                v.startswith(prefix) if prefix else not v.startswith(("[P2] ", "[P3] "))
            )
        }
        tid = session.get("thread")
        if tid not in threads:
            tid = None
        st.caption("CONVERSATIONS")
        if not threads:
            st.caption("Chats are saved here automatically.")
        for key, title in threads.items():
            st.button(
                title,
                key=key,
                on_click=select_thread,
                args=(key,),
                type="primary" if tid == key else "tertiary",
                width="stretch",
                help=key,
            )
        st.divider()
        st.caption("PostgreSQL" if db.pg else "SQLite · Local demo")
        st.caption(
            "Model routing enabled"
            if os.getenv("OPENAI_API_KEY")
            else "Offline routing"
        )

    st.caption("VOXCART   /   CUSTOMER CARE")
    st.title("How can I help?" if not tid else "Order assistance")
    st.caption(
        "Phase 2 | Policy guidance and estimates only. Use fictional details."
        if phase == 2
        else "Demo store · All transactions are simulated. Use fictional details only."
    )
    if phase == 2:
        st.button(
            "Explore Phase 3 approvals",
            icon=":material/fact_check:",
            on_click=navigate_preview,
            args=(True,),
            type="primary",
        )
    orders = db.orders(cid)
    details = commerce()["orders"] if phase >= 2 else {}
    with st.expander("Your orders", icon=":material/package_2:", expanded=not tid):
        for oid, order in orders.items():
            left, middle, right = st.columns([2, 5, 3], border=True)
            left.markdown(f"**#{oid}**")
            name, price, _ = PRODUCTS[order["sku"]]
            info = {**details.get(oid, {}), **order}
            count = info.get("quantity", 1)
            total = info.get("paid", price * 100 * count)
            if info.get("items"):
                middle.write(f"{len(info['items'])} items")
            else:
                middle.write(f"{name} {order['size']} x {count} | {money(total)}")
            right.caption(order["status"])
            if order.get("items"):
                st.text(
                    " | ".join(
                        f"Item {i} - {PRODUCTS[line['sku']][0]}"
                        for i, line in enumerate(order["items"], 1)
                    )
                )

    def config(thread_id):
        return {"configurable": {"thread_id": thread_id}}

    with db.saver() as saver:
        graph = build(db, saver, phase=phase, principal=user)
        snapshot = graph.get_state(config(tid)) if tid else None
        state = snapshot.values if snapshot else {}
        pending = bool(snapshot and snapshot.next)
        prompt = None
        decision = None
        retry = False
        if not state:
            st.markdown("#### Start with an order")
            first, second = list(orders)[:2]
            for col, (label, query, icon) in zip(
                st.columns(3),
                [
                    ("Track order", f"Track #{first}", "local_shipping"),
                    ("Check return", f"Return #{first}", "assignment_return"),
                    (
                        "Check address",
                        f"Change address for #{second}",
                        "edit_location_alt",
                    ),
                ],
            ):
                if col.button(label, icon=f":material/{icon}:", width="stretch"):
                    prompt = query
        for role, content in state.get("history", []):
            with st.chat_message(
                role,
                avatar=":material/support_agent:"
                if role == "assistant"
                else ":material/person:",
            ):
                st.text(content)
        if tid and state:
            st.caption(f"{state.get('mode', '')} · Thread {tid[:8]}")
        if phase == 2:
            results(state, admin)
            pending = False
        elif user and tid:
            customer_panel(db, user, tid)
            if pending:
                retry = st.button("Resume assessment")
        elif snapshot and pending and snapshot.interrupts:
            request = snapshot.interrupts[0].value
            with st.container(border=True):
                st.subheader("Review your request")
                st.text(request["summary"])
                st.caption("Only approval changes the demo order.")
                yes, no = st.columns(2)
                if yes.button(
                    "Approve",
                    type="primary",
                    width="stretch",
                    key="yes" + request["id"],
                ):
                    decision = True
                if no.button("Decline", width="stretch", key="no" + request["id"]):
                    decision = False
        elif pending:
            retry = st.button("Resume interrupted conversation")
        typed = st.chat_input(
            "Ask about an order or store policy…", disabled=pending, max_chars=1000
        )
        prompt = (typed or prompt or "").strip()
        if prompt or decision is not None or retry:
            safe = (
                prepare(cid, prompt)
                if phase >= 2
                else {"customer": cid, "text": prompt}
            )
            if not tid:
                tid = db.create(cid, prefix + safe["text"])
                select_thread(tid)
            data = None
            if prompt:
                data = safe
            elif decision is not None:
                data = Command(resume={"id": request["id"], "approve": decision})
            with st.spinner("Checking your request…"):
                graph.invoke(data, config(tid), durability="sync")
            st.rerun()


try:
    main()
except PermissionError:
    st.error("Access denied. Check the signed-in account and assigned role.")
except (
    sqlite3.Error,
    psycopg.Error,
    OpenAIError,
    OSError,
    ValueError,
    KeyError,
    RuntimeError,
) as exc:
    correlation = str(uuid4())
    logging.getLogger(__name__).error(
        '{"correlation":"%s","error":"%s"}', correlation, type(exc).__name__
    )
    st.error(
        f"Service unavailable. Check the database and policy index, then retry. Reference {correlation[:8]}."
    )
