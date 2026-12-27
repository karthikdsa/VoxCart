"""Provider-independent turn pipeline. Playback bytes live only in memory."""

from time import perf_counter

from .conversation import save_turn
from .speech import SpeechSynthesisService, TranscriptionService, ms, wav
from .voice_store import throttle


class CascadedVoicePipeline:
    def __init__(self, conversation, stt=None, tts=None):
        self.conversation = conversation
        self.stt = stt or TranscriptionService()
        self.tts = tts or SpeechSynthesisService()

    def listen(self, data):
        c = self.conversation
        throttle(c.db, c.user, c.tid, "TRANSCRIBE")
        return self.stt.transcribe(data)

    def turn(self, transcript, turn_id, voice="marin", speed=1.0, on_chunk=None):
        out = self.conversation.handle(transcript, "CASCADED_VOICE", turn_id)
        start = perf_counter()
        audio = None
        try:
            pcm = bytearray()
            for block in self.tts.stream(out.spoken, voice, speed):
                if not pcm:
                    out.metrics["first_audio_ms"] = out.metrics["total_ms"] + ms(start)
                if on_chunk:
                    on_chunk(block)
                pcm.extend(block)
            if not pcm:
                raise ValueError("No audio")
            audio = wav(pcm, 24000)
            out.audio_ref = "memory:" + out.turn_id
            out.usage["tts"] = getattr(self.tts, "usage", {})
        except Exception as exc:  # noqa: BLE001 - preserve committed results across speech provider failures
            out.error = "Speech unavailable. The text response is still available."
            out.metrics["tts_error"] = type(exc).__name__
        out.metrics["tts_ms"] = ms(start)
        out.metrics["total_ms"] += out.metrics["tts_ms"]
        save_turn(self.conversation.db, out)
        return out, audio

    def run(self, data, turn_id, **kwargs):
        return self.turn(self.listen(data), turn_id, **kwargs)


CascadedVoiceAdapter = CascadedVoicePipeline
