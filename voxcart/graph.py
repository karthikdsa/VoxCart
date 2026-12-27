from datetime import date
from typing import TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from .intent import classify
from .store import PRODUCTS

POLICY = "Returns, same-product size exchanges and refunds are available through day 30 after delivery. Cancellations and shipping address changes are available while processing."
HELP = "I can track an order, start a return, exchange a size, refund a purchase, cancel an order or change its shipping address. Try “Track #1001” or “What’s the return policy?”"
RULES = {
    "return": ("Delivered", "Return requested"),
    "exchange": ("Delivered", "Exchange requested"),
    "refund": ("Delivered", "Refunded"),
    "cancel": ("Processing", "Cancelled"),
    "address": ("Processing", "Processing"),
}


class State(TypedDict, total=False):
    customer: str
    text: str
    history: list[tuple[str, str]]
    action: str
    mode: str
    order_id: str | None
    size: str
    address: str
    pending: str
    order: dict | None
    rule: tuple[str, str] | None
    proposal: dict | None
    approved: bool


class OrderResult(TypedDict):
    order: dict | None


class PolicyResult(TypedDict):
    rule: tuple[str, str] | None


def subgraph(name, task, output, state=State):
    graph = StateGraph(state, output_schema=output)
    graph.add_node(name, task)
    graph.add_edge(START, name)
    graph.add_edge(name, END)
    return graph.compile()


def supervise(s: State):
    pending = s.get("pending", "")
    fields = classify(s["text"], pending)
    if not fields["order_id"]:
        fields["order_id"] = s.get("order_id")
    if pending and fields["action"] == pending and not s.get("order_id"):
        for slot in ("size", "address"):
            fields[slot] = fields[slot] or s.get(slot, "")
    return {
        **fields,
        "pending": "",
        "proposal": None,
        "approved": False,
        "history": [*s.get("history", []), ("user", s["text"])],
    }


def reply(s, message, **changes):
    return {"history": [*s["history"], ("assistant", message)], **changes}


def synthesize(s: State):
    action = s["action"]
    if action == "policy":
        return reply(s, POLICY)
    if action == "help":
        return reply(s, HELP)
    if not s["order_id"]:
        return reply(
            s, "Which order? Send its number, for example #1001.", pending=action
        )
    if not s["order"]:
        return reply(
            s,
            "I couldn't find that order on this account. Check the number and try again.",
            order_id=None,
            pending=action,
        )
    order = s["order"].copy()
    version = order.pop("version")
    name, price, sizes = PRODUCTS[order["sku"]]
    item = f"#{order['id']} · {name}"
    if order["size"]:
        item += f" ({order['size']})"
    if action == "status":
        details = f" on {order['delivered']}" if order["status"] == "Delivered" else ""
        if order["status"] == "Processing" and order.get("address"):
            details = f" · Shipping to {order['address']}"
        return reply(s, f"{item} · ${price} — {order['status']}{details}.")
    required, new_status = s["rule"]
    if order["status"] != required:
        return reply(
            s,
            f"{item} is marked {order['status']}. This request requires an order marked {required}. "
            + POLICY,
        )
    if (
        required == "Delivered"
        and (date.today() - date.fromisoformat(order["delivered"])).days > 30
    ):
        return reply(
            s,
            f"{item} was delivered on {order['delivered']}. The 30-day window has closed.",
        )
    summary = {
        "cancel": f"Cancel {item}",
        "refund": f"Refund ${price} for {item} to the original payment method",
        "return": f"Open a return for {item}",
    }.get(action)
    if action == "exchange":
        if not sizes:
            return reply(
                s, "This item comes in one size. You can request a return instead."
            )
        choices = [v for v in sizes if v != order["size"]]
        if s["size"] not in choices:
            return reply(
                s,
                f"Which size would you like for {item}? Available sizes include "
                + ", ".join(choices)
                + ".",
                pending=action,
            )
        order["size"] = s["size"]
        summary = f"Exchange {item} for size {s['size']}"
    if action == "address":
        address = s["address"]
        if not (
            5 <= len(address) <= 160
            and any(c.isdigit() for c in address)
            and any(c.isalpha() for c in address)
        ):
            return reply(
                s,
                "What’s the new shipping address? Include the street number and name.",
                pending=action,
            )
        order["address"] = address
        summary = f"Change the shipping address for {item} to {address}"
    order["status"] = new_status
    return {
        "proposal": {
            "id": str(uuid4()),
            "order": order,
            "version": version,
            "summary": summary,
            "action": action,
        }
    }


def review(s: State):
    p = s["proposal"]
    decision = interrupt({"summary": p["summary"], "id": p["id"]})
    return {
        "approved": isinstance(decision, dict)
        and decision.get("id") == p["id"]
        and decision.get("approve") is True
    }


def lookup_order(store, customer, order_id):
    return store.orders(customer).get(order_id)


def build(store, saver, *, phase=1, principal=None):
    if phase == 3:
        from .approval import authorize
        from .workflow import recommendations

        if principal is None:
            raise PermissionError("Sign in required")
        authorize(principal, "CUSTOMER")
        return recommendations(store, saver, principal)
    if phase == 2:
        from .workflow import recommendations

        return recommendations(store, saver)

    def lookup(s: State):
        return {"order": lookup_order(store, s["customer"], s["order_id"])}

    def policy(s: State):
        return {"rule": RULES.get(s["action"])}

    def finish(s: State):
        p = s["proposal"]
        if not s["approved"]:
            message = "Declined. No changes were made."
        elif store.apply(s["customer"], p):
            message = (
                f"Completed in the demo — {p['summary']}. Reference {p['id'][:8]}."
            )
        else:
            message = "The order changed during review. Nothing was applied. Check its status and try again."
        return reply(s, message, proposal=None, pending="", approved=False)

    g = StateGraph(State)
    g.add_node("supervisor", supervise)
    g.add_node("orders", subgraph("lookup", lookup, OrderResult))
    g.add_node("policies", subgraph("rules", policy, PolicyResult))
    g.add_node("synthesizer", synthesize)
    g.add_node("review", review)
    g.add_node("execute", finish)
    g.add_edge(START, "supervisor")
    g.add_conditional_edges(
        "supervisor",
        lambda s: (
            "synthesizer"
            if s["action"] in ("help", "policy")
            else ["orders", "policies"]
        ),
    )
    g.add_edge(["orders", "policies"], "synthesizer")
    g.add_conditional_edges("synthesizer", lambda s: "review" if s["proposal"] else END)
    g.add_edge("review", "execute")
    g.add_edge("execute", END)
    return g.compile(checkpointer=saver)
