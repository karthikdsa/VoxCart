"""Only authenticated server-side commands can advance a request."""

import json

from .actions import revise
from .approval import (
    REVIEWABLE,
    ApprovalDecision,
    Modification,
    authorize,
    directory,
    now,
)
from .context import prepare
from .ledger import allowed, audit, enqueue, expire, lock, move, save


def check_reviewer(user, r):
    authorize(user, "SUPPORT_MANAGER", "SUPPORT_AGENT")
    if not allowed(user, r) or user.id == r.customer_id or not r.required_role:
        raise PermissionError("Reviewer is not authorized for this request")


def assign(db, user, rid, version, reviewer):
    authorize(user, "ADMIN")
    target = next((p for p in directory().values() if p.id == reviewer), None)
    if not target or target.role not in {"SUPPORT_AGENT", "SUPPORT_MANAGER"}:
        raise PermissionError("Unknown reviewer")
    with db.transaction(write=True) as run:
        r = lock(db, run, rid)
        if r.status not in REVIEWABLE or r.version != version:
            raise ValueError("Stale request")
        if expire(run, r):
            return
        r.assigned = target.id
        check_reviewer(target, r)
        if r.status == "PENDING_APPROVAL":
            move(run, r, "IN_REVIEW", "REVIEW_STARTED", user=user)
        save(run, r)
        audit(run, r, "REVIEWER_ASSIGNED", user, reviewer=target.id)
        enqueue(run, r)


def confirmation(run, r, user, accepted):
    run(
        "INSERT INTO customer_confirmations VALUES (?,?,?,?,?,?)",
        r.id,
        r.version,
        r.customer_id,
        int(accepted),
        now().isoformat(),
        json.dumps(r.proposed_action, sort_keys=True),
    )
    r.confirmed = accepted
    audit(run, r, "CUSTOMER_CONFIRMED" if accepted else "CUSTOMER_DECLINED", user)


def customer(db, user, rid, version, *, accept=True, information=""):
    authorize(user, "CUSTOMER")
    with db.transaction(write=True) as run:
        r = lock(db, run, rid)
        if not allowed(user, r):
            raise PermissionError("Not your request")
        if r.version != version or r.status not in {
            "CUSTOMER_CONFIRMATION_PENDING",
            "ADDITIONAL_INFORMATION_REQUIRED",
        }:
            raise ValueError("Stale confirmation")
        if expire(run, r):
            return
        detail = prepare(r.customer_id, information[:500])["text"]
        if r.status == "ADDITIONAL_INFORMATION_REQUIRED":
            if not detail or accept is not True:
                raise ValueError("Provide supporting information")
            old = r.proposed_action
            try:
                if r.investigation:
                    r.version += 1
                else:
                    revise(run, r)
                if old != r.proposed_action:
                    raise ValueError("Terms changed")
            except ValueError:
                move(
                    run,
                    r,
                    "REAPPROVAL_REQUIRED",
                    "REVALIDATION_FAILED",
                    "Conditions changed. Please submit a new request.",
                )
                enqueue(run, r)
                return
            r.evidence.append(detail)
            confirmation(run, r, user, True)
            move(
                run,
                r,
                "PENDING_APPROVAL",
                "APPROVAL_REQUEST_CREATED",
                "Information received. Waiting for review.",
                user,
            )
        else:
            if type(accept) is not bool:
                raise ValueError("Invalid decision")
            if detail:
                r.evidence.append(detail)
            confirmation(run, r, user, accept)
            if not accept:
                move(
                    run,
                    r,
                    "REJECTED",
                    "REQUEST_CANCELLED",
                    "Declined. No changes were made.",
                    user,
                )
            elif r.required_role:
                move(
                    run,
                    r,
                    "PENDING_APPROVAL",
                    "APPROVAL_REQUEST_CREATED",
                    "Submitted for staff review.",
                    user,
                )
            else:
                r.execution_status = "PENDING"
                move(run, r, "EXECUTION_PENDING", "EXECUTION_QUEUED", user=user)
        enqueue(run, r)


def decide_request(db, user, rid, version, outcome, comments="", modified=None):
    authorize(user, "SUPPORT_MANAGER", "SUPPORT_AGENT")
    with db.transaction(write=True) as run:
        r = lock(db, run, rid)
        check_reviewer(user, r)
        if r.version != version or r.status not in REVIEWABLE or not r.confirmed:
            raise ValueError("Decision already recorded or stale")
        if expire(run, r):
            return
        comments = prepare(r.customer_id, comments)["text"]
        if not comments and (
            outcome != "APPROVED"
            or "WINDOW_EXPIRED" in r.reasons
            or r.transaction_type == "damage"
        ):
            raise ValueError("Reviewer comments are required")
        if (outcome == "MODIFIED") != (modified is not None):
            raise ValueError("Supply changes only for modification")
        decision = ApprovalDecision(
            request_id=r.id,
            decision=outcome,
            reviewer_id=user.id,
            reviewer_role=user.role,
            comments=comments,
            modified_action=Modification.model_validate(modified)
            if modified is not None
            else None,
            decided_at=now().isoformat(),
            version=version,
        )
        if r.investigation and outcome in {"APPROVED", "MODIFIED"}:
            raise PermissionError(
                "Investigation cannot authorize a restricted transaction"
            )
        if r.status == "PENDING_APPROVAL":
            r.assigned = user.id
            move(run, r, "IN_REVIEW", "REVIEWER_ASSIGNED", user=user)
        run(
            "INSERT INTO approval_decisions VALUES (?,?,?,?,?,?)",
            rid,
            version,
            outcome,
            user.id,
            decision.decided_at,
            decision.model_dump_json(),
        )
        if outcome == "REJECTED":
            move(
                run,
                r,
                "REJECTED",
                "APPROVAL_REJECTED",
                f"Staff declined this request. {comments} Contact support to discuss alternatives.",
                user,
            )
        elif outcome == "MORE_INFORMATION_REQUIRED":
            move(
                run,
                r,
                "ADDITIONAL_INFORMATION_REQUIRED",
                "ADDITIONAL_INFORMATION_REQUESTED",
                comments,
                user,
            )
        elif outcome == "MODIFIED":
            move(run, r, "MODIFIED", "APPROVAL_MODIFIED", user=user)
            revise(run, r, decision.modified_action)
            if user.role == "SUPPORT_AGENT" and r.required_role != "SUPPORT_AGENT":
                raise PermissionError("Manager required for these changes")
            r.confirmed = False
            move(
                run,
                r,
                "CUSTOMER_CONFIRMATION_PENDING",
                "CONFIRMATION_REQUESTED",
                f"Terms updated. {comments} Please review and confirm again.",
                user,
            )
        else:
            if (
                r.transaction_type == "refund"
                and r.job["request"].get("partial")
                and not r.job["request"].get("adjustment")
                and r.quantity == r.job["item"]["quantity"]
            ):
                raise ValueError("Modify the partial amount before approval")
            if r.transaction_type == "damage" and not r.evidence:
                raise ValueError("Request damage evidence first")
            move(
                run,
                r,
                "APPROVED",
                "APPROVAL_APPROVED",
                "Staff approved your request.",
                user,
            )
            r.execution_status = "PENDING"
            move(run, r, "EXECUTION_PENDING", "EXECUTION_QUEUED")
        enqueue(run, r)
