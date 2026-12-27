from typing import Literal

from pydantic import BaseModel

Status = Literal[
    "ELIGIBLE",
    "NOT_ELIGIBLE",
    "APPROVAL_REQUIRED",
    "ALTERNATIVE_AVAILABLE",
    "CLARIFICATION_REQUIRED",
    "INSUFFICIENT_POLICY_EVIDENCE",
    "POLICY_CONFLICT",
    "SYSTEM_ERROR",
]


class Decision(BaseModel):
    intent: str
    order_id: str | None
    item_id: str | None
    status: Status
    reasons: list[str]
    references: list[str]
    refund: dict | None
    inventory: dict | None
    next_action: str
    approval: bool
    explanation: str
    proposed_action: dict | None


def money(cents):
    return f"{'-' if cents < 0 else ''}${abs(cents) // 100}.{abs(cents) % 100:02}"


def categories(action, order, manifest):
    if action in ("help", "status"):
        return ["shipping"] if action == "status" else []
    cats = [action]
    if action in ("return", "refund", "exchange"):
        if action != "return":
            cats.append("return")
        if order and order["holiday"]:
            cats.append("holiday")
        days = manifest["holiday" if "holiday" in cats else "return"]["terms"]["days"]
        if order and (order["age"] or 0) > days:
            cats.append("exception")
    return cats


def decide(job, manifest):
    req, order, item = job["request"], job["order"], job["item"]
    action = req["action"]
    ev = job["evidence"]
    stock = job.get("inventory")
    calc = job.get("refund")
    qty = req["quantity"]

    def result(
        status,
        code,
        message,
        next_step="Ask support for help.",
        proposal=False,
        **details,
    ):
        payload = None
        if proposal or status == "APPROVAL_REQUIRED":
            payload = dict(
                intent=action,
                review_reason=code if status == "APPROVAL_REQUIRED" else None,
                order_id=order["id"],
                version=order["version"],
                item_id=item["item_id"] if item else None,
                quantity=qty,
                **details,
            )
        show = code not in {
            "ORDER_UNKNOWN",
            "MISSING_ORDER",
            "SERVICE_FAILURE",
            "HELP",
            "ITEM_UNKNOWN",
            "IDENTITY",
        }
        return Decision(
            intent=action,
            order_id=order["id"] if order else None,
            item_id=item["item_id"] if item else None,
            status=status,
            reasons=[code],
            references=[
                f"{c['policy_id']} v{c['version']} / {c['clause']}"
                for c in ev["clauses"]
            ]
            if show
            else [],
            refund=calc if proposal else None,
            inventory=stock
            if (proposal or code in {"NO_STOCK", "UNKNOWN_VARIANT", "CHOOSE_VARIANT"})
            else None,
            next_action=next_step,
            approval=status == "APPROVAL_REQUIRED",
            explanation=message,
            proposed_action=payload,
        ).model_dump()

    clarify = "CLARIFICATION_REQUIRED"
    deny = "NOT_ELIGIBLE"
    review = "APPROVAL_REQUIRED"
    yes = "ELIGIBLE"
    if action == "help":
        return result(
            clarify,
            "HELP",
            "I can check returns, exchanges, damage, refunds, cancellation and shipping.",
            "Tell me the request and order number.",
        )
    if not req["general"] and not order:
        return result(
            clarify,
            "ORDER_UNKNOWN" if req["order_id"] else "MISSING_ORDER",
            "I cannot verify that order on this account.",
            "Please provide your order number.",
        )
    if (
        not req["general"]
        and not item
        and action not in ("address", "cancel", "status")
    ):
        return result(
            clarify,
            "ITEM_UNKNOWN",
            "Please select a valid item on the order.",
            "Specify an item number, for example item 1.",
        )
    if ev["status"] != "SUFFICIENT":
        reason = ev["status"]
        return result(
            reason,
            reason,
            {
                "POLICY_CONFLICT": "The policy and reviewed rules disagree. A specialist must check them.",
                "INSUFFICIENT_POLICY_EVIDENCE": "I couldn't find enough applicable policy evidence.",
                "SYSTEM_ERROR": "The policy service is unavailable.",
            }[reason],
        )
    if req["general"]:
        return result(
            yes,
            "POLICY_INFORMATION",
            " ".join(
                c["conditions"] + " " + c["exceptions"] + " " + c["approval"]
                for c in ev["clauses"]
            ),
            "Provide an order number for an eligibility check.",
        )
    if action == "status":
        return result(
            yes,
            "ORDER_STATUS",
            f"Order #{order['id']} is {order['status']}.",
            "Ask about a specific change.",
        )
    terms = manifest[action]["terms"]
    status = order["status"]
    if action == "cancel":
        if status in terms["validate"]:
            if order["clear"] is None:
                return result(
                    review,
                    "CHECK_FULFILLMENT",
                    "Fulfillment must confirm the order can still be stopped.",
                )
            if not order["clear"]:
                return result(deny, "LOCKED", "Fulfillment has locked this order.")
        elif status not in terms["allowed"]:
            return result(
                deny, "CANCEL_STATUS", f"A {status.lower()} order cannot be cancelled."
            )
        return result(
            yes,
            "CANCEL_ALLOWED",
            "This order qualifies for cancellation.",
            "Request cancellation through support.",
            True,
        )
    if action == "address":
        if not order["verified"]:
            return result(
                deny, "IDENTITY", "The account identity could not be verified."
            )
        if (
            status not in terms["allowed"]
            or order["clear"] is False
            or order["age_hours"] is None
            or order["age_hours"] >= terms["cutoff_hours"]
        ):
            return result(
                deny,
                "CUTOFF",
                "The fulfillment cutoff has passed or cannot be verified.",
            )
        if not req.get("address_ok"):
            return result(
                clarify,
                "ADDRESS_FORMAT",
                "I need a valid US address.",
                "Use a fictional address like 72 Park Ave, Seattle, WA 98101.",
            )
        diff = req["shipping"] - order["shipping"]
        if diff:
            return result(
                review,
                "SHIPPING_CHANGE",
                f"Shipping changes by {money(diff)}.",
                "Confirm the recalculated charge separately.",
                True,
                shipping_delta=diff,
            )
        return result(
            yes,
            "ADDRESS_ALLOWED",
            "A shipping address change is permitted.",
            "Provide the address again through a verified channel.",
            True,
        )
    base = terms if action == "damage" else manifest["return"]["terms"]
    if status not in base["statuses"] or order["age"] is None:
        return result(
            deny,
            "NOT_DELIVERED",
            f"This order is marked {status}. A delivered item is required.",
        )
    remaining = item["quantity"] - item["returned"]
    if remaining <= 0:
        return result(deny, "ALREADY_RETURNED", "All units have already been returned.")
    if not 0 < qty <= remaining:
        return result(
            clarify,
            "QUANTITY",
            f"Only {remaining} units remain returnable.",
            "Provide a valid quantity.",
        )
    if item["final"] and base.get("exclude_final"):
        return result(deny, "FINAL_SALE", "This item is final sale.")
    days = (
        manifest["holiday"]["terms"]["days"]
        if order["holiday"] and action != "damage"
        else base["days"]
    )
    if order["age"] > days:
        late = action != "damage" and manifest["exception"]["terms"]["late_review"]
        return result(
            review if late else deny,
            "WINDOW_EXPIRED",
            f"The {days}-day window has closed.",
            "Ask support for an exception review."
            if late
            else "Contact support about the damage.",
        )
    if action in ("exchange", "damage"):
        if stock["same"] and action == "exchange":
            return result(
                clarify,
                "CHOOSE_VARIANT",
                "Choose a different size or color.",
                "Specify a replacement size, color or SKU.",
            )
        if not stock["available"]:
            return result(
                "ALTERNATIVE_AVAILABLE"
                if action == "exchange" or stock["alternatives"]
                else deny,
                "NO_STOCK" if stock["known"] else "UNKNOWN_VARIANT",
                "That replacement is unavailable.",
                "Choose a listed variant or request a return."
                if action == "exchange"
                else "Ask support about a replacement.",
            )
        needs = terms.get("review", False) or bool(stock["difference"])
        return result(
            review if needs else yes,
            "DAMAGE_REVIEW" if action == "damage" else "IN_STOCK",
            f"{stock['requested']} is available. Price difference {money(stock['difference'])}.",
            "Provide damage photos for review."
            if action == "damage"
            else "Confirm the variant and price with support.",
            True,
            sku=stock["requested"],
            difference=stock["difference"],
        )
    if action == "refund":
        if not calc["estimated"]:
            return result(
                deny, "NO_BALANCE", "There is no remaining refundable amount."
            )
        if req.get("alternative_method") and terms["method"] == "original":
            return result(
                deny, "PAYMENT_METHOD", "Only the original payment method is supported."
            )
        return result(
            review if calc["approval"] else yes,
            "REFUND_REVIEW" if calc["approval"] else "REFUND_ESTIMATE",
            f"Estimated refund {money(calc['estimated'])} {calc['currency']} to the {calc['method']} payment method.",
            "Request human review." if calc["approval"] else "Confirm through support.",
            True,
            estimate=calc,
        )
    return result(
        yes,
        "RETURN_WINDOW",
        f"This item is within the {days}-day return window.",
        "Request a return through support.",
        True,
    )
