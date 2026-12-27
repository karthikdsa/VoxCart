# Phase 4 · Voice and text

![VoxCart voice channels, shared LangGraph agents, approvals and storage](architecture.svg)

[Full PNG](architecture.png) · [Agents and data flow](architecture.md) · [Phase 3 workflow details](phase3.md#workflow-details) | [Decision and recovery](phase3.md#decision-and-recovery-sequence) | [Phase 3 related links](phase3.md#related-links) · [Configuration](../.env.example)

## Start the application

Use Python 3.12 and uv. Follow the [Phase 3 OIDC setup](phase3.md#run-the-application) for the issuer, account map and Streamlit secrets. Use fictional customer data and a separate database from the unauthenticated demos. To continue an authenticated Phase 3 conversation, point both services at that same database. A new Compose project has a fresh volume.

1. Set `VOXCART_PHASE=4`, `OPENAI_API_KEY`, `POSTGRES_PASSWORD` and the matching `DATABASE_URL` in `.env`. Keep all credentials on the server. Select models available to your account. The server reads the voice settings from the environment at runtime.
2. For an all-container deployment run `docker compose -p voxcart4 --profile phase4 up --build`. The profile starts PostgreSQL with pgvector, Streamlit on port 8501 and the Python WebSocket service on 8766. Free ports 5433, 8501 and 8766 before starting.
3. Alternatively run the following commands locally from the project root. Keep the last two processes running in separate terminals.

```powershell
uv sync --locked
docker compose -p voxcart4 up -d --wait postgres
uv run python -m voxcart.knowledge
uv run python -m voxcart.realtime
# In another terminal
uv run streamlit run app.py --server.address 127.0.0.1
```

Open http://localhost:8501 and sign in as a customer. The first authenticated run applies [migration 004](../migrations/004_voice.sql) after the approval schema. For a single-machine offline demo use the same absolute SQLite path in both services with local embeddings and automatic ingestion. Without an API key the app offers text fallback. Staff see the existing review dashboard. Admins can switch on **Voice performance**.

If you still see the Phase 2 homepage, check for a shell variable overriding `.env`, restart the processes and remove `?preview=phase3` from the URL. Check that you opened the correct port. The approval preview always opens the recorded walkthrough.

## Try one conversation

Use the C1 customer and fresh mock orders. Ask “Track order 1001” in Text Chat. Select Cascaded Voice, record “Return it”, choose **Transcribe**, check the interpretation and send. Start Realtime Voice on the same thread and say “Actually, exchange it for size L instead.” Wait for the complete summary. Use the current challenge or end the call and check the proposal in the app. For a review example request a refund on order 2003. Confirm on screen, then use a different manager account to review it. Reopen the original conversation and ask “What happened to my refund?”

## Recorded voice sequence

```mermaid
sequenceDiagram
    actor C as Customer
    participant UI as Streamlit
    participant A as CascadedVoicePipeline
    participant O as OpenAI
    participant G as ConversationService and LangGraph
    participant DB as PostgreSQL
    C->>UI: Record or upload audio
    UI->>A: Check size, duration, track and format
    A->>O: Mono 16 kHz WAV
    O-->>A: Final text and optional confidence
    A-->>UI: Original and normalized transcript
    alt Unclear or sensitive input
        UI-->>C: Repeat, discard or use text
    else Customer sends reviewed turn
        UI->>G: Authenticated customer, thread and turn ID
        G->>DB: Claim turn and restore checkpoint
        G->>G: Assess, propose or check current approval
        G->>DB: Save result, references and checkpoint
        G-->>A: Detailed response and spoken summary
        A->>O: Synthesize summary
        O-->>A: PCM chunks
        A-->>UI: Text and replayable WAV if available
    end
```

[PyAV and speech services](../voxcart/speech.py) accept WAV, FLAC, MP3, OGG, WebM and audio-only MP4/M4A. Default limits are 12 MiB and 90 seconds. Set `VOICE_LANGUAGE=auto` or a transcription language code. Business rules and spoken number parsing use English. The UI requires transcript review. Uploads cannot confirm a proposal. Use the microphone for a new confirmation. [CascadedVoicePipeline](../voxcart/cascaded.py) accepts injected STT and TTS services and an optional PCM chunk callback. Streamlit buffers the WAV for replay. The default synthesizer uses a separate text-input Realtime connection without commerce tools. The optional `VOICE_TTS_API=speech` needs a compatible Speech endpoint model.

## Live voice sequence

```mermaid
sequenceDiagram
    participant B as Browser
    participant S as Streamlit
    participant P as Python session service
    participant O as OpenAI Realtime
    participant G as Shared workflow
    participant D as PostgreSQL
    S->>D: Issue hashed single-use ticket for owner and thread
    S-->>B: Ticket and signaling URL
    B->>P: WebSocket ticket and WebRTC SDP offer
    P->>D: Redeem and validate identity, expiry and rate
    P->>O: Create call and attach server sideband
    P-->>B: SDP answer
    B->>O: Live microphone track
    O-->>B: Live playback track
    O-->>P: Speech events and final transcript
    P->>O: Request one classified tool call
    O-->>P: Function name, intent and call ID
    P->>G: Validate and submit final utterance
    G->>D: Deduplicate, evaluate and save
    G-->>P: Status, summary and verified references
    P-->>B: Authoritative text and status
    P->>O: Tool output and readback instruction
    O-->>B: Streaming speech
    opt Customer interrupts
        O-->>P: Speech started, old audio cleared
        P->>G: Mark obsolete work and handle revised final input
    end
    opt Staff review required
        P-->>B: Close after status or timeout
        G->>D: Keep interrupted action checkpoint
        S->>G: Authorized staff decision and resume
        G->>D: Revalidate and persist receipt or failure
        B->>S: Reconnect and ask for status
        S->>D: Read current approval and transaction records
    end
```

[Browser controls](../voxcart/rtc.js) handle permission, mute, playback, interruption indicators and explicit reconnect. [Python signaling and tools](../voxcart/realtime.py) use websockets, HTTPX and the OpenAI SDK. A single allowlisted function accepts an intent enum. The final provider transcript supplies the request. The server independently routes it and rejects unexpected fields. Partial captions are for display. The gateway has no general SQL, payment or staff approval tool. A visual progress indicator avoids overlapping speech. Server VAD handles audio interruption and reconciliation. Local playback timing estimates cannot establish exactly what a person heard.

[ConversationService](../voxcart/conversation.py) uses the authenticated Phase 3 thread as the canonical conversation ID. A turn claim serializes processing per thread. Tool and item identifiers suppress replays. The existing supervisor, parallel subgraphs and action checkpoints handle all modes. A revised proposal can retire an unconfirmed item. Interrupting playback never reverses a committed action. Review the ledger after timeouts or disconnects. A stale running turn becomes unknown during cleanup after ten minutes. Do not automatically replay it.

## Authorization, privacy and operations

- Voice never establishes identity. Only a single eligible first-version return or equal-price exchange can use an exact, 90-second challenge. The server checks the current request version, ownership and pending state. Set `VOICE_CONFIRM=0` for UI-only confirmation. Use this setting where replayed or synthetic speech is a concern. Voice cannot prove speaker identity or liveness.
- Staff review, modified terms, refunds, address changes, damage reports and cancellations require the existing on-screen controls. The [action graph](../voxcart/hitl.py) persists interrupts and resumes from verified decisions. A pending status closes Realtime after the summary or timeout. Submitting the review form also disconnects the component and requests a separate audio readback of the recorded status. Notifications, receipts and commercial operations remain simulated.
- Use HTTPS and WSS outside loopback. Set `VOICE_SOCKET_URL` to the public signaling endpoint and `VOICE_ORIGINS` to exact comma-separated Streamlit origins. Proxy WebSocket upgrades, restrict backend access and allow microphone use. A ticket expires in 90 seconds. Reconnect for a fresh ticket. Calls default to five minutes, capped at 30 minutes and the identity expiry. Rate limits apply per customer and operation.
- Audio leaves the device for transcription or live processing. Avoid real personal information, cards and secrets. Pattern filters and address masking apply after transcription and cannot prevent disclosure to the speech provider. VoxCart does not archive raw audio. `VOICE_REPLAY_SECONDS` controls in-memory reply reuse on Streamlit reruns. Zero disables retained replay. `VOICE_RETENTION_DAYS` limits the additional turn, event and session tables during initialization and authenticated reruns. LangGraph checkpoints, audit history, backups and provider retention require separate lifecycle policies.
- The [admin report](../voxcart/voice_metrics.py) computes observed P50/P95/P99 latency and reconnect success. First audio measures provider output. Browser microphone and cancellation timing are approximations. Configure `VOICE_PRICES` with prices per million units for each of `stt`, `tts`, `realtime` and `llm`. Supported keys are `input`, `output`, `input_audio`, `output_audio` and `seconds`. Missing usage or prices omit the estimate. These totals are partial and exclude other services such as embeddings.
- Spoken output is generated and may deviate from the server summary. Verify any amount, decision and receipt in the app. If audio fails, select Cascaded Voice or Text Chat on the same thread. The transcript and transaction records remain available.

## Verification

Use `node tests/rtc.mjs` with Node 20+ for simulated microphone, interruption, network and permission checks. Run `uv run pytest -q` for regressions and `uv run pytest -q -s tests/test_voice.py::test_voice_evaluation` for labeled business checks. [Voice fixtures](../tests/fixtures/voice) are fictional Windows Zira speech at multiple rates. A test adds seeded background noise in memory. Tests use mocked transcripts, synthesis, WebRTC signaling and sideband events. Accuracy counts describe the labeled scenarios only. They do not measure live recognition or acoustic performance.

For a separate live check, configure an approved OpenAI account and OIDC test users. Verify a recorded turn, listen for correct amounts, deny and grant microphone permission, interrupt a live reply, reconnect after a dropped connection and verify a single receipt. Check pending approval after a restart and repeat with an unauthorized customer. Compare browser playback against the server transcript. This requires a real browser, microphone and chargeable API calls.

Provider references include [transcription](https://developers.openai.com/api/docs/guides/speech-to-text/), [speech generation](https://developers.openai.com/api/docs/guides/text-to-speech/), [WebRTC](https://developers.openai.com/api/docs/guides/realtime-webrtc/), [server controls](https://developers.openai.com/api/docs/guides/realtime-server-controls/) and [conversation events](https://developers.openai.com/api/docs/guides/realtime-conversations/).
