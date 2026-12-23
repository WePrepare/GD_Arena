import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from services.auth.deps import SessionDep, require_role
from services.auth.models import Role, User
from services.briefs import service
from services.briefs.models import TopicBrief

router = APIRouter(prefix="/api/v1/briefs", tags=["briefs"])

Reviewer = Annotated[User, Depends(require_role(Role.REVIEWER, Role.ADMIN))]


class DraftIn(BaseModel):
    topic: str = Field(min_length=5, max_length=500)


class ApproveIn(BaseModel):
    facts: str = Field(max_length=4000)


def _out(b: TopicBrief) -> dict:
    return {"id": str(b.id), "topic": b.topic, "facts": b.facts, "status": b.status}


@router.get("")
async def list_briefs(db: SessionDep, user: Reviewer) -> list[dict]:
    return [_out(b) for b in await service.bank(db)]


@router.post("", status_code=201)
async def draft_brief(payload: DraftIn, db: SessionDep, user: Reviewer) -> dict:
    return _out(await service.draft(db, payload.topic))


@router.put("/{brief_id}")
async def approve_brief(
    brief_id: uuid.UUID, payload: ApproveIn, db: SessionDep, user: Reviewer
) -> dict:
    return _out(await service.approve(db, brief_id, user.id, payload.facts))
