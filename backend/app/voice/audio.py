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
