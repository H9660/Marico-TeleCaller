"""The app's speech services, shared by every transport (browser WebRTC, Exotel phone).

Created on first use, once per app. Needs SARVAM_API_KEY; without it voice is refused with
VOICE_NOT_CONFIGURED. No Pipecat here, so the phone path works without the `.[voice]` extra.
"""

from dataclasses import dataclass

from app.core.errors import AppError
from app.voice.sarvam import SarvamSTT, SarvamTTS


@dataclass
class SpeechServices:
    stt: SarvamSTT
    tts: SarvamTTS


def speech_services(state) -> SpeechServices:
    if not hasattr(state, "speech"):
        settings = state.settings
        if settings.sarvam_api_key is None:
            raise AppError(
                "VOICE_NOT_CONFIGURED", "Voice calls need SARVAM_API_KEY.", http_status=503
            )
        key = settings.sarvam_api_key.get_secret_value()
        state.speech = SpeechServices(
            stt=SarvamSTT(
                key,
                stream_type=settings.sarvam_stt_stream_type,
                silence_ms=settings.sarvam_stt_silence_ms,
                mode=settings.sarvam_stt_mode,
                auto_language=settings.sarvam_stt_auto_language,
            ),
            tts=SarvamTTS(key, model=settings.sarvam_tts_model),
        )
    return state.speech
