import os

import streamlit as st
from dotenv import load_dotenv
from langgraph.types import Command

from voxcart.graph import build
from voxcart.store import CUSTOMERS, PRODUCTS, Store

load_dotenv()
st.set_page_config(
    page_title="VoxCart | Order care",
    page_icon=":material/shopping_bag:",
    layout="centered",
)


@st.cache_resource
def connect(url):
    db = Store(url)
    db.setup()
    return db


db = connect(os.getenv("DATABASE_URL") or "voxcart.sqlite")
session = st.session_state


def select_thread(tid=None):
    session.thread = tid


with st.sidebar:
    st.markdown("## :material/shopping_bag: VoxCart")
    cid = st.selectbox(
        "Demo customer",
        list(CUSTOMERS),
        format_func=CUSTOMERS.get,
        on_change=select_thread,
    )
    st.button(
        "New conversation",
        icon=":material/add:",
        width="stretch",
        on_click=select_thread,
    )
    threads = db.threads(cid)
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
        "Model routing enabled" if os.getenv("OPENAI_API_KEY") else "Offline routing"
    )

st.caption("VOXCART   /   CUSTOMER CARE")
st.title("How can I help?" if not tid else "Order assistance")
st.caption("Demo store · All transactions are simulated. Use fictional details only.")
orders = db.orders(cid)
with st.expander("Your orders", icon=":material/package_2:", expanded=not tid):
    for oid, order in orders.items():
        left, middle, right = st.columns([2, 5, 3])
        left.markdown(f"**#{oid}**")
        name, price, _ = PRODUCTS[order["sku"]]
        middle.write(f"{name} {order['size']} · ${price}")
        right.caption(order["status"])


def config(thread_id):
    return {"configurable": {"thread_id": thread_id}}


with db.saver() as saver:
    graph = build(db, saver)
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
                ("Start return", f"Return #{first}", "assignment_return"),
                ("Edit address", f"Change address for #{second}", "edit_location_alt"),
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
    if state:
        st.caption(f"{state.get('mode', '')} · Thread {tid[:8]}")
    if pending and snapshot.interrupts:
        request = snapshot.interrupts[0].value
        with st.container(border=True):
            st.subheader("Review your request")
            st.text(request["summary"])
            st.caption("Only approval changes the demo order.")
            yes, no = st.columns(2)
            if yes.button(
                "Approve", type="primary", width="stretch", key="yes" + request["id"]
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
        if not tid:
            tid = db.create(cid, prompt)
            select_thread(tid)
        data = None
        if prompt:
            data = {"customer": cid, "text": prompt}
        elif decision is not None:
            data = Command(resume={"id": request["id"], "approve": decision})
        with st.spinner("Checking your request…"):
            graph.invoke(data, config(tid), durability="sync")
        st.rerun()
