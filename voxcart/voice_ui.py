import os
from datetime import UTC, datetime
from time import time

import streamlit as st

from .approval import uid
from .cascaded import CascadedVoicePipeline
from .conversation import ConversationService, status_text
from .knowledge import ROOT
from .ledger import queue
from .speech import SpeechSynthesisService, wav
from .voice_store import VoiceSessionManager, throttle


def interface(db, user, tid, mode):
    st.caption(
        "AI-generated speech · Use fictional information only. Never share payment details, passwords or security codes. Audio is sent to OpenAI."
    )
    if not os.getenv("OPENAI_API_KEY"):
        st.warning(
            "Voice needs OPENAI_API_KEY on the server. Text chat is available below."
        )
        return
    receipt = st.session_state.pop("latest_receipt", None)
    if receipt and receipt[0] == tid:
        request = next(
            (r for r in queue(db, user, conversation=tid) if r.id == receipt[1]), None
        )
        if request:
            text = status_text(request)
            st.info(text)
            try:
                throttle(db, user, tid, "RECEIPT")
                pcm = b"".join(
                    SpeechSynthesisService().stream(
                        text, os.getenv("VOICE_REALTIME_VOICE", "marin"), 1
                    )
                )
                if pcm:
                    st.audio(
                        wav(pcm, 24000),
                        format="audio/wav",
                        alt="Request status",
                        autoplay=True,
                    )
            except Exception:  # noqa: BLE001 - receipt is already recorded
                st.caption("Audio unavailable. The latest status is shown above.")
    if mode == "Realtime Voice":
        if st.session_state.get("pause_voice") == tid:
            st.info("Audio closed. Review the latest request status below.")
            if st.button("Reconnect"):
                st.session_state.pop("pause_voice")
                st.rerun()
            return
        realtime(db, user, tid)
    else:
        cascaded(db, user, tid)


def cascaded(db, user, tid):
    pipe = CascadedVoicePipeline(ConversationService(db, user, tid))
    state = st.session_state
    prefix = "voice-" + tid
    counter = state.get(prefix, 0)
    with st.container(border=True):
        with st.container(horizontal=True):
            voice = st.selectbox(
                "Assistant voice", ["marin", "cedar", "coral", "alloy"]
            )
            speed = st.slider("Speaking speed", 0.75, 1.25, 1.0, 0.05)
        recording = st.audio_input("Record your request", key=f"mic-{tid}-{counter}")
        upload = st.file_uploader(
            "Or upload a recording",
            type=["wav", "mp3", "ogg", "flac", "webm", "m4a", "mp4"],
            key=f"file-{tid}-{counter}",
        )
        if recording and upload:
            st.warning("Clear one recording before transcribing.")
            return
        if st.button("Transcribe", disabled=not (recording or upload)):
            state.pop("utterance", None)
            try:
                with st.spinner("Transcribing…"):
                    source = recording or upload
                    if source is None:
                        return
                    transcript = pipe.listen(source.getvalue())
                if upload and transcript.normalized.lower().lstrip(".!? #,").startswith(
                    "confirm"
                ):
                    transcript.clarification = (
                        "Use the microphone or the on-screen controls to confirm."
                    )
                state.utterance = (tid, uid(), transcript)
                state[prefix] = counter + 1
                st.rerun()
            except ValueError as exc:
                st.error(str(exc)[:150])
            except Exception:  # noqa: BLE001 - isolate provider failures without exposing recording data
                st.error("Transcription failed. Record again or use text chat.")
        if state.get("utterance", (None,))[0] == tid:
            _, turn_id, transcript = state.utterance
            st.caption("Original transcript")
            st.text(transcript.original)
            st.caption("Interpreted request")
            st.text(transcript.normalized)
            if transcript.clarification:
                st.warning(transcript.clarification)
            with st.container(horizontal=True):
                send = st.button(
                    "Send voice request",
                    type="primary",
                    disabled=bool(transcript.clarification),
                )
                discard = st.button("Discard recording")
            if send or discard:
                state.pop("utterance", None)
                if send:
                    with st.spinner("Checking the request and preparing speech…"):
                        result, audio = pipe.turn(transcript, turn_id, voice, speed)
                    state.voice_reply = (
                        tid,
                        result,
                        audio,
                        time() + max(0, int(os.getenv("VOICE_REPLAY_SECONDS", "300"))),
                    )
                st.rerun()
        if state.get("voice_reply", (None,))[0] == tid:
            _, result, audio, expiry = state.voice_reply
            if time() >= expiry:
                state.pop("voice_reply", None)
                audio = None
            if result.error:
                st.warning(result.error)
            if audio:
                st.audio(
                    audio, format="audio/wav", alt="Replay the latest spoken reply"
                )
            st.text(result.spoken)


def realtime(db, user, tid):
    url = os.getenv("VOICE_SOCKET_URL", "ws://127.0.0.1:8766")
    expiry = datetime.fromtimestamp(float(str(st.user["exp"])), UTC)
    ticket = VoiceSessionManager(db).issue(user, tid, expiry)
    mount = st.components.v2.component(
        "voxcart_realtime",
        html="""
        <div><button id="start">Start conversation</button>
        <button id="mute" disabled>Mute microphone</button>
        <button id="end" disabled>End conversation</button></div>
        <p id="status" role="status">Ready</p>
        <audio id="remote" aria-label="Live assistant speech" controls autoplay></audio>
        <p id="customer"></p><p id="result" aria-live="polite"></p><p id="speech"></p>""",
        css="""button{padding:.65rem;margin:.2rem;border:1px solid #839c99;border-radius:.55rem;background:white;color:#12433e;cursor:pointer}
        #start{background:#12695d;color:white}button:disabled{opacity:.55;cursor:default}p{overflow-wrap:anywhere}""",
        js=(ROOT / "voxcart/rtc.js").read_text(encoding="utf-8-sig"),
    )

    def ended():
        st.session_state.voice_notice = st.session_state["rtc-" + tid].ended

    if note := st.session_state.pop("voice_notice", None):
        st.info(note)
    mount(key="rtc-" + tid, data={"url": url, "ticket": ticket}, on_ended_change=ended)
    st.caption(
        "End the call to refresh the chat and review requests. If connection fails, select Cascaded Voice or Text Chat."
    )
