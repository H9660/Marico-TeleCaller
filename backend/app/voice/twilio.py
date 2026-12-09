"""Twilio's bidirectional Media Stream as a Voice Gateway transport (M13).

Contract note: docs/integrations/twilio.md. Audio is `audio/x-mulaw` at 8000 Hz, one channel,
both ways, base64 without a file header; it is converted to and from PCM16 here so the gateway
never sees µ-law. Fields are camelCase (`streamSid`). Our audio "can be of any size"; 100 ms
chunks keep `clear` responsive.
"""

from app.voice.audio import mulaw_to_pcm, pcm_to_mulaw
from app.voice.media_stream import MediaStreamError, MediaStreamTransport


class TwilioTransport(MediaStreamTransport):
    SID_KEY = "streamSid"
    RATES = frozenset({8000})

    def _read_start(self, message: dict) -> tuple[str | None, str | None, dict, int]:
        start = message.get("start") or {}
        fmt = start.get("mediaFormat") or {}
        if str(fmt.get("encoding", "")).lower() != "audio/x-mulaw":
            raise MediaStreamError("unsupported audio encoding")
        if int(str(fmt.get("channels", 1))) != 1:
            raise MediaStreamError("only mono audio is supported")
        return (
            message.get("streamSid") or start.get("streamSid"),
            start.get("callSid"),
            start.get("customParameters") or {},
            int(str(fmt.get("sampleRate", 8000))),
        )

    def _decode(self, payload: bytes) -> bytes:
        return mulaw_to_pcm(payload)

    def _encode(self, pcm: bytes) -> bytes:
        return pcm_to_mulaw(pcm)
