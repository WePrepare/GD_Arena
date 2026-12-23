"""Who speaks next, who gets a seat, and what happens to abuse. All code, no model.

Three fixed rules: a human always wins the floor; an AI yields at once; a silent
human is invited by name before any AI speaks a third time in a row.
"""

import random
from dataclasses import dataclass, field

from services.practice import panel

AI_RUN_LIMIT = 2  # AI turns in a row before a silent human must be invited
SILENT_INVITE_SECONDS = 40.0


@dataclass
class Floor:
    personas: dict[str, dict]  # label -> persona, AI seats only
    humans: dict[str, str]  # label -> name
    seed: int = 0
    speaking_humans: set[str] = field(default_factory=set)
    floor_time: dict[str, float] = field(default_factory=dict)
    last_turn_of: dict[str, int] = field(default_factory=dict)
    last_spoke_at: dict[str, float] = field(default_factory=dict)
    last_speaker: str | None = None
    last_text: str = ""
    turn: int = 0
    ai_run: int = 0

    def __post_init__(self) -> None:
        self._rng = random.Random(self.seed)

    @property
    def moderator(self) -> str | None:
        return panel.pick_moderator(self.personas)

    def spoke(self, label: str, start: float, end: float, text: str) -> None:
        self.turn += 1
        self.floor_time[label] = self.floor_time.get(label, 0.0) + max(0.0, end - start)
        self.last_turn_of[label] = self.turn
        self.last_spoke_at[label] = end
        self.last_speaker, self.last_text = label, text
        self.ai_run = self.ai_run + 1 if label in self.personas else 0

    def silent_human(self, now: float) -> str | None:
        """The human who has waited longest, if long enough."""
        waiting = [
            (now - self.last_spoke_at.get(label, 0.0), label)
            for label in self.humans
            if label not in self.speaking_humans
        ]
        waited, label = max(waiting, default=(0.0, None))
        return label if waited >= SILENT_INVITE_SECONDS else None

    def bidders(self, *, closing: bool = False, count: int = 2) -> list[str]:
        """The AI seats that want the next turn most, strongest first."""
        order: list[str] = []
        exclude = self.last_speaker
        while len(order) < min(count, len(self.personas)):
            pool = {k: v for k, v in self.personas.items() if k not in order}
            chosen = panel.choose_next(
                pool,
                last_speaker=exclude,
                last_text=self.last_text,
                turn=self.turn,
                last_turn_of=self.last_turn_of,
                floor=self.floor_time,
                moderator=self.moderator,
                closing=closing,
                rng=self._rng,
            )
            if chosen is None:
                break
            order.append(chosen)
        return order

    def grant(self, now: float, *, closing: bool = False) -> tuple[str | None, str | None, str]:
        """(AI seat, cue, target), or (None, None, "") when the floor stays open."""
        if self.speaking_humans or not self.personas:
            return None, None, ""
        if self.humans and self.ai_run >= AI_RUN_LIMIT:
            quiet = max(
                self.humans, key=lambda h: now - self.last_spoke_at.get(h, 0.0), default=None
            )
            if self.ai_run == AI_RUN_LIMIT:
                self.ai_run += 1  # the invitation is asked once
                return self.moderator, "invite", quiet or ""
            return None, None, ""  # then the floor waits for a person
        if (quiet := self.silent_human(now)) is not None:
            self.last_spoke_at[quiet] = now
            return self.moderator, "invite", quiet
        chosen = self.bidders(closing=closing, count=1)
        return (chosen[0] if chosen else None), None, ""


def fill_seats(presets: list[dict], humans: int, target: int, seed: int) -> list[dict]:
    """The AI panelists for the empty seats, the same for the same seed."""
    wanted = max(0, min(len(presets), target - humans))
    return random.Random(seed).sample(presets, wanted)


def inner_circle(humans: list[str], elapsed: float, duration: float) -> set[str]:
    """Fishbowl: half the people speak in the first half, the others in the second."""
    ordered = sorted(humans)
    half = (len(ordered) + 1) // 2
    return set(ordered[:half] if elapsed < duration / 2 else ordered[half:] or ordered)


@dataclass
class Conduct:
    """Insults: warned the first time, muted the second, removed the third."""

    strikes: dict[str, int] = field(default_factory=dict)

    def note(self, label: str, text: str) -> str | None:
        if not panel.is_rude(text):
            return None
        self.strikes[label] = self.strikes.get(label, 0) + 1
        return ("warn", "mute", "remove")[min(self.strikes[label], 3) - 1]
