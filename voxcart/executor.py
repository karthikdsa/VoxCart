"""Controlled executor. The local mock API and its receipt share a transaction."""

import json
from datetime import datetime

from .actions import payload, recalculate
from .approval import ApprovalDecision, authorize, directory, now, uid
from .decisions import categories, money
from .knowledge import rules
from .ledger import audit, expire, lock, move, read
from .retrieval import policy_graph
from .review import check_reviewer


def verify(run, r):
    if (
        r.status != "EXECUTION_PENDING"
        or not r.confirmed
        or r.investigation
        or not r.idempotency_key
    ):
        raise PermissionError("Execution denied")
    row = run(
        """SELECT payload FROM customer_confirmations WHERE request_id=? AND version=? AND customer=? AND accepted=1""",
        r.id,
        r.version,
        r.customer_id,
    ).fetchone()
    if not row or json.loads(row[0]) != r.proposed_action:
        raise PermissionError("Unconfirmed terms")
    if r.required_role:
        row = run(
            "SELECT body FROM approval_decisions WHERE request_id=? AND version=?",
            r.id,
            r.version,
        ).fetchone()
        if not row:
            raise PermissionError("Missing decision")
        decision = ApprovalDecision.model_validate_json(row[0])
        reviewer = next(
            (u for u in directory().values() if u.id == decision.reviewer_id), None
        )
        if (
            not reviewer
            or decision.request_id != r.id
            or decision.version != r.version
            or decision.decision != "APPROVED"
            or decision.reviewer_role != reviewer.role
        ):
            raise PermissionError("Invalid decision")
        check_reviewer(reviewer, r)


def current_policy(db, r):
    m = rules()
    j = r.job
    req = dict(
        j["request"],
        categories=categories(r.transaction_type, j["order"], m),
        question=r.transaction_type,
        region=j["order"]["region"],
        product=j["item"]["product"] if j["item"] else "*",
    )
    evidence = policy_graph(db).invoke({"request": req, "manifest": m})["evidence"]
    return (
        evidence["status"] == "SUFFICIENT"
        and m[r.transaction_type]["version"] == r.policy_version
    )


def revalidate(run, r, valid):
    verify(run, r)
    raw, job, d, reasons, role = recalculate(run, r)
    fresh = payload(d, job)
    fresh["version"] = r.proposed_action["version"]
    if (
        not valid
        or reasons != r.reasons
        or (role and not r.required_role)
        or (role == "SUPPORT_MANAGER" and role != r.required_role)
    ):
        raise ValueError("Review requirements changed")
    if fresh != r.proposed_action or job["request"]["quantity"] != r.quantity:
        raise ValueError("Terms changed")
    if (
        r.transaction_type == "cancel"
        and job["order"]["status"] == "Processing"
        and job["order"]["clear"] is not True
    ):
        raise ValueError("Fulfillment has not cleared cancellation")
    if r.transaction_type == "address" and not r.proposed_action.get("destination"):
        raise ValueError("Missing destination")
    if r.transaction_type == "refund":
        item = job["item"]
        if (
            not r.estimated_refund
            == job["refund"]["estimated"]
            <= item["paid"] - item["prior"]
        ):
            raise ValueError("Refund balance changed")
        line = raw["items"][int(r.item_id) - 1] if raw.get("items") else raw
        if line.get("inspected", 0) < r.quantity:
            raise ValueError("Receipt and inspection required")
    if r.transaction_type == "damage" and not r.evidence:
        raise ValueError("Evidence missing")
    if now() >= datetime.fromisoformat(r.expires_at):
        raise ValueError("Expired")
    return raw, job


def commerce_api(run, r, raw, job):
    """Mock order, return, refund, exchange, replacement and inventory endpoints."""
    kind = r.transaction_type
    version = raw.pop("version")
    line = raw["items"][int(r.item_id) - 1] if r.item_id and raw.get("items") else raw
    ref = kind.upper() + "-" + uid()[:12]
    if kind == "cancel":
        raw["status"] = "Cancelled"
    elif kind == "address":
        raw.pop("address", None)
        raw.update(
            destination=r.proposed_action["destination"],
            shipping=r.proposed_action["shipping"],
        )
    elif kind == "return":
        line["awaiting_receipt"] = line.get("awaiting_receipt", 0) + r.quantity
    elif kind == "refund":
        line["prior"] = job["item"]["prior"] + r.estimated_refund
        line["inspected"] -= r.quantity
        line["returned"] = line.get("returned", 0) + r.quantity
    elif kind in {"damage", "exchange"}:
        run(
            "INSERT INTO inventory_reservations VALUES (?,?,?)",
            r.id,
            job["inventory"]["requested"].lower(),
            r.quantity,
        )
        line["returned"] = line.get("returned", 0) + r.quantity
    else:
        raise ValueError("Unsupported transaction")
    if not run(
        "UPDATE vc_orders SET version=version+1,body=? WHERE customer=? AND id=? AND version=?",
        json.dumps(raw),
        r.customer_id,
        r.order_id,
        version,
    ).rowcount:
        raise ValueError("Concurrent order update")
    result = {
        "operation": kind,
        "quantity": r.quantity,
        "amount": r.estimated_refund,
        "sku": r.proposed_action.get("sku"),
    }
    run(
        "INSERT INTO transaction_executions VALUES (?,?,?,?,?,?)",
        r.idempotency_key,
        r.id,
        r.version,
        ref,
        json.dumps(result),
        now().isoformat(),
    )
    return ref


def execute(db, rid):
    with db.transaction() as run:
        r = read(run, rid)
    if r.status != "EXECUTION_PENDING":
        return r.reference
    valid = current_policy(db, r)
    try:
        with db.transaction(write=True) as run:
            r = lock(db, run, rid)
            if r.status != "EXECUTION_PENDING" or expire(run, r):
                return r.reference
            if db.pg:
                run("SELECT id FROM vc_orders WHERE id=? FOR UPDATE", r.order_id)
                run("SELECT id FROM approval_controls WHERE id=1 FOR UPDATE")
            try:
                raw, job = revalidate(run, r, valid)
            except (ValueError, PermissionError, KeyError):
                r.execution_status = "STOPPED"
                move(
                    run,
                    r,
                    "REAPPROVAL_REQUIRED",
                    "TRANSACTION_EXECUTION_FAILED",
                    "Conditions changed or a prerequisite is missing. Check receipt, stock and eligibility before submitting again.",
                    error="REVALIDATION_FAILED",
                )
                return None
            audit(run, r, "BUSINESS_RULES_REVALIDATED")
            r.execution_status = "EXECUTING"
            move(run, r, "EXECUTING", "TRANSACTION_EXECUTION_STARTED")
            r.reference = commerce_api(run, r, raw, job)
            complete(run, r)
            return r.reference
    except (TimeoutError, ValueError) as error:
        # No external retry. A mock receipt is definitive because both writes are atomic.
        with db.transaction(write=True) as run:
            r = lock(db, run, rid)
            row = run(
                "SELECT reference FROM transaction_executions WHERE idempotency_key=? AND request_id=?",
                r.idempotency_key,
                r.id,
            ).fetchone()
            if row:
                return row[0]
            if r.status == "EXECUTION_PENDING":
                r.execution_status = "FAILED"
                audit(run, r, "TRANSACTION_EXECUTION_STARTED")
                move(
                    run,
                    r,
                    "EXECUTION_FAILED",
                    "TRANSACTION_EXECUTION_FAILED",
                    "Transaction failed. Contact support before retrying.",
                    error=type(error).__name__,
                )
            return None


def complete(run, r):
    r.execution_status = "COMPLETED"
    note = {
        "return": "Return opened. Refunds require receipt, inspection and a separate request.",
        "exchange": "Exchange opened and replacement reserved.",
        "damage": "Replacement reserved.",
        "cancel": "Order cancelled.",
        "address": "Shipping destination updated.",
        "refund": f"Simulated refund of {money(r.estimated_refund)} initiated.",
    }[r.transaction_type]
    move(
        run,
        r,
        "COMPLETED",
        "TRANSACTION_EXECUTION_COMPLETED",
        f"{note} Reference {r.reference}.",
    )


def inspect_return(db, user, rid):
    """Record simulated warehouse receipt and inspection exactly once."""
    authorize(user, "ADMIN")
    with db.transaction(write=True) as run:
        r = lock(db, run, rid)
        if (
            r.status != "COMPLETED"
            or r.transaction_type != "return"
            or run(
                "SELECT id FROM audit_events WHERE request_id=? AND event='RETURN_INSPECTED'",
                rid,
            ).fetchone()
        ):
            raise ValueError("No pending return")
        body, version = run(
            "SELECT body,version FROM vc_orders WHERE id=? AND customer=?",
            r.order_id,
            r.customer_id,
        ).fetchone()
        raw = json.loads(body)
        line = raw["items"][int(r.item_id) - 1] if raw.get("items") else raw
        if line.get("awaiting_receipt", 0) < r.quantity:
            raise ValueError("Invalid receipt")
        line["awaiting_receipt"] -= r.quantity
        line["inspected"] = line.get("inspected", 0) + r.quantity
        if not run(
            "UPDATE vc_orders SET body=?,version=version+1 WHERE id=? AND version=?",
            json.dumps(raw),
            r.order_id,
            version,
        ).rowcount:
            raise ValueError("Stale receipt")
        audit(run, r, "RETURN_INSPECTED", user)
