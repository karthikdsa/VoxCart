"""Phase 3 authority boundary. Monetary amounts are integer cents."""

import json
import os
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

Role = Literal["CUSTOMER", "SUPPORT_AGENT", "SUPPORT_MANAGER", "ADMIN"]
Outcome = Literal["APPROVED", "REJECTED", "MODIFIED", "MORE_INFORMATION_REQUIRED"]


def now():
    return datetime.now(UTC)


def uid():
    return str(uuid4())


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Principal(Strict):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    role: Role
    customer: str | None = None


def directory():
    accounts = {
        sub: Principal.model_validate(record)
        for sub, record in json.loads(os.getenv("VOXCART_ACCOUNTS", "{}")).items()
    }
    if len({u.id for u in accounts.values()}) != len(accounts) or any(
        (u.role == "CUSTOMER") != bool(u.customer) for u in accounts.values()
    ):
        raise PermissionError("Invalid account configuration")
    return accounts


def authenticate(claims):
    issuer = os.getenv("VOXCART_ISSUER")
    if (
        not issuer
        or claims.get("iss") != issuer
        or float(claims.get("exp", 0)) <= now().timestamp()
    ):
        raise PermissionError("Invalid session")
    user = directory().get(claims.get("sub"))
    if not user:
        raise PermissionError("Account unavailable")
    return user


def authorize(user, *roles):
    if user.role not in roles or user not in directory().values():
        raise PermissionError("Access denied")


class Controls(Strict):
    revision: int = Field(default=1, ge=1)
    exchange_limit: int = Field(default=25000, ge=0)
    agent_limit: int = Field(default=25000, ge=0)
    cutoff_margin: int = Field(default=1, ge=0)
    ttl_hours: int = Field(default=24, gt=0, le=720)
    risk_categories: list[str] = Field(default_factory=list)
    versions: dict[str, int]


class Route(StrEnum):
    AUTO = "AUTO_EXECUTION_ALLOWED"
    CONFIRM = "CUSTOMER_CONFIRMATION_REQUIRED"
    REVIEW = "HUMAN_APPROVAL_REQUIRED"
    INFO = "ADDITIONAL_INFORMATION_REQUIRED"
    BLOCK = "ACTION_REJECTED"
    INVESTIGATE = "MANUAL_INVESTIGATION_REQUIRED"


class ApprovalRequest(Strict):
    id: str
    thread_id: str
    conversation_id: str
    correlation_id: str
    customer_id: str
    order_id: str
    item_id: str | None
    transaction_type: Literal[
        "return", "exchange", "refund", "cancel", "damage", "address"
    ]
    proposed_action: dict
    quantity: int = Field(gt=0)
    estimated_refund: int = Field(ge=0)
    currency: str
    reasons: list[str]
    policy_id: str
    policy_version: int
    clause: str
    eligibility: dict
    evidence: list[str]
    confirmed: bool = False
    required_role: Role | None
    priority: Literal["NORMAL", "HIGH"]
    created_at: str
    expires_at: str
    version: int = 1
    idempotency_key: str
    controls: Controls
    job: dict
    status: str = "DRAFT"
    execution_status: str = "NOT_STARTED"
    assigned: str | None = None
    message: str = ""
    reference: str | None = None
    investigation: bool = False


class Modification(Strict):
    amount: int | None = Field(default=None, gt=0)
    quantity: int | None = Field(default=None, gt=0)
    sku: str | None = Field(default=None, min_length=1, max_length=64)


class ApprovalDecision(Strict):
    request_id: str
    decision: Outcome
    reviewer_id: str
    reviewer_role: Role
    comments: str = Field(max_length=500)
    modified_action: Modification | None = None
    decided_at: str
    version: int = Field(gt=0)


TRANSITIONS = {
    "DRAFT": {"CUSTOMER_CONFIRMATION_PENDING", "REJECTED"},
    "CUSTOMER_CONFIRMATION_PENDING": {
        "PENDING_APPROVAL",
        "EXECUTION_PENDING",
        "REJECTED",
        "EXPIRED",
    },
    "PENDING_APPROVAL": {"IN_REVIEW", "EXPIRED"},
    "IN_REVIEW": {
        "APPROVED",
        "REJECTED",
        "MODIFIED",
        "ADDITIONAL_INFORMATION_REQUIRED",
        "EXPIRED",
    },
    "MODIFIED": {"CUSTOMER_CONFIRMATION_PENDING", "REAPPROVAL_REQUIRED", "EXPIRED"},
    "ADDITIONAL_INFORMATION_REQUIRED": {
        "PENDING_APPROVAL",
        "REAPPROVAL_REQUIRED",
        "EXPIRED",
    },
    "APPROVED": {"EXECUTION_PENDING", "EXPIRED"},
    "EXECUTION_PENDING": {
        "EXECUTING",
        "REAPPROVAL_REQUIRED",
        "EXPIRED",
        "EXECUTION_FAILED",
    },
    "EXECUTING": {"COMPLETED", "EXECUTION_FAILED", "REAPPROVAL_REQUIRED"},
}
REVIEWABLE = {"PENDING_APPROVAL", "IN_REVIEW"}
WAITING = REVIEWABLE | {
    "CUSTOMER_CONFIRMATION_PENDING",
    "ADDITIONAL_INFORMATION_REQUIRED",
}


def evaluate(d, job, controls, confirmed=False, dispute=False):
    """Apply stricter local controls after Phase 2. A dispute cannot unlock a denial."""
    action = d["intent"]
    if d["status"] == "POLICY_CONFLICT" or (dispute and not d["proposed_action"]):
        return (
            Route.INVESTIGATE,
            ["POLICY_CONFLICT" if d["status"] == "POLICY_CONFLICT" else "DISPUTE"],
            "SUPPORT_MANAGER",
        )
    if d["status"] == "CLARIFICATION_REQUIRED":
        return Route.INFO, d["reasons"], None
    if not d["proposed_action"] or d["status"] not in {"ELIGIBLE", "APPROVAL_REQUIRED"}:
        return Route.BLOCK, d["reasons"], None
    order, item, req = job["order"], job["item"], job["request"]
    reasons = list(d["reasons"]) if d["approval"] else []
    if action == "cancel" and order["status"] == "Processing":
        reasons.append("FULFILLMENT_STARTED")
    if (
        action == "address"
        and order["age_hours"] >= job["cutoff"] - controls.cutoff_margin
    ):
        reasons.append("NEAR_CUTOFF")
    value = 0
    if item:
        value = item["unit"] * req["quantity"]
        if item["product"] in controls.risk_categories:
            reasons.append("CATEGORY_RISK")
    if action == "exchange":
        value += (job.get("inventory") or {}).get("difference") or 0
        if value > controls.exchange_limit:
            reasons.append("HIGH_EXCHANGE")
    if action == "address":
        value = abs(req["shipping"] - order["shipping"])
    if action == "refund":
        value = (job.get("refund") or {}).get("estimated", 0)
        if (
            req["quantity"] < item["quantity"] - item["returned"]
            or req.get("adjustment")
            or req.get("partial")
        ):
            reasons.append("PARTIAL_REFUND")
        if value > job["refund_limit"]:
            reasons.append("REFUND_REVIEW")
    if dispute:
        reasons.append("DISPUTE")
    if reasons:
        manager = value > controls.agent_limit or bool(
            set(reasons)
            & {
                "WINDOW_EXPIRED",
                "REFUND_REVIEW",
                "HIGH_EXCHANGE",
                "DISPUTE",
                "CATEGORY_RISK",
            }
        )
        role = "SUPPORT_MANAGER" if manager else "SUPPORT_AGENT"
    else:
        role = None
    route = Route.CONFIRM if not confirmed else Route.REVIEW if role else Route.AUTO
    return route, sorted(set(reasons)), role
