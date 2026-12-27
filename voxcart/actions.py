"""Build and reprice independently reviewable actions from Phase 2 jobs."""

import json
import re
from copy import deepcopy
from datetime import timedelta

from .approval import ApprovalRequest, Route, authorize, evaluate, now, uid
from .commerce import commerce, facts, inventory, refund
from .decisions import decide
from .knowledge import rules
from .ledger import audit, controls, enqueue, move, save, versions


def prepare_job(job, manifest):
    job = deepcopy(job)
    req = job["request"]
    job["cutoff"] = manifest["address"]["terms"]["cutoff_hours"]
    job["refund_limit"] = manifest["refund"]["terms"]["limit"]
    req["partial"] = bool(re.search(r"\bpartial\b", req["question"], re.IGNORECASE))
    req["dispute"] = bool(
        re.search(r"\b(dispute|challenge|appeal)\b", req["question"], re.IGNORECASE)
    )
    req.pop("question")
    return job


def payload(d, job):
    result = dict(d.get("proposed_action") or {})
    req = job["request"]
    if req["action"] == "address":
        result.update(destination=req["destination"], shipping=req["shipping"])
    if req["action"] == "refund" and job.get("refund"):
        result["estimate"] = job["refund"]
    if req["action"] in ("exchange", "damage") and job.get("inventory"):
        result["sku"] = job["inventory"]["requested"]
    return {
        k: v
        for k, v in result.items()
        if k
        not in {
            "line",
            "references",
            "preview_only",
            "correlation",
            "approval_required",
        }
    }


def create_actions(db, user, state, conversation):
    authorize(user, "CUSTOMER")
    if user.customer != state["customer"] or conversation not in db.threads(
        user.customer
    ):
        raise PermissionError("Wrong customer")
    created = []
    with db.transaction(write=True) as run:
        cfg = controls(run)
        for i, (d, source) in enumerate(
            zip(state["decisions"], state["jobs"], strict=True)
        ):
            if not d["order_id"] or d["intent"] not in {
                "return",
                "refund",
                "exchange",
                "damage",
                "address",
                "cancel",
            }:
                continue
            job = prepare_job(source, state["manifest"])
            req = job["request"]
            route, reasons, role = evaluate(d, job, cfg, dispute=req["dispute"])
            if route in (Route.INFO, Route.BLOCK):
                run(
                    """INSERT INTO audit_events(id,event,at,actor_type,actor_id,correlation_id,thread_id,order_id,metadata)
                    VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                    state["correlation"] + "-" + str(i),
                    "ELIGIBILITY_EVALUATED",
                    now().isoformat(),
                    user.role,
                    user.id,
                    state["correlation"],
                    conversation,
                    d["order_id"],
                    json.dumps({"reasons": reasons}),
                )
                continue
            if req["quantity"] < 1:
                continue
            policy = state["manifest"][d["intent"]]
            stamp = now()
            investigation = route == Route.INVESTIGATE
            if "WINDOW_EXPIRED" in reasons and d["intent"] != "return":
                investigation = True
            r = ApprovalRequest(
                id=uid(),
                thread_id=uid(),
                conversation_id=conversation,
                correlation_id=state["correlation"],
                customer_id=state["customer"],
                order_id=d["order_id"],
                item_id=d["item_id"],
                transaction_type=d["intent"],
                proposed_action=payload(d, job),
                quantity=req["quantity"],
                estimated_refund=(job.get("refund") or {}).get("estimated", 0),
                currency=state["manifest"]["refund"]["terms"]["currency"],
                reasons=reasons,
                policy_id=policy["id"],
                policy_version=policy["version"],
                clause=policy["clause"],
                eligibility=d,
                evidence=[],
                required_role=role,
                priority="HIGH" if role == "SUPPORT_MANAGER" else "NORMAL",
                created_at=stamp.isoformat(),
                expires_at=(stamp + timedelta(hours=cfg.ttl_hours)).isoformat(),
                idempotency_key=uid(),
                controls=cfg,
                job=job,
                investigation=investigation,
            )
            inserted = run(
                """INSERT INTO approval_requests VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(correlation_id,position) DO NOTHING""",
                r.id,
                r.thread_id,
                conversation,
                r.correlation_id,
                i,
                r.customer_id,
                r.order_id,
                r.transaction_type,
                r.priority,
                r.created_at,
                r.expires_at,
                1,
                r.status,
                r.execution_status,
                None,
                r.model_dump_json(),
            ).rowcount
            if inserted:
                for event in (
                    "CUSTOMER_REQUEST_RECEIVED",
                    "INTENT_IDENTIFIED",
                    "ORDER_VALIDATED",
                    "POLICY_RETRIEVED",
                    "ELIGIBILITY_EVALUATED",
                    "ACTION_PROPOSED",
                ):
                    audit(
                        run,
                        r,
                        event,
                        user if event == "CUSTOMER_REQUEST_RECEIVED" else None,
                        route=route.value,
                        reasons=reasons,
                    )
                move(run, r, "CUSTOMER_CONFIRMATION_PENDING", "CONFIRMATION_REQUESTED")
                enqueue(run, r)
            created.append(
                run(
                    "SELECT id FROM approval_requests WHERE correlation_id=? AND position=?",
                    r.correlation_id,
                    i,
                ).fetchone()[0]
            )
    return created


def remaining(run, stock, quantity):
    reserved = run(
        "SELECT COALESCE(SUM(quantity),0) FROM inventory_reservations WHERE sku=?",
        stock["requested"].lower(),
    ).fetchone()[0]
    stock["atp"] = max(0, stock["atp"] - reserved)
    stock["available"] = stock["available"] and stock["atp"] >= quantity


def recalculate(run, r, change=None):
    manifest = rules()
    if controls(run) != r.controls or r.controls.versions != versions():
        raise ValueError("Policy changed")
    job = deepcopy(r.job)
    req = job["request"]
    row = run(
        "SELECT body,version FROM vc_orders WHERE id=? AND customer=?",
        r.order_id,
        r.customer_id,
    ).fetchone()
    if not row:
        raise ValueError("Ownership changed")
    raw = dict(json.loads(row[0]), version=row[1])
    order = facts(raw, r.customer_id, commerce(), manifest, action=r.transaction_type)
    old = job["order"]
    item = next((i for i in order["items"] if i["item_id"] == r.item_id), None)
    if (
        any(
            order[k] != old[k]
            for k in (
                "id",
                "status",
                "verified",
                "clear",
                "region",
                "holiday",
                "shipping",
                "age_hours",
            )
        )
        or item != job["item"]
    ):
        raise ValueError("Order changed")
    # Permit unrelated lines on the same order to complete independently.
    if order["version"] != old["version"] and (
        not item or len(order["items"]) == 1 or order["items"] == old["items"]
    ):
        raise ValueError("Stale order version")
    job["order"] = order
    if change:
        if not item or not change.model_dump(exclude_none=True):
            raise ValueError("Missing item adjustment")
        if change.quantity:
            req["quantity"] = change.quantity
        if change.amount:
            if r.transaction_type != "refund":
                raise ValueError("Only refunds have amounts")
            req["adjustment"] = change.amount
        if change.sku:
            if r.transaction_type != "exchange":
                raise ValueError("Only exchanges can change variants")
            req.update(sku=change.sku, size="", color="")
    if r.transaction_type in {"exchange", "damage"}:
        stock = inventory(item, req, manifest["exchange"]["terms"])
        remaining(run, stock, req["quantity"])
        if not stock["available"] or stock["atp"] < req["quantity"]:
            raise ValueError("No remaining stock")
        job["inventory"] = stock
    if r.transaction_type == "refund":
        calc = refund(item, req["quantity"], manifest["refund"]["terms"])
        amount = req.get("adjustment", calc["estimated"])
        if not 0 < amount <= calc["estimated"] or req.get("alternative_method"):
            raise ValueError("Invalid refund")
        calc["estimated"] = amount
        job["refund"] = calc
    d = decide(job, manifest)
    if (
        not d["proposed_action"]
        or r.investigation
        or ("WINDOW_EXPIRED" in d["reasons"] and r.transaction_type != "return")
    ):
        raise ValueError("Ineligible action")
    _, reasons, role = evaluate(d, job, r.controls, True, req["dispute"])
    if "REFUND_REVIEW" in r.reasons and "REFUND_REVIEW" not in reasons:
        reasons.append("REFUND_REVIEW")
        role = "SUPPORT_MANAGER"
    return raw, job, d, sorted(reasons), role


def revise(run, r, change=None):
    _, job, d, reasons, role = recalculate(run, r, change)
    r.job = job
    r.eligibility = d
    r.proposed_action = payload(d, job)
    r.quantity = job["request"]["quantity"]
    r.estimated_refund = (job.get("refund") or {}).get("estimated", 0)
    r.reasons = reasons
    r.required_role = role or r.required_role
    r.priority = "HIGH" if r.required_role == "SUPPORT_MANAGER" else "NORMAL"
    r.version += 1
    r.assigned = None
    r.idempotency_key = uid()
    save(run, r)
