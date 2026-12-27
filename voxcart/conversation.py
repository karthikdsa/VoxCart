"""Three input channels, one customer thread and the existing Phase 3 authority."""

import os
import re
import secrets
from datetime import timedelta
from time import perf_counter
from typing import Literal

from langchain_core.callbacks.usage import get_usage_metadata_callback
from pydantic import BaseModel, Field

from .approval import REVIEWABLE, now, uid
from .context import prepare
from .decisions import money
from .graph import build
from .hitl import process
from .ledger import queue, read
from .review import customer
from .speech import Transcript, ms
from .store import PRODUCTS
from .voice_store import VoiceSessionManager, owner, throttle

Channel = Literal["TEXT", "CASCADED_VOICE", "REALTIME_VOICE"]


class Turn(BaseModel):
    conversation_id: str
    turn_id: str
    channel: Channel
    original: str
    normalized: str
    intent: str = ""
    response: str = ""
    spoken: str = ""
    audio_ref: str | None = None
    correlation: str | None = None
    status: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    workflows: list[str] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)
    transactions: list[str] = Field(default_factory=list)
    metrics: dict = Field(default_factory=dict)
    usage: dict = Field(default_factory=dict)
    error: str = ""


def describe(r):
    item = r.job["item"]
    if item:
        product = f"{r.quantity} x {PRODUCTS[item['sku']][0]}"
    else:
        product = ", ".join(
            f"{line['quantity']} x {PRODUCTS[line['sku']][0]}"
            for line in r.job["order"]["items"]
        )
    label = {"damage": "damage replacement", "address": "shipping address change"}.get(
        r.transaction_type, r.transaction_type
    )
    return f"Order {r.order_id}, {label}, {product}"


def status_text(r):
    result = (
        f"{describe(r)}. Request {r.id[:8]} is {r.status.lower().replace('_', ' ')}."
    )
    if r.status == "COMPLETED" and r.reference:
        result += f" Transaction reference {r.reference}."
    elif r.status in {"REJECTED", "EXPIRED", "EXECUTION_FAILED", "REAPPROVAL_REQUIRED"}:
        result += " No new action will be taken. See the request history."
    elif r.status == "ADDITIONAL_INFORMATION_REQUIRED":
        result += " Please provide the requested evidence in the app."
    return result


class VoiceResponseFormatter:
    def proposal(self, r, phrase=""):
        detail = describe(r) + ". "
        if r.investigation:
            return (
                detail
                + "Investigation only. No transaction can be authorized. Check the app."
            )
        if r.job.get("refund"):
            detail += f"Estimate {money(r.estimated_refund)} {r.currency}, subject to receipt and inspection. "
        if stock := r.job.get("inventory"):
            detail += f"Replacement {stock['requested']}, price difference {money(stock['difference'] or 0)}. "
        detail += {
            "return": "This opens a return only. Refunds require receipt and inspection.",
            "cancel": "Cancellation stops fulfillment.",
            "refund": "This requests a refund to the original payment method.",
            "exchange": "This reserves replacement inventory.",
            "damage": "Evidence and staff review are required.",
            "address": "This changes the shipping destination. Shipping change "
            + money(r.proposed_action.get("shipping_delta", 0))
            + ".",
        }[r.transaction_type]
        if r.required_role:
            detail += " Staff approval is required."
        if phrase:
            return detail + " To confirm, say exactly: " + phrase
        return detail + " Review and confirm in the app."


def record(rid, db):
    with db.transaction() as run:
        return read(run, rid)


def references(result, rows):
    result.actions = [r.id for r in rows]
    result.workflows = [r.thread_id for r in rows]
    result.pending = [r.id for r in rows if r.status in REVIEWABLE]
    result.transactions = [r.reference for r in rows if r.reference]
    result.status = [r.status for r in rows]


def save_turn(db, result):
    with db.transaction(write=True) as run:
        run(
            "UPDATE conversation_turns SET status='DONE',result=? WHERE id=? AND conversation_id=? AND status IN ('RUNNING','DONE')",
            result.model_dump_json(),
            result.turn_id,
            result.conversation_id,
        )


def locate(text, rows, tid):
    ids = re.findall(r"(?:#|order\s*#?)\s*(\d{4,})", text, re.IGNORECASE)
    matches = []
    for r in rows:
        item = r.job["item"]
        if ids and r.order_id not in ids:
            continue
        if r.id[:8] in text:
            return [r]
        if any(
            re.search(r"\b" + sku + r"\b", text, re.IGNORECASE)
            and (not item or item["sku"] != sku)
            for sku in PRODUCTS
        ):
            continue
        if any(
            re.search(r"\b" + a + r"\b", text, re.IGNORECASE)
            and r.transaction_type != a
            for a in ("return", "exchange", "refund", "cancel", "damage", "address")
        ):
            continue
        matches.append(r)
    scoped = [r for r in matches if r.conversation_id == tid]
    return scoped or matches


class ConversationService:
    def __init__(self, db, user, tid):
        owner(db, user, tid)
        self.db, self.user, self.tid = db, user, tid

    def handle(
        self,
        t: Transcript,
        channel: Channel,
        turn_id=None,
        session_id=None,
        tool_call=None,
        interrupted=None,
    ):
        start = perf_counter()
        db, user, tid = self.db, self.user, self.tid
        owner(db, user, tid)
        if channel == "REALTIME_VOICE":
            VoiceSessionManager(db).verify(session_id, user, tid)
        turn_id = turn_id or uid()
        from .speech import SENSITIVE

        if SENSITIVE.search(t.normalized) or SENSITIVE.search(t.original):
            raise ValueError("Please omit credentials.")
        safe = prepare(user.customer, t.normalized)
        result = Turn(
            conversation_id=tid,
            turn_id=turn_id,
            channel=channel,
            original=prepare(user.customer, t.original)["text"],
            normalized=safe["text"],
            metrics=(
                {"stt_ms": t.latency, "audio_seconds": t.duration}
                if channel == "CASCADED_VOICE"
                else {}
            ),
            usage={"stt": t.usage},
        )
        with db.transaction(write=True) as run:
            inserted = run(
                """INSERT INTO conversation_turns VALUES(?,?,?,?,?,?,?,'RUNNING',NULL) ON CONFLICT DO NOTHING""",
                turn_id,
                tid,
                user.customer,
                channel,
                session_id,
                tool_call,
                now().isoformat(),
            ).rowcount
            if not inserted:
                existing = run(
                    "SELECT result FROM conversation_turns WHERE conversation_id=? AND customer=? AND (id=? OR (session_id=? AND tool_call=?))",
                    tid,
                    user.customer,
                    turn_id,
                    session_id,
                    tool_call,
                ).fetchone()
                if existing and existing[0]:
                    return Turn.model_validate_json(existing[0])
                raise ValueError(
                    "Turn busy or outcome unknown. Check status before retrying."
                )
        try:
            if channel != "TEXT":
                throttle(db, user, tid, "VOICE_TURN")
            with db.saver() as saver:
                graph = build(db, saver, phase=3, principal=user)
                config = {"configurable": {"thread_id": tid}}
                self.route(graph, config, result, safe, t.clarification, interrupted)
            result.metrics["total_ms"] = ms(start) + t.latency
            save_turn(db, result)
            return result
        except Exception:
            with db.transaction(write=True) as run:
                run(
                    "UPDATE conversation_turns SET status='UNKNOWN' WHERE id=?", turn_id
                )
            raise

    def route(self, graph, config, out, safe, issue, interrupted):
        db, user, tid = self.db, self.user, self.tid
        text = safe["text"].strip()
        state = graph.get_state(config)
        if state.next:
            raise ValueError("Resume the current assessment before continuing.")
        rows = queue(db, user)
        local = [r for r in rows if r.conversation_id == tid]
        voice = out.channel != "TEXT"
        spoken = text.lower().strip(".!? ").replace("#", "").replace(",", "")
        if issue or not text:
            out.intent = "clarify"
            out.response = issue or "Please repeat your request."
        elif re.search(
            r"(?i)\b(what happened|approval status|pending|request status|refund status|transaction status|status of (?:my |the )?(?:refund|exchange|return|request)|was .*approved|has .*approved|where is my refund)\b",
            text,
        ):
            relevant = locate(text, rows, tid)[:5]
            out.intent = "approval_status"
            references(out, relevant)
            out.response = (
                " ".join(status_text(r) for r in relevant)
                or "I could not find a matching request on your account."
            )
        elif re.search(
            r"^(?:yes|yeah|ok|okay|sure|confirm|proceed|go ahead|approve|do it)\b",
            spoken,
        ):
            out.intent = "confirmation"
            out.response = "No confirmation recorded. Use the exact phrase for the current proposal or confirm in the app."
            with db.transaction() as run:
                challenge = run(
                    "SELECT request_id,version,phrase FROM voice_challenges WHERE conversation_id=? AND expires_at>?",
                    tid,
                    now().isoformat(),
                ).fetchone()
            if (
                voice
                and challenge
                and spoken == challenge[2]
                and not (interrupted and interrupted.is_set())
            ):
                r = record(challenge[0], db)
                if (
                    r.status == "CUSTOMER_CONFIRMATION_PENDING"
                    and r.version == challenge[1]
                    and self.can_speak(r)
                ):
                    customer(db, user, r.id, r.version)
                    process(db, r.id)
                    r = record(r.id, db)
                    references(out, [r])
                    out.response = status_text(r)
                    with db.transaction(write=True) as run:
                        run("DELETE FROM voice_challenges WHERE conversation_id=?", tid)
        else:
            start = perf_counter()
            revised = bool(
                re.search(r"(?i)\b(actually|instead|change my mind|rather)\b", text)
            )
            previous = [r for r in local if r.status == "CUSTOMER_CONFIRMATION_PENDING"]
            with db.transaction(write=True) as run:
                run("DELETE FROM voice_challenges WHERE conversation_id=?", tid)
            with get_usage_metadata_callback() as tracker:
                result = graph.invoke(safe, config, durability="sync")
            if tracker.usage_metadata:
                out.usage["llm"] = {
                    key: sum(
                        usage.get(key, 0) for usage in tracker.usage_metadata.values()
                    )
                    for key in ("input_tokens", "output_tokens")
                }
            out.metrics.update(
                graph_ms=ms(start),
                policy_ms=result.get("timings", {}).get("policies", 0),
            )
            out.intent = ", ".join(x["intent"] for x in result["decisions"])
            out.correlation = result["correlation"]
            out.response = result["history"][-1][1]
            new = [record(rid, db) for rid in result["action_ids"]]
            obsolete = interrupted and interrupted.is_set()
            for r in new if obsolete else previous:
                same = any(
                    x.order_id == r.order_id
                    and (x.item_id == r.item_id or not x.item_id or not r.item_id)
                    for x in new
                )
                superseded = (
                    obsolete
                    or same
                    or (
                        revised
                        and (len(previous) == 1 or r.order_id == result.get("order_id"))
                    )
                )
                if (
                    superseded
                    and record(r.id, db).status == "CUSTOMER_CONFIRMATION_PENDING"
                ):
                    customer(db, user, r.id, r.version, accept=False)
                    process(db, r.id)
            if obsolete:
                out.response = out.spoken = (
                    "Interrupted. Check request status before continuing."
                )
                out.status = ["INTERRUPTED"]
                return
            references(out, new)
            if not new:
                out.status = result["routes"]
            phrase = ""
            if (
                voice
                and len(new) == 1
                and len(result["decisions"]) == 1
                and self.can_speak(new[0])
            ):
                r = new[0]
                phrase = f"confirm {r.transaction_type} order {r.order_id} code {secrets.randbelow(9000) + 1000}"
                with db.transaction(write=True) as run:
                    run(
                        "INSERT INTO voice_challenges VALUES (?,?,?,?,?) ON CONFLICT(conversation_id) DO UPDATE SET request_id=excluded.request_id,version=excluded.version,phrase=excluded.phrase,expires_at=excluded.expires_at",
                        tid,
                        r.id,
                        r.version,
                        phrase,
                        (now() + timedelta(seconds=90)).isoformat(),
                    )
            summaries = [VoiceResponseFormatter().proposal(r, phrase) for r in new]
            summaries.extend(
                d["explanation"]
                for d in result["decisions"]
                if not d["proposed_action"]
            )
            out.spoken = " ".join(summaries)
            if new:
                out.response += "\n" + out.spoken
                graph.update_state(
                    config,
                    {"history": [*result["history"][:-1], ("assistant", out.response)]},
                    as_node="response",
                )
            return
        out.spoken = out.response
        graph.update_state(
            config,
            {
                "history": [
                    *state.values.get("history", []),
                    ("user", text),
                    ("assistant", out.response),
                ]
            },
            as_node="response",
        )

    @staticmethod
    def can_speak(r):
        return (
            os.getenv("VOICE_CONFIRM", "1") == "1"
            and not r.required_role
            and not r.investigation
            and r.version == 1
            and (
                r.transaction_type == "return"
                or (
                    r.transaction_type == "exchange"
                    and r.proposed_action.get("difference") == 0
                )
            )
        )
