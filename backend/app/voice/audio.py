"""Audio helpers for the Voice Gateway. All audio inside the gateway is PCM16 mono, little
endian; each side (transport, STT, TTS) states its sample rate, and the gateway converts only
when two sides differ (plan M11 "format conversion")."""

import math
from array import array

BYTES_PER_SAMPLE = 2


def duration(pcm: bytes, sample_rate: int) -> float:
    """Seconds of audio in a PCM16 mono buffer."""
    return len(pcm) / (BYTES_PER_SAMPLE * sample_rate)


def silence(seconds: float, sample_rate: int) -> bytes:
    return bytes(BYTES_PER_SAMPLE * int(seconds * sample_rate))


def rms(pcm: bytes) -> float:
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def tone(seconds: float, sample_rate: int, hz: float = 440.0, amplitude: int = 8000) -> bytes:
    """A sine tone: synthetic speech for tests."""
    count = int(seconds * sample_rate)
    samples = array(
        "h", (int(amplitude * math.sin(2 * math.pi * hz * i / sample_rate)) for i in range(count))
    )
    return samples.tobytes()


def resample(pcm: bytes, source_rate: int, target_rate: int) -> bytes:
    """Linear-interpolation resampling. Adequate for speech between 8, 16 and 24 kHz."""
    if source_rate == target_rate or not pcm:
        return pcm
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    count = len(samples) * target_rate // source_rate
    step = source_rate / target_rate
    last = len(samples) - 1
    out = array("h", bytes(BYTES_PER_SAMPLE * count))
    for i in range(count):
        position = i * step
        j = int(position)
        a = samples[j]
        b = samples[j + 1] if j < last else a
        out[i] = int(a + (b - a) * (position - j))
    return out.tobytes()


# --- G.711 µ-law (Twilio Media Streams carry audio/x-mulaw at 8 kHz, M13) ------------------
# Pure Python: `audioop` is deprecated and removed in Python 3.13.

_MULAW_BIAS = 0x84
_SEGMENT_ENDS = (0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF, 0x1FFF)  # 14-bit, ITU G.711


def _mulaw_byte(sample: int) -> int:
    """One 16-bit sample to µ-law, as the ITU G.711 reference does it (14-bit first)."""
    value = sample >> 2
    if value < 0:
        value, mask = -value, 0x7F
    else:
        mask = 0xFF
    value = min(value, 8159) + (_MULAW_BIAS >> 2)
    for segment, end in enumerate(_SEGMENT_ENDS):
        if value <= end:
            return ((segment << 4) | ((value >> (segment + 1)) & 0x0F)) ^ mask
    return 0x7F ^ mask


def _linear_sample(byte: int) -> int:
    byte = ~byte & 0xFF
    exponent, mantissa = (byte >> 4) & 0x07, byte & 0x0F
    magnitude = (((mantissa << 3) + _MULAW_BIAS) << exponent) - _MULAW_BIAS
    return -magnitude if byte & 0x80 else magnitude


_DECODE = [array("h", [_linear_sample(b)]).tobytes() for b in range(256)]


def pcm_to_mulaw(pcm: bytes) -> bytes:
    """PCM16 mono little-endian to µ-law, one byte per sample."""
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    return bytes(_mulaw_byte(s) for s in samples)


def mulaw_to_pcm(data: bytes) -> bytes:
    """µ-law to PCM16 mono little-endian."""
    return b"".join(_DECODE[b] for b in data)
