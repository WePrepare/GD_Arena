"""/api/v1/coaching: the skill profile, the next plan, drills and retries."""

import uuid

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from services.auth.deps import CurrentUser, SessionDep
from services.coaching import retry, service
from services.coaching.models import Drill
from services.common.errors import NotFoundError
from services.practice.personas import PRESETS, resolve_personas
from services.session import service as session_service
from services.session.models import Difficulty
from services.session.schemas import SessionCreate, SessionOut
from services.topics import FALLBACK

router = APIRouter(prefix="/api/v1/coaching", tags=["coaching"])

BASELINE_TOPIC = "Should companies make remote work the default?"


class PlanRequest(BaseModel):
    # The ceiling the student chose: the director never goes above it.
    level: Difficulty = Difficulty.INTERMEDIATE


class StartRequest(PlanRequest):
    topic: str | None = Field(default=None, min_length=5, max_length=500)
    drill_id: uuid.UUID | None = None


class RetryRequest(BaseModel):
    seconds: float = Field(ge=0)


def _drill(d: Drill) -> dict:
    return {
        "id": str(d.id),
        "skill": d.skill,
        "instructions": d.instructions,
        "pass_mark": d.pass_mark,
        "status": d.status,
        "result": d.result,
        "moments": d.moments,
    }


async def _plan(db, user, level: str) -> tuple[dict, dict, list[Drill]]:
    current = service.profile(await service.skill_history(db, user.id))
    drills = await service.open_drills(db, user.id)
    done = next((d for d in drills if d.status in {"passed", "missed"}), None)
    last = None if done is None else done.status == "passed"
    return service.direct(current, level, last_passed=last), current, drills


@router.get("/profile")
async def profile(
    db: SessionDep, user: CurrentUser, level: Difficulty = Difficulty.INTERMEDIATE
) -> dict:
    plan, current, drills = await _plan(db, user, str(level))
    return {"skills": current, "plan": plan, "drills": [_drill(d) for d in drills]}


@router.post("/start", response_model=SessionOut, status_code=status.HTTP_201_CREATED)
async def start(payload: StartRequest, db: SessionDep, user: CurrentUser) -> SessionOut:
    """Cast a practice from the director's plan, or run one drill."""
    plan, current, _ = await _plan(db, user, str(payload.level))
    focus, minutes, drill = plan["focus"], plan["minutes"], None
    if payload.drill_id:
        drill = await db.get(Drill, payload.drill_id)
        if drill is None or drill.user_id != user.id:
            raise NotFoundError("no such drill")
        focus, minutes = drill.skill, service.DRILLS[drill.skill][2]
    # A baseline is calm; drills and later sessions are cast for the focus skill.
    size = service.PANELS[focus]["panel_size"] if focus else plan["panel_size"]
    sessions = max((v["sessions"] for v in current.values()), default=0)
    topics = [t for group in FALLBACK.values() for t in group]
    topic = payload.topic or (BASELINE_TOPIC if not focus else topics[sessions % len(topics)])
    keys = sorted(PRESETS)
    start_at = sessions % len(keys)
    chosen = (keys[start_at:] + keys[:start_at])[:size]
    gd = await session_service.create_session(
        db,
        user,
        SessionCreate(
            topic=topic,
            difficulty=plan["pressure"],
            min_participants=1,
            max_participants=1,
            duration_seconds=minutes * 60,
            preparation_seconds=20,
            video_required=False,
            mode="solo",
            personas=resolve_personas([{"preset": key} for key in chosen]),
        ),
    )
    gd.focus_skill = focus
    gd.drill_id = drill.id if drill else None
    await db.flush()
    return SessionOut.model_validate(gd)


@router.post(
    "/sessions/{session_id}/retry",
    response_model=SessionOut,
    status_code=status.HTTP_201_CREATED,
)
async def retry_moment(
    session_id: uuid.UUID, payload: RetryRequest, db: SessionDep, user: CurrentUser
) -> SessionOut:
    gd = await retry.create(db, session_id, user, payload.seconds)
    return SessionOut.model_validate(gd)


@router.get("/sessions/{session_id}/compare")
async def compare(session_id: uuid.UUID, db: SessionDep, user: CurrentUser) -> dict:
    return await retry.compare(db, session_id, user)


@router.get("/sessions/{session_id}/events")
async def events(session_id: uuid.UUID, db: SessionDep, user: CurrentUser) -> list[dict]:
    return await retry.replay_log(db, session_id, user)
