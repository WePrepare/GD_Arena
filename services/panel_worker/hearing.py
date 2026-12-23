"""When someone is speaking, and when they have finished.

Voice activity from frame energy, then an end-of-turn decision that reads the
words: "...and that is why" is not finished, so the wait is longer.
"""

import array
import io
import re
import wave
from dataclasses import dataclass, field

SAMPLE_RATE = 16_000
START_RMS = 600.0
STOP_RMS = 350.0
START_SECONDS = 0.12  # this much voice before it counts, so a cough does not
QUIET_SECONDS = 0.3
UNFINISHED_SECONDS = 0.9
MAX_TURN_SECONDS = 60.0

_UNFINISHED = re.compile(
    r"(\b(and|but|so|because|or|that|which|if|when|the|a|an|to|of|is why|like|um+|uh+)"
    r"|,|…|\.\.\.)\s*$",
    re.IGNORECASE,
)


def rms(pcm: bytes) -> float:
    samples = array.array("h", pcm[: len(pcm) // 2 * 2])
    if not samples:
        return 0.0
    return (sum(s * s for s in samples) / len(samples)) ** 0.5


def sounds_unfinished(text: str) -> bool:
    return bool(_UNFINISHED.search(text.strip()))


def to_wav(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(sample_rate)
        out.writeframes(pcm)
    return buffer.getvalue()


@dataclass
class Utterance:
    start: float
    end: float
    audio: bytes


@dataclass
class Listener:
    """One human track. `feed` returns "started", an Utterance, or None."""

    partial_text: str = ""
    speaking: bool = False
    _voice: float = 0.0
    _quiet: float = 0.0
    _start: float = 0.0
    _last_voice: float = 0.0
    _audio: bytearray = field(default_factory=bytearray)

    def feed(self, pcm: bytes, now: float):
        seconds = len(pcm) / 2 / SAMPLE_RATE
        level = rms(pcm)
        if not self.speaking:
            if level < START_RMS:
                self._voice, self._audio = 0.0, bytearray()
                return None
            self._voice += seconds
            self._audio += pcm
            if self._voice < START_SECONDS:
                return None
            self.speaking, self._quiet = True, 0.0
            self._start = max(0.0, now - self._voice)
            self._last_voice = now
            return "started"
        self._audio += pcm
        if level >= STOP_RMS:
            self._quiet, self._last_voice = 0.0, now
        else:
            self._quiet += seconds
        wait = UNFINISHED_SECONDS if sounds_unfinished(self.partial_text) else QUIET_SECONDS
        if self._quiet >= wait or now - self._start >= MAX_TURN_SECONDS:
            return self.finish()
        return None

    def finish(self) -> Utterance | None:
        if not self.speaking:
            return None
        done = Utterance(self._start, self._last_voice, bytes(self._audio))
        self.speaking, self._voice, self.partial_text = False, 0.0, ""
        self._audio = bytearray()
        return done
