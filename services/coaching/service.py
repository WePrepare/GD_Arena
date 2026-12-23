"""Plan, practise, check: the coaching loop around the six skills.

All of it is code over numbers the evaluation already computed. The director
picks what to practise next; it never starts a session above the level the
student chose, and nothing here can change a score.
"""

import random
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.coaching.models import Drill
from services.evaluation import repository as eval_repo
from services.evaluation.skills import NAMES, SKILLS, weakest
from services.session.models import Difficulty, GDSession

LEVELS = [str(Difficulty.BEGINNER), str(Difficulty.INTERMEDIATE), str(Difficulty.ADVANCED)]
RECENT_SESSIONS = 5

# skill -> (instructions, pass mark out of 10, drill minutes)
DRILLS: dict[str, tuple[str, float, int]] = {
    "entering": ("Come into a fast discussion early and at five openings.", 6.0, 4),
    "adding": ("Make three points nobody has made. Check before you repeat one.", 6.0, 4),
    "building": ("Start each turn from someone's point: extend it or test it.", 6.0, 4),
    "giving_way": ("Let each speaker finish and keep your turns to two sentences.", 7.0, 4),
    "steering": ("Frame the question, bring a quiet member in, move the group on.", 5.0, 5),
    "closing": ("Close with a summary that names what two others argued.", 7.0, 3),
}
PANELS: dict[str, dict] = {
    "entering": {"panel_size": 4, "pace": "fast", "format": "open"},
    "adding": {"panel_size": 3, "pace": "steady", "format": "case"},
    "building": {"panel_size": 3, "pace": "steady", "format": "for_against"},
    "giving_way": {"panel_size": 4, "pace": "fast", "format": "for_against"},
    "steering": {"panel_size": 5, "pace": "steady", "format": "case"},
    "closing": {"panel_size": 3, "pace": "steady", "format": "open"},
}


def profile(history: list[dict]) -> dict:
    """Mean and trend per skill from past `skills` dicts, newest first."""
    result = {}
    for skill in SKILLS:
        values = [h[skill]["score"] for h in history if h.get(skill, {}).get("score") is not None]
        recent = values[:RECENT_SESSIONS]
        result[skill] = {
            "name": NAMES[skill],
            "score": round(sum(recent) / len(recent), 1) if recent else None,
            "trend": list(reversed(recent)),
            "sessions": len(values),
        }
    return result


async def skill_history(session: AsyncSession, user_id: uuid.UUID) -> list[dict]:
    reports = await eval_repo.list_reports_for_user(session, user_id)
    ordered = sorted(reports, key=lambda r: r.created_at, reverse=True)
    return [r.body["skills"] for r in ordered if r.body.get("skills")]


def direct(current: dict, chosen_level: str, *, last_passed: bool | None = None) -> dict:
    """The director: what to practise next, never above `chosen_level`."""
    focus = weakest(current)
    if focus is None:
        return {
            "focus": None,
            "why": "Start with a six-minute baseline so there is something to work from.",
            "format": "open",
            "panel_size": 3,
            "pace": "steady",
            "pressure": LEVELS[0],
            "minutes": 6,
        }
    cap = LEVELS.index(chosen_level) if chosen_level in LEVELS else 1
    # Pressure rises one step after a drill passed, and eases after one missed.
    score = current[focus]["score"]
    level = 0 if score < 4 else 1 if score < 7 else 2
    if last_passed is True:
        level += 1
    elif last_passed is False:
        level -= 1
    return {
        "focus": focus,
        "why": f"{NAMES[focus]} is your lowest measured skill ({score}/10).",
        "pressure": LEVELS[max(0, min(cap, level))],
        "minutes": 10,
        **PANELS[focus],
    }


async def after_report(
    session: AsyncSession,
    gd: GDSession,
    user_id: uuid.UUID,
    skills: dict,
    moments: list[dict],
) -> dict:
    """The end of a report: one focus skill, two moments and one drill.

    Also marks the drill this session was practising as passed or not.
    """
    if gd.drill_id:
        drill = await session.get(Drill, gd.drill_id)
        if drill is not None and drill.user_id == user_id:
            drill.result = skills.get(drill.skill, {}).get("score")
            passed = drill.result is not None and drill.result >= drill.pass_mark
            drill.status = "passed" if passed else "missed"
    focus = gd.focus_skill if gd.focus_skill in SKILLS else weakest(skills)
    if focus is None:
        return {}
    chosen = sorted(moments, key=lambda m: (not m.get("missed"), m["seconds"]))[:2]
    instructions, mark, minutes = DRILLS[focus]
    drill_id = None
    if not gd.assessed:
        await session.execute(
            Drill.__table__.update()
            .where(Drill.user_id == user_id, Drill.status == "open")
            .values(status="replaced")
        )
        drill = Drill(
            user_id=user_id,
            source_session_id=gd.id,
            skill=focus,
            instructions=instructions,
            pass_mark=mark,
            moments=chosen,
        )
        session.add(drill)
        await session.flush()
        drill_id = str(drill.id)
    return {
        "focus": focus,
        "focus_name": NAMES[focus],
        "moments": chosen,
        "drill": {
            "id": drill_id,
            "instructions": instructions,
            "pass_mark": mark,
            "minutes": minutes,
        },
        # A retry rebuilds the room, which only a solo practice can do.
        "can_retry": gd.mode == "solo" and not gd.assessed,
    }


async def open_drills(session: AsyncSession, user_id: uuid.UUID) -> list[Drill]:
    result = await session.execute(
        select(Drill).where(Drill.user_id == user_id).order_by(Drill.created_at.desc()).limit(20)
    )
    return list(result.scalars())


def sample_seeded(seed: int, items: list, count: int) -> list:
    """The same seed picks the same items, so a retried room is cast as before."""
    return random.Random(seed).sample(items, min(count, len(items)))
