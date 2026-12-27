"""Server-controlled WebRTC. Only the provider sideband can submit final speech."""

import asyncio
import json
import os
import re
from contextlib import suppress
from threading import Event
from time import perf_counter
from typing import Literal

import httpx
from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict
from websockets.asyncio.server import serve
from websockets.typing import Origin

from .approval import now, uid
from .conversation import ConversationService
from .speech import TranscriptNormalizer, ms
from .store import Store
from .voice_store import VoiceSessionManager, event


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    intent: Literal["lookup", "policy", "request", "status", "confirmation", "clarify"]


TOOL = {
    "type": "function",
    "name": "handle_customer_turn",
    "description": "Classify this utterance. The server resolves the original final speech and controls all commerce decisions.",
    "parameters": ToolArgs.model_json_schema(),
}


def configuration():
    return {
        "type": "realtime",
        "model": os.getenv("VOICE_REALTIME_MODEL", "gpt-realtime-2.1-mini"),
        "instructions": "You are VoxCart. Always call handle_customer_turn once before answering. Never grant authorization. Only speak the server-provided answer. Do not ask for payment details, passwords or security codes.",
        "audio": {
            "input": {
                "turn_detection": {
                    "type": "server_vad",
                    "create_response": False,
                    "interrupt_response": True,
                    "silence_duration_ms": 550,
                },
                "transcription": {
                    "model": os.getenv("VOICE_REALTIME_STT_MODEL", "gpt-transcribe")
                },
            },
            "output": {"voice": os.getenv("VOICE_REALTIME_VOICE", "marin")},
        },
        "tools": [TOOL],
        "tool_choice": "required",
    }


class RealtimeToolGateway:
    def __init__(self, conversation, sid):
        self.chat = conversation
        self.sid = sid

    def invoke(self, name, arguments, call_id, item_id, transcript, interrupted):
        if name != TOOL["name"] or not all(
            re.fullmatch(r"[\w-]{1,150}", s) for s in (call_id, item_id)
        ):
            raise PermissionError("Invalid voice tool")
        ToolArgs.model_validate_json(arguments)
        # No text, account, approval or order fields from the model are accepted.
        if not transcript or interrupted.is_set():
            raise ValueError("Final speech required")
        return self.chat.handle(
            TranscriptNormalizer().normalize(transcript),
            "REALTIME_VOICE",
            self.sid + "-" + item_id,
            self.sid,
            call_id,
            interrupted,
        )


class InterruptionHandler:
    def __init__(self):
        self.cancelled = Event()
        self.item = None
        self.started = None
        self.stopped = None
        self.playing = False

    def begin(self, item):
        self.cancelled.set()
        self.cancelled = Event()
        self.item = item
        self.started = perf_counter()
        self.stopped = None


class RealtimeVoiceAdapter:
    def __init__(self, chat, sid):
        self.chat, self.sid = chat, sid
        self.gateway = RealtimeToolGateway(chat, sid)
        self.state = InterruptionHandler()
        self.pending = {}
        self.lock = asyncio.Lock()
        self.tasks = set()
        self.end_after_audio = False
        self.finished = asyncio.Event()
        self.output_start = None
        self.finalized = set()

    def turn(self, transcript, turn_id):
        return self.chat.handle(
            transcript,
            "REALTIME_VOICE",
            self.sid + "-" + turn_id,
            self.sid,
            turn_id,
            self.state.cancelled,
        )

    def log(self, name, **metrics):
        event(self.chat.db, self.chat.tid, self.sid, name, **metrics)

    async def show(self, kind, **fields):
        await self.browser.send(json.dumps({"kind": kind, **fields}))

    async def send(self, kind, **fields):
        await self.side.send({"type": kind, **fields})

    async def answer(self, call, item, transcript, cancelled):
        start = perf_counter()
        try:
            async with self.lock:
                if cancelled.is_set():
                    return
                result = await asyncio.wait_for(
                    asyncio.to_thread(
                        self.gateway.invoke,
                        call["name"],
                        call["arguments"],
                        call["call_id"],
                        item,
                        transcript,
                        cancelled,
                    ),
                    timeout=45,
                )
            self.log("TOOL_RESULT", tool_ms=ms(start))
            if cancelled.is_set():
                return
            output = {
                "speech": result.spoken,
                "status": result.status,
                "approval_ids": result.pending,
                "references": result.transactions,
            }
            await self.send(
                "conversation.item.create",
                item={
                    "type": "function_call_output",
                    "call_id": call["call_id"],
                    "output": json.dumps(output),
                },
            )
            await self.show(
                "result", text=result.response, pending=bool(result.pending)
            )
            self.end_after_audio = bool(result.pending)
            if self.end_after_audio:
                self.tasks.add(asyncio.create_task(self.deadline()))
            self.output_start = perf_counter()
            token = uid()
            await self.send(
                "response.create",
                response={
                    "tool_choice": "none",
                    "metadata": {"speech": token},
                    "instructions": "Read only the speech field of the latest function output verbatim. No additions, speculation, or promises. Say confirmation codes digit by digit.",
                },
            )
        except Exception as exc:  # noqa: BLE001 - close the session without leaking provider or customer data
            cancelled.set()
            self.log("TOOL_ERROR", error=type(exc).__name__)
            await self.show(
                "failure",
                text="Could not verify this turn. Refresh status before trying again.",
            )
            self.finished.set()

    async def deadline(self):
        await asyncio.sleep(18)
        self.finished.set()

    async def receive(self, e):
        kind = e["type"]
        s = self.state
        if kind == "input_audio_buffer.speech_started":
            if self.end_after_audio:
                self.finished.set()
                return
            busy = (
                s.playing
                or bool(self.pending)
                or any(not task.done() for task in self.tasks)
            )
            s.begin(e["item_id"])
            if busy:
                self.log("INTERRUPTION")
                with self.chat.db.transaction(write=True) as run:
                    run(
                        "DELETE FROM voice_challenges WHERE conversation_id=?",
                        self.chat.tid,
                    )
            # WebRTC server VAD interrupts generation, clears the buffer and
            # reconciles the unplayed portion in the provider conversation.
            await self.show("listening", interrupted=busy)
        elif kind == "input_audio_buffer.speech_stopped" and e["item_id"] == s.item:
            s.stopped = perf_counter()
            await self.show("processing")
        elif (
            kind == "conversation.item.input_audio_transcription.delta"
            and e.get("item_id") == s.item
        ):
            await self.show("partial", text=e.get("delta", ""))
        elif kind == "conversation.item.input_audio_transcription.completed":
            item = e["item_id"]
            if not item or item != s.item or item in self.finalized:
                return
            self.finalized.add(item)
            text = e.get("transcript", "").strip()
            if not text:
                await self.show("result", text="Please repeat the request.")
                return
            if s.stopped:
                self.log("FINAL_TRANSCRIPT", finalization_ms=ms(s.stopped))
            safe = TranscriptNormalizer().normalize(text)
            if safe.original == "[redacted]":
                await self.show("result", text=safe.clarification)
                return
            from .context import prepare

            await self.show(
                "final", text=prepare(self.chat.user.customer, text)["text"]
            )
            token = uid()
            self.pending[token] = (item, text, s.cancelled)
            await self.send(
                "response.create",
                response={
                    "tool_choice": {"type": "function", "name": TOOL["name"]},
                    "metadata": {"turn": token},
                    "output_modalities": ["text"],
                },
            )
        elif kind == "response.done":
            response = e["response"]
            meta = response.get("metadata") or {}
            self.log("MODEL_USAGE", usage=response.get("usage") or {})
            entry = self.pending.pop(meta.get("turn"), None)
            if entry and not entry[2].is_set():
                calls = [
                    x
                    for x in response.get("output", [])
                    if x["type"] == "function_call"
                ]
                if len(calls) != 1 or response["status"] != "completed":
                    raise ValueError("No verifiable response")
                task = asyncio.create_task(self.answer(calls[0], *entry))
                self.tasks.add(task)
                task.add_done_callback(self.tasks.discard)
        elif kind == "output_audio_buffer.started":
            s.playing = True
            self.log(
                "PLAYBACK",
                first_audio_ms=ms(s.stopped or self.output_start or perf_counter()),
            )
            await self.show("speaking")
        elif kind in {"output_audio_buffer.cleared", "output_audio_buffer.stopped"}:
            s.playing = False
            await self.show("stopped")
            if self.end_after_audio:
                self.finished.set()
        elif kind == "response.output_audio_transcript.delta":
            await self.show("caption", text=e.get("delta", ""))
        elif kind in {"error", "conversation.item.input_audio_transcription.failed"}:
            raise RuntimeError("Realtime service unavailable")

    async def listen(self):
        async for e in self.side:
            await self.receive(e.model_dump(exclude_none=True))
        self.finished.set()

    async def controls(self):
        count = 0
        async for raw in self.browser:
            count += 1
            if count > 300:
                raise ValueError("Telemetry quota exceeded")
            msg = json.loads(raw)
            if msg.get("kind") == "end":
                break
            if msg.get("kind") == "playback":
                self.log(
                    "CLIENT_PLAYBACK",
                    **{
                        k: round(v, 1)
                        for k, v in msg.items()
                        if k in {"played_ms", "cancel_ms", "interruption_ms", "vad_ms"}
                        and type(v) in {int, float}
                        and 0 <= v < 1800000
                    },
                )
        self.finished.set()

    async def run(self, browser, side):
        self.browser, self.side = browser, side
        jobs = [
            asyncio.create_task(coro)
            for coro in (self.listen(), self.controls(), self.finished.wait())
        ]
        try:
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            self.state.cancelled.set()
            jobs.extend(self.tasks)
            for task in jobs:
                task.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)


async def handle(browser, db):
    manager = VoiceSessionManager(db)
    sid = call = None
    started = perf_counter()
    connected = False
    try:
        hello = json.loads(await asyncio.wait_for(browser.recv(), 10))
        sid, tid, user, expiry = manager.redeem(hello["ticket"])
        offer = hello["sdp"]
        if (
            not isinstance(offer, str)
            or not offer.startswith("v=0")
            or "m=audio" not in offer
            or "m=video" in offer
        ):
            raise ValueError("Invalid SDP")
        async with (
            asyncio.timeout(max(0, (expiry - now()).total_seconds())),
            AsyncOpenAI(max_retries=0, timeout=12) as client,
        ):
            async with httpx.AsyncClient(timeout=12) as http:
                answer = await http.post(
                    "https://api.openai.com/v1/realtime/calls",
                    headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]},
                    files={
                        "sdp": (None, offer),
                        "session": (None, json.dumps(configuration())),
                    },
                )
                answer.raise_for_status()
            call = answer.headers["location"].rstrip("/").split("/")[-1]
            if not re.fullmatch(r"[\w-]+", call):
                call = None
                raise ValueError("Invalid call")
            adapter = RealtimeVoiceAdapter(ConversationService(db, user, tid), sid)
            async with client.realtime.connect(call_id=call, max_retries=0) as side:
                await browser.send(json.dumps({"kind": "answer", "sdp": answer.text}))
                adapter.log(
                    "CONNECTED",
                    connection_ms=ms(started),
                    reconnect=bool(hello.get("reconnect")),
                )
                connected = True
                await adapter.run(browser, side)
    except Exception as exc:  # noqa: BLE001 - close the session without leaking provider or customer data
        if sid:
            event(
                db,
                tid,
                sid,
                "SESSION_ERROR",
                error=type(exc).__name__,
                reconnect=not connected and bool(hello.get("reconnect")),
            )
        with suppress(Exception):
            await browser.send(
                json.dumps(
                    {
                        "kind": "failure",
                        "text": "Voice connection ended. Switch to recorded voice or text and check status.",
                    }
                )
            )
    finally:
        if sid:
            manager.close(sid)
            event(db, tid, sid, "CLOSED", duration_ms=ms(started))
        if call:
            with suppress(Exception):
                async with AsyncOpenAI(max_retries=0, timeout=5) as cleanup:
                    await cleanup.realtime.calls.hangup(call)


async def serve_voice():
    from dotenv import load_dotenv

    load_dotenv()
    db = Store(os.getenv("DATABASE_URL") or "voxcart.sqlite")
    origins = os.getenv(
        "VOICE_ORIGINS", "http://localhost:8501,http://127.0.0.1:8501"
    ).split(",")
    async with serve(
        lambda ws: handle(ws, db),
        os.getenv("VOICE_BIND", "127.0.0.1"),
        int(os.getenv("VOICE_PORT", "8766")),
        origins=[Origin(value) for value in origins],
        max_size=65536,
        compression=None,
        close_timeout=2,
    ) as server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(serve_voice())
