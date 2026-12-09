"""Exotel's bidirectional Voicebot stream as a Voice Gateway transport (M13).

Contract note: docs/integrations/exotel.md. Audio is raw PCM16 mono at the rate `start`
reports (8, 16 or 24 kHz; the docs disagree, so it is read, never assumed). Chunks are 100 ms,
a multiple of 320 bytes at every supported rate. Fields are snake_case (`stream_sid`).
"""

from app.voice.media_stream import MediaStreamError, MediaStreamTransport

ExotelProtocolError = MediaStreamError  # the name the first M13 tests used


class ExotelTransport(MediaStreamTransport):
    SID_KEY = "stream_sid"
    RATES = frozenset({8000, 16000, 24000})

    def _read_start(self, message: dict) -> tuple[str | None, str | None, dict, int]:
        start = message.get("start") or {}
        fmt = start.get("media_format") or {}
        if str(fmt.get("encoding", "raw")).lower() not in ("raw", "slin"):
            raise MediaStreamError("unsupported audio encoding")
        return (
            message.get("stream_sid") or start.get("stream_sid"),
            start.get("call_sid"),
            start.get("custom_parameters") or {},
            int(str(fmt.get("sample_rate", 8000))),
        )
