"""Write AI lines early, play them on the floor grant, and never invent figures.

While someone speaks the top two bidders get a line written and the top one's
audio synthesised. A prepared line is thrown away when the subject moved on.
"""

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

from services.llm import get_persona_llm_provider
from services.llm.base import LLMError
from services.observability.context import trace_context
from services.practice import panel

logger = logging.getLogger(__name__)

MAX_WORDS = 40  # two short sentences
MAX_TOKENS = 600
HISTORY_LINES = 12
SUBJECT_OVERLAP = 0.15
OPENERS = ("I see that differently.", "Let me come in there.", "One thing to add.")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*\s*%?")
_SCHEMA = {
    "type": "object",
    "required": ["text"],
    "additionalProperties": False,
    "properties": {"text": {"type": "string"}},
}


def invented_figures(line: str, brief: str) -> list[str]:
    """Numbers in an AI line that are not in the reviewed fact brief."""
    allowed = {m.strip(" %").replace(",", "") for m in _NUMBER.findall(brief)}
    return [
        m.strip()
        for m in _NUMBER.findall(line)
        if m.strip(" %").replace(",", "") not in allowed
    ]


def guard(line: str, brief: str, question: str) -> str:
    """Drop sentences with invented figures; always admit to being an AI when asked."""
    kept = [
        s for s in re.split(r"(?<=[.!?])\s+", line.strip()) if not invented_figures(s, brief)
    ]
    return panel.ensure_honest(" ".join(kept), question)


def subject_changed(then: str, now: str) -> bool:
    before, after = panel.content_words(then), panel.content_words(now)
    if not before or not after:
        return False
    return len(before & after) / len(after) < SUBJECT_OVERLAP


async def write_line(
    persona: dict,
    *,
    topic: str,
    brief: str,
    history: list[tuple[str, str]],
    others: str,
    student: str,
    is_moderator: bool,
    cue: str | None = None,
    target: str = "",
    clock_guidance: str = "",
    max_words: int = MAX_WORDS,
) -> str:
    question = history[-1][1] if history else ""
    system = panel.persona_system(
        persona,
        student=student,
        others=others,
        topic=f"{topic}\nFacts you may cite (nothing else with a number):\n{brief or '(none)'}",
        max_words=min(max_words, MAX_WORDS),
        clock_guidance=clock_guidance,
        is_moderator=is_moderator,
        cue=cue,
        target=target,
        asked_ai=panel.asked_if_ai(question),
    )
    said = "\n".join(f"{who}: {text}" for who, text in history[-HISTORY_LINES:])
    with trace_context(purpose="persona", agent=persona["name"]):
        result = await get_persona_llm_provider().complete_json(
            system=system,
            prompt=f"Discussion so far:\n{said or '(nobody has spoken yet)'}\n\nYour line?",
            schema=_SCHEMA,
            max_tokens=MAX_TOKENS,
        )
    return guard(str(result.data.get("text", "")).strip().strip('"'), brief, question)


async def collect(stream: AsyncIterator[bytes]) -> bytes:
    return b"".join([chunk async for chunk in stream])


@dataclass
class Prepared:
    label: str
    text: str
    audio: bytes | None
    after: str  # the line it answers


class Preparer:
    def __init__(
        self,
        write: Callable[[str], Awaitable[str]],
        speak: Callable[[str, str], AsyncIterator[bytes]],
    ) -> None:
        self._write = write
        self._speak = speak
        self._tasks: dict[str, asyncio.Task[Prepared]] = {}
        self.stock: dict[tuple[str, str], bytes] = {}

    def prepare(self, bidders: list[str], heard: str) -> None:
        """Start lines for the top bidders; only the first is synthesised."""
        self.discard()
        for rank, label in enumerate(bidders[:2]):
            self._tasks[label] = asyncio.create_task(self._one(label, heard, rank == 0))

    async def _one(self, label: str, heard: str, voice: bool) -> Prepared:
        text = await self._write(label)
        audio = await collect(self._speak(label, text)) if voice and text else None
        return Prepared(label, text, audio, heard)

    async def take(self, label: str, now_heard: str) -> Prepared | None:
        """The prepared line for `label`, if it is ready and still on subject."""
        task = self._tasks.pop(label, None)
        self.discard()
        if task is None:
            return None
        if not task.done():
            task.cancel()
            return None
        if task.cancelled() or task.exception() is not None:
            return None
        ready = task.result()
        if not ready.text or subject_changed(ready.after, now_heard):
            return None
        return ready

    def discard(self) -> None:
        for task in self._tasks.values():
            if task.done() and not task.cancelled():
                task.exception()
            task.cancel()
        self._tasks.clear()

    async def stock_audio(self, label: str, text: str) -> bytes:
        """Openers and moderator stock lines are synthesised once per voice."""
        if (label, text) not in self.stock:
            try:
                self.stock[label, text] = await collect(self._speak(label, text))
            except (LLMError, RuntimeError) as exc:
                logger.warning("stock line not synthesised", extra={"error": str(exc)})
                return b""
        return self.stock[label, text]
