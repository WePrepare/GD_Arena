"""One room's AI side: listen to each human, decide the floor, speak, record.

Media is abstract (`play`, `stop`, `tell`, `remove`), so this is the same code
in a LiveKit room and in tests.
"""

import asyncio
import logging
import random
import time
import uuid
from collections.abc import AsyncIterator
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from services.briefs import service as briefs
from services.common.config import settings
from services.common.storage import audio_key, get_object_store
from services.eventlog import service as eventlog
from services.llm.base import LLMError
from services.panel_worker import hearing, lines
from services.panel_worker.floor import (
    AI_RUN_LIMIT,
    Conduct,
    Floor,
    fill_seats,
    inner_circle,
)
from services.practice import panel
from services.practice import timing as clock
from services.practice.engine import MAX_TYPED_CHARS, estimate_seconds
from services.practice.personas import PRESETS, resolve_personas
from services.session import repository as session_repo
from services.session import service as session_service
from services.session.state import SessionState
from services.speech import repository as speech_repo
from services.speech import service as speech_service
from services.speech.models import AudioChunk, AudioChunkStatus
from services.speech.stt import get_stt_provider
from services.speech.tts import get_tts_provider

logger = logging.getLogger(__name__)

HYBRID_SEATS = 5
_MUTE_LINE = "Let's keep this about the ideas. I'm muting that seat for a minute."
_WARN_LINE = "Let's keep this about the ideas, not each other."
_REMOVE_LINE = "I'm removing that seat. Let's carry on."
_OVERLAP_LINE = "One at a time, please, so that every point is heard."
OVERLAPS_BEFORE_REMINDER = 3
MUTE_SECONDS = 60.0


class Media(Protocol):
    async def play(self, label: str, pcm: AsyncIterator[bytes]) -> None: ...

    async def stop(self) -> None: ...

    async def tell(self, message: dict) -> None:
        """A data message to everyone: captions, who is speaking, nudges."""

    async def remove(self, label: str) -> None: ...

    def decode(self, mp3: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        """For voices that can only produce mp3."""


async def _once(data: bytes) -> AsyncIterator[bytes]:
    yield data


class PanelRoom:
    def __init__(
        self,
        session_id: uuid.UUID,
        factory: async_sessionmaker[AsyncSession],
        media: Media,
        *,
        clock=time.monotonic,
    ) -> None:
        self.session_id = session_id
        self.factory = factory
        self.media = media
        self._clock = clock
        self.listeners: dict[str, hearing.Listener] = {}
        self.history: list[tuple[str, str]] = []
        self.names: dict[str, str] = {}
        self.muted_until: dict[str, float] = {}
        self.gone_at: dict[str, float] = {}
        self.conduct = Conduct()
        self.speaking_task: asyncio.Task | None = None
        self.floor: Floor | None = None
        self.preparer = lines.Preparer(self._write, self._pcm)
        self._sequence: dict[str, int] = {}
        self._offset = 0.0
        self.topic = ""
        self.brief = ""
        self.format = "open"
        self.duration = 0
        self.inner: set[str] = set()
        self.hands: list[str] = []
        self.overlaps = 0
        self.redirects = 0
        self.closed = False

    # ------------------------------------------------------------------ setup

    async def load(self) -> bool:
        """Cast the empty seats and rebuild memory from the log. False = not needed."""
        async with self.factory() as db:
            gd = await session_repo.get_session_by_id(db, self.session_id)
            if gd is None or not gd.fill_with_ai:
                return False
            humans = {
                p.candidate_label: p.display_name
                for p in await session_repo.list_active_participants(db, gd.id)
            }
            personas = {p["label"]: p for p in gd.personas}
            if not personas:
                keys = [{"preset": k} for k in sorted(PRESETS)]
                target = min(gd.max_participants, max(HYBRID_SEATS, len(humans)))
                chosen = fill_seats(keys, len(humans), target, gd.seed)
                if chosen:
                    cast = resolve_personas(chosen, random.Random(gd.seed))
                    personas = {p["label"]: p for p in cast}
                gd.personas = list(personas.values())
            self.topic = gd.topic
            self.format, self.duration = gd.room_format, gd.duration_seconds
            self.brief = await briefs.approved_facts(db, gd.topic)
            # Seats given up to people stay given up.
            for event in await eventlog.read(db, gd.id, kinds=(eventlog.Kind.SEAT,)):
                personas.pop(event.actor, None)
            self.floor = Floor(personas=personas, humans=humans, seed=gd.seed)
            self.names = {**{k: v["name"] for k, v in personas.items()}, **humans}
            # A replacement worker picks up where the last one stopped.
            for event in await eventlog.read(db, gd.id, kinds=(eventlog.Kind.LINE,)):
                text = event.data.get("text", "")
                self.history.append((self.names.get(event.actor, event.actor), text))
                self.floor.spoke(event.actor, event.at, event.data.get("end", event.at), text)
            for chunk in await speech_repo.list_audio_chunks(db, gd.id):
                label = chunk.candidate_label
                self._sequence[label] = max(self._sequence.get(label, 0), chunk.sequence + 1)
            if gd.started_at:
                self._offset = session_service.elapsed_discussion_seconds(gd) - self._clock()
            await db.commit()
        return True

    async def live(self) -> bool | None:
        """True while the discussion runs, False before it, None once it is over."""
        async with self.factory() as db:
            gd = await session_repo.get_session_by_id(db, self.session_id)
            if gd is None:
                return None
            state = SessionState(gd.state)
            if state is SessionState.LIVE:
                self._offset = session_service.elapsed_discussion_seconds(gd) - self._clock()
                return True
            early = {SessionState.WAITING, SessionState.READY, SessionState.STARTING}
            return False if state in early else None

    def now(self) -> float:
        """Seconds on the session clock."""
        return max(0.0, self._clock() + self._offset)

    # ------------------------------------------------------------------ humans

    async def on_audio(self, label: str, pcm: bytes) -> None:
        if self.muted_until.get(label, 0.0) > self.now():
            return
        listener = self.listeners.setdefault(label, hearing.Listener())
        event = listener.feed(pcm, self.now())
        if event == "started":
            await self._human_started(label)
        elif event is not None:
            await self._human_finished(label, event)

    async def _human_started(self, label: str) -> None:
        began = self._clock()
        self.floor.speaking_humans.add(label)
        if len(self.floor.speaking_humans) > 1:
            self.overlaps += 1
        if self.speaking_task and not self.speaking_task.done():
            # A human always wins the floor.
            self.speaking_task.cancel()
            await self.media.stop()
            await self._log(
                eventlog.Kind.LATENCY,
                data={"measure": "yield", "seconds": round(self._clock() - began, 3)},
            )
        # Write the likely next lines while they are still talking.
        self.preparer.prepare(self.floor.bidders(), self.floor.last_text)
        await self.media.tell({"type": "SPEAKING", "label": label})

    async def _human_finished(self, label: str, utterance: hearing.Utterance) -> None:
        self.floor.speaking_humans.discard(label)
        wav = hearing.to_wav(utterance.audio)
        try:
            result = await get_stt_provider().transcribe(wav, hint=self._hint())
        except Exception as exc:
            logger.warning("transcription failed", extra={"error": str(exc)})
            result = None
        text = " ".join(u.text.strip() for u in result.utterances).strip() if result else ""
        confidence = min((u.confidence for u in result.utterances), default=0.0) if result else 0
        await self._record(label, utterance.start, utterance.end, text, confidence, wav)
        if text:
            await self._answer(label, text)

    async def _answer(self, label: str, text: str) -> None:
        """A person has made a point: show it, then decide what the panel does."""
        await self.media.tell({"type": "CAPTION", "label": label, "text": text})
        action = self.conduct.note(label, text)
        if action:
            await self._act_on_conduct(label, action)
        elif not self.floor.speaking_humans:
            self.speaking_task = asyncio.create_task(self.take_turn(finished_at=self._clock()))

    def _busy(self) -> bool:
        return bool(
            self.floor.speaking_humans
            or (self.speaking_task and not self.speaking_task.done())
        )

    async def on_data(self, label: str, message: dict) -> None:
        """A raised hand or a typed point from a person in the room."""
        if label not in self.floor.humans or self.muted_until.get(label, 0.0) > self.now():
            return
        if message.get("type") == "HAND":
            if label not in self.hands:
                self.hands.append(label)
                await self._log(eventlog.Kind.HAND, actor=label, data={})
            if not self._busy():
                self.speaking_task = asyncio.create_task(self.take_turn())
        elif message.get("type") == "TYPED":
            text = " ".join(str(message.get("text", "")).split())[:MAX_TYPED_CHARS]
            if not text:
                return
            # A typed turn holds the floor for as long as saying it would take.
            start = self.now()
            await self._record(label, start, start + estimate_seconds(text), text, 1.0)
            await self._answer(label, text)

    async def _act_on_conduct(self, label: str, action: str) -> None:
        await self._log(eventlog.Kind.CONDUCT, actor=label, data={"action": action})
        line = {"warn": _WARN_LINE, "mute": _MUTE_LINE, "remove": _REMOVE_LINE}[action]
        if self.floor.moderator:
            await self._say(self.floor.moderator, line)
        if action == "mute":
            self.muted_until[label] = self.now() + MUTE_SECONDS
        elif action == "remove":
            self.muted_until[label] = float("inf")
            await self.media.remove(label)

    async def on_join(self, label: str, name: str) -> None:
        async with self.factory() as db:
            seats = await session_repo.list_active_participants(db, self.session_id)
        if label not in {p.candidate_label for p in seats}:
            return  # an observer takes no seat
        self.names[label] = name
        gone = self.gone_at.pop(label, None)
        newcomer = label not in self.floor.humans
        self.floor.humans[label] = name
        if newcomer and gone is None:
            await self._make_room()
        # Back within the hold: catch them up on what they missed.
        if gone is not None and self.history and self.floor.moderator:
            who, said = self.history[-1]
            catch_up = f"Welcome back, {name}. {who} was just saying: {' '.join(said.split()[:20])}"
            await self._say(self.floor.moderator, catch_up)

    async def on_leave(self, label: str) -> None:
        self.gone_at[label] = self.now()
        self.floor.speaking_humans.discard(label)
        listener = self.listeners.pop(label, None)
        if listener and (rest := listener.finish()):
            await self._human_finished(label, rest)

    async def _make_room(self) -> None:
        """An AI seat leaves when a person arrives and the table is full."""
        while len(self.floor.humans) + len(self.floor.personas) > HYBRID_SEATS:
            leaving = [k for k in self.floor.personas if k != self.floor.moderator]
            if not leaving:
                return
            label = max(leaving)
            if self.history:
                await self._say(label, "Someone has joined, so I'll give up my seat.")
            self.preparer.discard()
            persona = self.floor.personas.pop(label)
            await self._log(
                eventlog.Kind.SEAT, actor=label, data={"left": persona["name"]}
            )
            await self.media.tell({"type": "SEAT_LEFT", "label": label})

    async def rotate(self) -> None:
        """Fishbowl: tell everyone who is in the middle when it changes."""
        if self.format != "fishbowl":
            return
        inner = inner_circle(list(self.floor.humans), self.now(), self.duration)
        if inner != self.inner:
            self.inner = inner
            await self.media.tell({"type": "FISHBOWL", "inner": sorted(inner)})

    def release_seats(self) -> None:
        """A seat held longer than the reconnect window is given up."""
        for label, since in list(self.gone_at.items()):
            if self.now() - since > settings.reconnect_hold_seconds:
                self.floor.humans.pop(label, None)
                self.gone_at.pop(label)

    # ------------------------------------------------------------------ the panel

    def _timing(self) -> clock.Timing:
        return clock.timing_for(self.now(), self.duration)

    def closing_due(self) -> bool:
        phase = self._timing().phase
        return not self.closed and phase in (clock.WRAP_UP, clock.FINAL)

    def _hint(self) -> str:
        return "Group discussion. " + ", ".join(self.names.values()) + "."

    async def _write(self, label: str, cue: str | None = None, target: str = "") -> str:
        persona = self.floor.personas[label]
        when = self._timing()
        return await lines.write_line(
            persona,
            topic=self.topic,
            brief=self.brief,
            history=self.history,
            others=", ".join(n for k, n in self.names.items() if k != label),
            student=next(iter(self.floor.humans.values()), "the students"),
            is_moderator=label == self.floor.moderator,
            cue=cue,
            target=self.names.get(target, target),
            clock_guidance=clock.guidance(when, self.closed),
            max_words=clock.word_budget(when),
        )

    def _pcm(self, label: str, text: str) -> AsyncIterator[bytes]:
        tts = get_tts_provider()
        voice = self.floor.personas[label].get("voice_id", "")
        pcm = getattr(tts, "pcm", None)
        return pcm(text, voice) if pcm else self.media.decode(tts.stream(text, voice))

    def _moderator_duty(self) -> tuple[str, str, str] | None:
        """What the moderator must do before anyone else bids."""
        moderator = self.floor.moderator
        if moderator is None or self.floor.speaking_humans:
            return None
        if self.hands:
            target = self.hands.pop(0)
            self.floor.ai_run = AI_RUN_LIMIT  # nobody but the invited person follows
            return moderator, "hand", target
        if self.closing_due():
            return moderator, "close", ""
        total = sum(self.floor.floor_time.values())
        if total >= panel.REDIRECT_AFTER_SECONDS and self.redirects < panel.MAX_REDIRECTS:
            held = {k: self.floor.floor_time.get(k, 0.0) for k in self.floor.humans}
            loudest = max(held, key=held.get, default=None)
            if loudest and held[loudest] / total > panel.DOMINANT_SHARE:
                others = [k for k in [*self.floor.humans, *self.floor.personas] if k != loudest]
                if others:
                    self.redirects += 1
                    quiet = min(others, key=lambda k: self.floor.floor_time.get(k, 0.0))
                    return moderator, "redirect", quiet
        return None

    async def take_turn(self, finished_at: float | None = None) -> str | None:
        """Grant the floor to an AI seat and speak. Returns the seat, or None."""
        if self._timing().phase == clock.OVER:
            return None
        if self.overlaps >= OVERLAPS_BEFORE_REMINDER and not self.floor.speaking_humans:
            self.overlaps = 0
            if self.floor.moderator:
                await self._say(self.floor.moderator, _OVERLAP_LINE)
                return self.floor.moderator
        label, cue, target = self._moderator_duty() or self.floor.grant(self.now())
        if label is None:
            return None
        await self._log(eventlog.Kind.FLOOR, actor=label, data={"cue": cue})
        prepared = None if cue else await self.preparer.take(label, self.floor.last_text)
        try:
            if prepared is None:
                text = await self._write(label, cue, target)
                audio = None
            else:
                text, audio = prepared.text, prepared.audio
        except LLMError as exc:
            # A model outage never ends the session; the floor just stays open.
            logger.warning("panel line failed", extra={"error": str(exc)})
            return None
        if not text:
            return None
        if finished_at is not None:
            await self._log(
                eventlog.Kind.LATENCY,
                actor=label,
                data={
                    "measure": "first_sound",
                    "seconds": round(self._clock() - finished_at, 3),
                    "prepared": prepared is not None,
                },
            )
        if cue == "close":
            self.closed = True
        await self._say(label, text, audio)
        return label

    async def _say(self, label: str, text: str, audio: bytes | None = None) -> None:
        start = self.now()
        await self.media.tell({"type": "CAPTION", "label": label, "text": text})
        try:
            # Streamed from the first chunk when it was not prepared.
            await self.media.play(label, _once(audio) if audio else self._pcm(label, text))
        except asyncio.CancelledError:
            await self._record(label, start, self.now(), text, 1.0)
            raise
        except Exception as exc:
            logger.warning("voice failed; caption only", extra={"error": str(exc)})
        await self._record(label, start, self.now(), text, 1.0)

    # ------------------------------------------------------------------ record

    async def _record(
        self,
        label: str,
        start: float,
        end: float,
        text: str,
        confidence: float,
        wav: bytes | None = None,
    ) -> None:
        end = max(end, start)
        async with self.factory() as db:
            gd = await session_service.require_session(db, self.session_id)
            await session_service.record_speech_tracked(db, gd, label, start, end)
            if text:
                await speech_service.persist_segment(
                    db, gd.id, label, start, end, text, max(0.0, min(1.0, confidence))
                )
            if wav:
                sequence = self._sequence.get(label, 0)
                self._sequence[label] = sequence + 1
                key = audio_key(str(gd.id), label, sequence)
                await get_object_store().put(key, wav, content_type="audio/wav")
                await speech_repo.add_audio_chunk(
                    db,
                    AudioChunk(
                        session_id=gd.id,
                        candidate_label=label,
                        sequence=sequence,
                        start=start,
                        end=end,
                        storage_key=key,
                        status=str(AudioChunkStatus.TRANSCRIBED),
                    ),
                )
            await db.commit()
        if text:
            self.history.append((self.names.get(label, label), text))
        self.floor.spoke(label, start, end, text)
        floor_time = {k: round(v, 1) for k, v in self.floor.floor_time.items()}
        await self.media.tell({"type": "FLOOR", "floor": floor_time})

    async def _log(self, kind: eventlog.Kind, *, actor: str = "", data: dict) -> None:
        if kind is eventlog.Kind.LATENCY:
            # Also a log line, so a metric filter can chart it without the database.
            logger.info("panel latency", extra={"session_id": str(self.session_id), **data})
        async with self.factory() as db:
            await eventlog.append(
                db, self.session_id, kind, at=self.now(), actor=actor, data=data
            )
            await db.commit()

    async def run(self, *, tick: float = 1.0, idle_after: float = 6.0) -> None:
        """Open the discussion, keep it from going quiet, and stop when it ends."""
        opened = bool(self.history)
        quiet_since = self._clock()
        try:
            while (state := await self.live()) is not None:
                await asyncio.sleep(tick)
                if not state:
                    continue
                self.release_seats()
                await self.rotate()
                if self._busy():
                    quiet_since = self._clock()
                elif not opened and self.floor.moderator:
                    opened = True
                    self.speaking_task = asyncio.create_task(self._open())
                elif self.closing_due() or self._clock() - quiet_since >= idle_after:
                    quiet_since = self._clock()
                    self.speaking_task = asyncio.create_task(self.take_turn())
        finally:
            await self.close()

    async def _open(self) -> None:
        text = await self._write(self.floor.moderator, "open")
        if text:
            await self._say(self.floor.moderator, text)

    async def close(self) -> None:
        self.preparer.discard()
        if self.speaking_task and not self.speaking_task.done():
            self.speaking_task.cancel()
            await asyncio.gather(self.speaking_task, return_exceptions=True)
