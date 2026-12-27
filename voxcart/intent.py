import os
import re
from typing import Literal

from langchain_core.exceptions import OutputParserException
from openai import OpenAIError
from pydantic import BaseModel


class Intent(BaseModel):
    action: Literal[
        "status", "return", "exchange", "refund", "cancel", "address", "policy", "help"
    ]
    size: str
    address: str


def classify(text, pending):
    # Only accept explicit order numbers. A street number alone is not an order.
    match = re.search(r"(?i)(?:#|order\s*(?:id|number)?\s*#?|VC-?)\s*(\d{4,})\b", text)
    address_prompt = pending == "address" or re.search(
        r"address|ship to|deliver to", text, re.IGNORECASE
    )
    if not match and (not address_prompt or re.fullmatch(r"\s*\d{4,}\s*", text)):
        match = re.search(r"\b(\d{4,})\b", text)
    oid = match[1] if match else None
    short = text.strip(" .!?").lower()
    action = "help"
    rules = [
        ("policy", r"polic(?:y|ies)|return window|how long|your rules"),
        ("cancel", r"cancel\w*|stop my order"),
        ("address", r"address|ship to|deliver to|modify|update|change"),
        ("exchange", r"exchange\w*|swap|different size|resize"),
        ("refund", r"refund\w*|money back"),
        ("return", r"return\w*|send (?:it |this )?back"),
        ("status", r"status|track\w*|where|when|show|orders?|delivered"),
    ]
    for name, pattern in rules:
        if re.search(rf"\b(?:{pattern})\b", short):
            action = name
            break
    if action == "address" and re.search(r"\bsize\b", short):
        action = "exchange"
    size = re.search(r"\b(?:size\s*|to\s+|for\s+|^)(xs|s|m|l|xl|xxl|\d{1,2})\b", short)
    addr = re.search(r"(?:\bto\b|address\s*:)\s+(\d.+)$", text, re.IGNORECASE)
    address = (
        addr[1].strip()
        if addr and (action == "address" or pending == "address")
        else ""
    )
    if action in ("help", "status") and (oid or size or pending == "address"):
        action = pending or ("status" if oid else "help")
        if pending == "address" and not oid and not address:
            address = text.strip()
    result = Intent(
        action=action, size=size[1].upper() if size else "", address=address
    )
    mode = "Rules"
    if os.getenv("OPENAI_API_KEY"):
        try:
            from langchain_openai import ChatOpenAI

            model = ChatOpenAI(
                model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
                timeout=float(os.getenv("MODEL_TIMEOUT", "12")),
                max_retries=2,
            )
            parsed = model.with_structured_output(Intent).invoke(
                [
                    (
                        "system",
                        "Classify one retail request. address means changing shipping address. Use policy for general questions, help for ambiguous, negated or multiple requests. Extract only an explicit desired size or exact new address substring, otherwise empty strings. Pending action: "
                        + (pending or "none"),
                    ),
                    ("human", text),
                ]
            )
            result = Intent.model_validate(parsed)
            mode = "LLM"
        except (OpenAIError, OutputParserException, ValueError, TimeoutError):
            mode = "Rules (model unavailable)"
    if re.search(r"\b(?:don't|do not|never mind|nevermind|no thanks)\b", short):
        result.action = "help"
    if result.address not in text or (oid and f"#{oid}" in result.address):
        result.address = ""
    return {
        "action": result.action,
        "order_id": oid,
        "size": result.size.upper(),
        "address": result.address,
        "mode": mode,
    }
