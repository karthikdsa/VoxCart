"""No message content is exposed by this administrator report."""

import json
import math
import os
from collections import Counter, defaultdict

from .approval import authorize


def cost(provider, usage):
    rates = json.loads(os.getenv("VOICE_PRICES", "{}"))
    if provider not in rates or not usage:
        return None
    prices = rates[provider]
    units = {}
    for direction in ("input", "output"):
        details = (
            usage.get(direction + "_token_details")
            or usage.get(direction + "_tokens_details")
            or {}
        )
        audio = details.get("audio_tokens", 0)
        units[direction + "_audio"] = audio
        units[direction] = max(0, usage.get(direction + "_tokens", 0) - audio)
    units["seconds"] = usage.get("seconds", 0)
    if not any(units.values()) or any(
        q and key not in prices for key, q in units.items()
    ):
        return None
    return sum(q * prices.get(key, 0) for key, q in units.items()) / 1_000_000


def report(db, user):
    authorize(user, "ADMIN")
    samples = defaultdict(list)
    events = Counter()
    estimates = Counter()
    with db.transaction() as run:
        turns = run(
            "SELECT channel,result FROM conversation_turns WHERE result IS NOT NULL ORDER BY created_at DESC LIMIT 2000"
        ).fetchall()
        rtc = run(
            "SELECT event,metrics FROM voice_events WHERE session_id IS NOT NULL ORDER BY created_at DESC LIMIT 10000"
        ).fetchall()

    def measure(channel, metrics):
        for key, value in metrics.items():
            if key.endswith("_ms") and type(value) in (int, float):
                samples[(channel, key)].append(value)

    for channel, raw in turns:
        turn = json.loads(raw)
        events[channel] += 1
        measure(channel, turn["metrics"])
        for name, usage in turn["usage"].items():
            estimate = cost(name, usage)
            if estimate is not None:
                estimates[name] += estimate
    for name, raw in rtc:
        metrics = json.loads(raw)
        measure("REALTIME_VOICE", metrics)
        if metrics.get("reconnect"):
            events[name] += 1
        if name == "MODEL_USAGE":
            estimate = cost("realtime", metrics["usage"])
            if estimate is not None:
                estimates["realtime"] += estimate
    rows = []
    for (channel, key), values in sorted(samples.items()):
        values.sort()
        rows.append(
            {
                "Channel": channel,
                "Latency (ms)": key.removesuffix("_ms").replace("_", " "),
                "Samples": len(values),
                **{
                    f"P{p}": values[math.ceil(len(values) * p / 100) - 1]
                    for p in (50, 95, 99)
                },
            }
        )
    attempts = events["CONNECTED"] + events["SESSION_ERROR"]
    return rows, estimates, events["CONNECTED"] / attempts if attempts else None


def panel(db, user):
    import streamlit as st

    if st.toggle("Voice performance"):
        rows, charges, success = report(db, user)
        if rows:
            st.dataframe(
                rows, hide_index=True, alt="Channel latency percentiles in milliseconds"
            )
        else:
            st.info("No voice observations yet.")
        if success is not None:
            st.metric("Reconnect success", f"{success:.1%}")
        st.caption(
            "Recent 2,000 turns and 10,000 session events. Cost estimates cover configured prices and reported usage only."
        )
        if charges:
            st.json(dict(charges))
