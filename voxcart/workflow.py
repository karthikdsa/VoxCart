import json
import logging
import operator
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from time import perf_counter
from typing import Annotated, TypedDict
from uuid import uuid4

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.types import Overwrite
from openai import OpenAIError

from .commerce import commerce, facts, inventory, refund
from .context import NUMBER, requests
from .decisions import categories, decide
from .graph import State, lookup_order, subgraph
from .knowledge import rules
from .retrieval import policy_graph

logger = logging.getLogger(__name__)


class Advice(State, total=False):
    destination: str | None
    address_ok: bool
    shipping: int
    carry: dict
    correlation: str
    started: float
    timings: Annotated[dict, operator.or_]
    latency: float
    requests: list
    manifest: dict
    retrieved: list
    lines: list
    stock: dict
    estimates: dict
    jobs: list
    decisions: list
    action_ids: list
    routes: list
    failures: Annotated[dict, operator.or_]


class Orders(TypedDict):
    lines: list


def lines(db, s, *, controlled=False):
    data = commerce()
    results = []
    for req in s["requests"]:
        raw = (
            lookup_order(db, s["customer"], req["order_id"])
            if req["order_id"]
            else None
        )
        order = facts(
            raw,
            s["customer"],
            data,
            s["manifest"],
            action=req["action"] if controlled else None,
        )
        items = order["items"] if order else []
        if req["item"]:
            items = [i for i in items if i["item_id"] == req["item"]]
        if req["action"] in ("cancel", "address", "status"):
            items = []
        for item in items or [None]:
            q = req["quantity"]
            if q is None:
                q = max(1, item["quantity"] - item["returned"]) if item else 1
            results.append(
                {"request": dict(req, quantity=q), "order": order, "item": item}
            )
    return results


def audit(db, s):
    with db.transaction() as run:
        for i, d in enumerate(s["decisions"]):
            key = (s["correlation"], i)
            run(
                "INSERT INTO vc_decisions VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                *key,
                datetime.now(UTC).isoformat(),
                json.dumps(d),
            )
            run(
                "INSERT INTO vc_evaluations VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                *key,
                json.dumps(d["references"]),
                json.dumps(d["reasons"]),
            )


def recommendations(db, saver, principal=None):
    search = policy_graph(db)

    def context(s, config):
        start = perf_counter()
        tid = config["configurable"]["thread_id"]
        if principal and s["customer"] != principal.customer:
            raise PermissionError("Wrong account")
        if tid not in db.threads(s["customer"]):
            raise PermissionError("Conversation unavailable for this account")
        return {
            "correlation": str(uuid4()),
            "started": start,
            "timings": Overwrite(
                {"context": round((perf_counter() - start) * 1000, 2)}
            ),
            "failures": Overwrite({}),
            "stock": {},
            "estimates": {},
            "requests": [],
            "lines": [],
            "retrieved": [],
            "decisions": [],
            "routes": [],
            "jobs": [],
            "proposal": None,
            "approved": False,
            "order": None,
            "rule": None,
            "manifest": rules(),
        }

    def supervisor(s):
        batch = requests(s)
        if principal:
            owned = db.orders(s["customer"])
            for req in batch:
                if req["action"] == "address":
                    req["destination"] = s.get("destination")
                # Bind named products only when one line on this account matches.
                if not req["general"] and not re.search(
                    NUMBER, req["question"], re.IGNORECASE
                ):
                    matches = [
                        oid
                        for oid, order in owned.items()
                        if re.search(
                            r"\b" + re.escape(order["sku"]) + r"\b",
                            req["question"],
                            re.IGNORECASE,
                        )
                    ]
                    if matches:
                        req["order_id"] = matches[0] if len(matches) == 1 else None
                if (
                    req["action"] == "refund"
                    and req["quantity"] == 0
                    and "partial" in req["question"].lower()
                ):
                    req["quantity"] = None
        last = batch[-1]
        return {
            "requests": batch,
            "action": last["action"],
            "mode": last["mode"],
            "order_id": last["order_id"] or s.get("order_id"),
            "history": [*s.get("history", []), ("user", s["text"])],
            "pending": "",
            "carry": {},
        }

    def lookup(s):
        return {"lines": lines(db, s, controlled=bool(principal))}

    def policies(s):
        # A separate scoped read supplies applicability metadata without waiting
        # for the order branch. Reject mismatched versions at the join.
        retrieved = []
        for job in lines(db, s, controlled=bool(principal)):
            req, order, item = job["request"], job["order"], job["item"]
            cats = categories(req["action"], order, s["manifest"])
            ev = {"status": "INSUFFICIENT_POLICY_EVIDENCE", "clauses": []}
            if cats and (order or req["general"]):
                query = dict(
                    req,
                    categories=cats,
                    region=commerce()["customers"][s["customer"]]["region"],
                    product=item["product"] if item else "*",
                )
                ev = search.invoke({"request": query, "manifest": s["manifest"]})[
                    "evidence"
                ]
            retrieved.append(
                {"version": order["version"] if order else None, "evidence": ev}
            )
        return {"retrieved": retrieved}

    def evaluate_agents(s):
        if s["failures"]:
            return "synthesizer"
        actions = {r["action"] for r in s["requests"]}
        nodes = []
        if actions & {"exchange", "damage"}:
            nodes.append("inventory")
        if "refund" in actions:
            nodes.append("refund")
        return nodes or "synthesizer"

    def inventory_agent(s):
        def availability(j):
            result = inventory(
                j["item"], j["request"], s["manifest"]["exchange"]["terms"]
            )
            if principal:
                from .actions import remaining

                with db.transaction() as run:
                    remaining(run, result, j["request"]["quantity"])
            return result

        return {
            "stock": {
                str(i): availability(j)
                for i, j in enumerate(s["lines"])
                if j["item"] and j["request"]["action"] in ("exchange", "damage")
            }
        }

    def refund_agent(s):
        estimates = {}
        for i, j in enumerate(s["lines"]):
            item, req = j["item"], j["request"]
            if (
                item
                and req["action"] == "refund"
                and 0 < req["quantity"] <= item["quantity"] - item["returned"]
            ):
                estimates[str(i)] = refund(
                    item, req["quantity"], s["manifest"]["refund"]["terms"]
                )
        return {"estimates": estimates}

    def synthesize(s):
        if s["failures"]:
            return {"jobs": [{"evidence": {"clauses": []}} for _ in s["requests"]]}
        jobs = []
        for i, (job, retrieved) in enumerate(
            zip(s["lines"], s["retrieved"], strict=True)
        ):
            if (job["order"]["version"] if job["order"] else None) != retrieved[
                "version"
            ]:
                raise ValueError("Order changed while retrieving policy")
            jobs.append(
                dict(
                    job,
                    evidence=retrieved["evidence"],
                    inventory=s["stock"].get(str(i)),
                    refund=s["estimates"].get(str(i)),
                )
            )
        return {"jobs": jobs}

    def engine(s):
        if s["failures"]:
            return {
                "decisions": [
                    {
                        "intent": r["action"],
                        "order_id": None,
                        "item_id": None,
                        "status": "SYSTEM_ERROR",
                        "reasons": ["SERVICE_FAILURE"],
                        "references": [],
                        "refund": None,
                        "inventory": None,
                        "next_action": "Please try again later.",
                        "approval": False,
                        "explanation": "I could not verify the required information.",
                        "proposed_action": None,
                    }
                    for r in s["requests"]
                ]
            }
        decisions = [decide(job, s["manifest"]) for job in s["jobs"]]
        seen = set()
        for d in decisions:
            if d["refund"]:
                key = (d["order_id"], d["item_id"])
                if key in seen:
                    d.update(
                        status="CLARIFICATION_REQUIRED",
                        reasons=["DUPLICATE_LINE"],
                        refund=None,
                        approval=False,
                        proposed_action=None,
                        explanation="This item already has an estimate in this request.",
                        next_action="Specify a single total quantity for this item.",
                    )
                seen.add(key)
        # Aggregate across line items so a split estimate cannot bypass review.
        totals = {}
        for d in decisions:
            if d["refund"]:
                oid = d["order_id"]
                totals[oid] = totals.get(oid, 0) + d["refund"]["estimated"]
        for d in decisions:
            if (
                d["refund"]
                and totals[d["order_id"]] > s["manifest"]["refund"]["terms"]["limit"]
            ):
                d.update(
                    approval=True,
                    status="APPROVAL_REQUIRED",
                    next_action="Request human review.",
                )
                d["refund"]["approval"] = True
                d["proposed_action"]["estimate"]["approval"] = True
                d["reasons"] = ["REFUND_REVIEW"]
        for i, d in enumerate(decisions):
            if d["proposed_action"]:
                d["proposed_action"].update(
                    correlation=s["correlation"],
                    line=i,
                    references=d["references"],
                    approval_required=d["approval"],
                    preview_only=True,
                )
        return {"decisions": decisions}

    def router(s):
        routes = [d["status"] for d in s["decisions"]]
        for job, d in zip(s["jobs"], s["decisions"], strict=True):
            if d["status"] == "CLARIFICATION_REQUIRED" and d["intent"] != "help":
                req = job["request"]
                carry = {
                    k: req[k] for k in ("item", "color", "size", "sku", "quantity")
                }
                carry["needs_quantity"] = d["reasons"][0] in (
                    "QUANTITY",
                    "DUPLICATE_LINE",
                )
                if d["reasons"][0] in ("MISSING_ORDER", "ORDER_UNKNOWN"):
                    carry["quantity"] = next(
                        r["quantity"]
                        for r in s["requests"]
                        if r["action"] == req["action"]
                    )
                return {
                    "routes": routes,
                    "pending": req["action"],
                    "carry": carry,
                    "order_id": d["order_id"],
                }
        return {"routes": routes}

    def respond(s):
        audit(db, s)
        messages = []
        for d in s["decisions"]:
            prefix = d["intent"].title()
            if d["order_id"]:
                prefix += f" #{d['order_id']}"
            if d["item_id"]:
                prefix += f" · item {d['item_id']}"
            refs = " · ".join(d["references"])
            messages.append(
                f"{prefix} — {d['explanation']} "
                + ("" if principal and d["proposed_action"] else d["next_action"])
                + (f" [{refs}]" if refs else "")
            )
        elapsed = round((perf_counter() - s["started"]) * 1000, 2)
        logger.info(
            json.dumps(
                {
                    "correlation": s["correlation"],
                    "latency_ms": elapsed,
                    "routes": s["routes"],
                }
            )
        )
        return {
            "history": [*s["history"], ("assistant", "\n\n".join(messages))],
            "latency": elapsed,
            "address_ok": False,
            "shipping": 0,
        }

    def timed(name, fn):
        def call(s):
            start = perf_counter()
            try:
                data = fn(s)
            except (
                ValueError,
                KeyError,
                sqlite3.Error,
                psycopg.Error,
                OpenAIError,
                TimeoutError,
                OSError,
            ) as exc:
                if name not in {
                    "orders",
                    "policies",
                    "inventory",
                    "refund",
                    "synthesizer",
                    "business_rules",
                }:
                    raise
                logger.warning(
                    json.dumps(
                        {
                            "correlation": s["correlation"],
                            "node": name,
                            "error": type(exc).__name__,
                        }
                    )
                )
                data = {"failures": {name: type(exc).__name__}}
                if name in {"synthesizer", "business_rules"}:
                    data["jobs"] = [
                        {"evidence": {"clauses": []}} for _ in s["requests"]
                    ]
                if name == "business_rules":
                    data.update(engine({**s, **data}))
            return {
                **data,
                "timings": {name: round((perf_counter() - start) * 1000, 2)},
            }

        return call

    order_graph = subgraph("lookup", lookup, Orders, Advice)
    graph = StateGraph(Advice)
    graph.add_node("context", context)
    for name, fn in [
        ("supervisor", supervisor),
        ("orders", order_graph.invoke),
        ("policies", policies),
        ("inventory", inventory_agent),
        ("refund", refund_agent),
        ("synthesizer", synthesize),
        ("business_rules", engine),
        ("decision_router", router),
        ("response", respond),
    ]:
        graph.add_node(name, timed(name, fn))
    graph.add_node("dispatch", lambda s: {})
    graph.add_edge(START, "context")
    graph.add_edge("context", "supervisor")
    for branch in ["orders", "policies"]:
        graph.add_edge("supervisor", branch)
    graph.add_edge(["orders", "policies"], "dispatch")
    graph.add_conditional_edges("dispatch", evaluate_agents)
    graph.add_edge("inventory", "synthesizer")
    graph.add_edge("refund", "synthesizer")
    graph.add_edge("synthesizer", "business_rules")
    graph.add_edge("business_rules", "decision_router")
    if principal:
        from .actions import create_actions
        from .hitl import process
        from .ledger import read

        def launch(s, config):
            ids = create_actions(db, principal, s, config["configurable"]["thread_id"])
            if ids:
                with ThreadPoolExecutor(max_workers=min(4, len(ids))) as pool:
                    list(pool.map(lambda rid: process(db, rid), ids))
            with db.transaction() as run:
                statuses = [read(run, rid).status for rid in ids]
            return {"action_ids": ids, "routes": statuses or s["routes"]}

        graph.add_node("action_workflows", launch)
        graph.add_edge("decision_router", "action_workflows")
        graph.add_edge("action_workflows", "response")
    else:
        graph.add_edge("decision_router", "response")
    graph.add_edge("response", END)
    return graph.compile(checkpointer=saver)
