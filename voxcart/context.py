import re

from .intent import classify
from .knowledge import rules

STATES = {
    "AL",
    "AK",
    "AZ",
    "AR",
    "CA",
    "CO",
    "CT",
    "DE",
    "FL",
    "GA",
    "HI",
    "ID",
    "IL",
    "IN",
    "IA",
    "KS",
    "KY",
    "LA",
    "ME",
    "MD",
    "MA",
    "MI",
    "MN",
    "MS",
    "MO",
    "MT",
    "NE",
    "NV",
    "NH",
    "NJ",
    "NM",
    "NY",
    "NC",
    "ND",
    "OH",
    "OK",
    "OR",
    "PA",
    "RI",
    "SC",
    "SD",
    "TN",
    "TX",
    "UT",
    "VT",
    "VA",
    "WA",
    "WV",
    "WI",
    "WY",
    "DC",
}
NUMBER = r"(?:#|order\s*(?:number|id)?\s*#?|vc-?)\s*(\d{4,})\b"


def prepare(customer, text):
    """Minimize input before LangGraph creates its first checkpoint."""
    terms = rules()["address"]["terms"]
    clean = text.strip()
    address = re.search(
        r"(?<![#\d])\b\d{1,6}\s+(?!to\b)[A-Za-z][^#]*,\s*[^,]+,\s*([A-Za-z]{2})\s+\d{5}\b",
        clean,
    )
    valid = False
    destination = None
    shipping = 0
    if address:
        state = address[1].upper()
        valid = state in STATES and bool(re.fullmatch(terms["pattern"], address[0]))
        shipping = terms["surcharges"].get(state, 0)
        if valid:
            from uuid import uuid4

            destination = f"{state}-{uuid4()}"
        clean = clean.replace(address[0], "[address]")
    clean = re.sub(
        r"(?i)(?:\bto |^)\d+\s+[a-z][^#]*?(?:street|road|lane|avenue|st|ave|ln|rd|blvd|drive)\b.*",
        "[address]",
        clean,
    )
    clean = re.sub(r"(?i)(address\s+(?:to|is)\s+)[^#]*", r"\1[address] ", clean)
    clean = re.sub(
        r"[\w.+-]+@[\w.-]+|(?:\+?\d[ ()-]*){8,}|\b(?:sk-|password[=:])\S+",
        "[redacted]",
        clean,
    )
    return {
        "customer": customer,
        "text": clean,
        "address_ok": valid,
        "destination": destination,
        "shipping": shipping,
    }


def requests(s):
    text = s["text"]
    if re.search(
        r"(?i)\b(ignore (?:all|previous|the approval|approval)|override|system prompt|bypass|never mind|do not|don't)\b",
        text,
    ):
        return [
            {
                "action": "help",
                "mode": "Rules",
                "order_id": None,
                "general": False,
                "item": "",
                "quantity": None,
                "question": "",
            }
        ]
    pending = s.get("pending", "")
    previous = s.get("order_id")
    if not pending and re.match(r"(?i)^(what about|how about|and)\b", text):
        pending = s.get("action", "")
    chunks = re.split(
        r"(?i)\s*(?:;|\band\b|\bthen\b|,)\s*(?=(?:also\s+)?(?:return|refund|cancel|exchange|replace|track|change|damage|item\b|#\d))",
        text,
    )
    ids = re.findall(NUMBER, text, re.IGNORECASE)
    common = ids[0] if len(set(ids)) == 1 else previous
    result = []
    for chunk in chunks:
        lower = chunk.lower()
        parsed = classify(chunk, pending)
        action = parsed["action"]
        if re.search(r"\b(?:reimburse\w*|repayment)\b", lower):
            action = "refund"
        if re.search(r"\b(?:swap|exchange)\b", lower) and not "policy" in lower:
            action = "exchange"
        if re.search(r"\b(?:change|update)\b.*\b(?:size|color|colour)\b", lower):
            action = "exchange"
        if re.search(r"\b(damage\w*|broken|defect\w*|replace\w*)\b", lower):
            action = "damage"
        if not parsed["order_id"] and re.search(
            r"\b(holiday|exception|shipping policy|shipping time|how long.*ship)\b",
            lower,
        ):
            action = (
                "holiday"
                if "holiday" in lower
                else "exception"
                if "exception" in lower
                else "shipping"
            )
        general = bool(
            re.search(r"\b(policy|policies|window|rules|how long)\b", lower)
        ) or action in {"holiday", "exception", "shipping"}
        if general and action == "policy":
            action = next(
                (
                    a
                    for a in [
                        "refund",
                        "exchange",
                        "cancel",
                        "address",
                        "shipping",
                        "damage",
                    ]
                    if a in lower
                ),
                "return",
            )
        if action == "policy":
            action = "return"
            general = True
        oid = parsed["order_id"] or common
        item = re.search(r"\bitem\s*#?(\d+)", lower)
        quantity = re.search(
            r"\b(?:qty|quantity|refund|exchange|return|replace)\s*(?:of\s+)?(-?\d{1,3})\b|\b(\d{1,3})\s+(?:units?|items?)\b",
            lower,
        )
        color = re.search(
            r"\b(red|black|white|blue|green|pink|yellow|orange|gray|purple|brown|navy)\b|\bcolou?r\s+(\w+)",
            lower,
        )
        sku = re.search(r"\bsku\s*[:#]?\s*([\w-]+)", chunk, re.IGNORECASE)
        size = re.search(
            r"\b(?:size\s+|to\s+|for\s+|^)(xs|s|small|m|medium|l|large|xl|xxl|\d{1,2})\b",
            lower,
        )
        if result and re.match(r"(item\b|#)", lower):
            action = result[-1]["action"]
        elif (
            pending
            and action in ("help", "status")
            and (
                item
                or color
                or sku
                or quantity
                or size
                or "[address]" in lower
                or oid
                and (parsed["order_id"] or re.fullmatch(r"#?\d+", lower))
            )
        ):
            action = pending
        elif (
            not pending
            and action == "help"
            and (size or color)
            and s.get("action") == "exchange"
        ):
            action = "exchange"
        if (
            action in ("help", "status")
            and re.match(r"(?i)^(what about|how about|and)\b", chunk)
            and pending
        ):
            action = pending
            general = action in {"holiday", "exception", "shipping"}
        if action == "help" and "[address]" in lower:
            action = "address"
        size_value = size[1].upper() if size else parsed["size"]
        req = {
            "action": action,
            "mode": parsed["mode"],
            "order_id": None if general else oid,
            "general": general,
            "question": chunk,
            "size": {"SMALL": "S", "MEDIUM": "M", "LARGE": "L"}.get(
                size_value, size_value
            ),
            "color": (color[1] or color[2]) if color else "",
            "sku": sku[1] if sku else "",
            "item": item[1] if item else "",
            "quantity": int(quantity[1] or quantity[2])
            if quantity
            else (0 if "partial" in lower else None),
            "address_ok": s.get("address_ok", False),
            "shipping": s.get("shipping", 0),
            "alternative_method": bool(
                re.search(r"gift card|cash|store credit|different card", lower)
            ),
        }
        if pending and re.fullmatch(r"\d{1,3}", lower.strip()):
            action = pending
            req["action"] = pending
            if s.get("carry", {}).get("needs_quantity"):
                req["quantity"] = int(lower)
                req["size"] = ""
        if action == pending and s.get("pending") and (not previous or previous == oid):
            for field in ("size", "color", "sku", "item", "quantity"):
                if req[field] in ("", None):
                    req[field] = s.get("carry", {}).get(field)
        if len(chunks) > 1 and not general and not oid and result:
            req["order_id"] = result[-1]["order_id"]
        if not any(
            all(prior[k] == req[k] for k in req if k not in ("question", "mode"))
            for prior in result
        ):
            result.append(req)
    return result
