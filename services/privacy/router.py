"""Consent, your data, re-evaluation, booking, the placement view and admin roles."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field

from services.auth import repository as auth_repo
from services.auth.deps import CurrentUser, SessionDep, require_role
from services.auth.models import Role, User
from services.common.config import settings
from services.common.errors import NotFoundError
from services.privacy import booking, placement, service

router = APIRouter(prefix="/api/v1", tags=["privacy"])

Officer = Annotated[User, Depends(require_role(Role.PLACEMENT, Role.ADMIN))]
Organiser = Annotated[User, Depends(require_role(Role.HOST, Role.PLACEMENT, Role.ADMIN))]
Admin = Annotated[User, Depends(require_role(Role.ADMIN))]


class ConsentIn(BaseModel):
    kind: Literal["recording", "share_readiness"]
    session_id: uuid.UUID | None = None


class ReviewIn(BaseModel):
    reason: str = Field(min_length=5, max_length=1000)


class SlotIn(BaseModel):
    starts_at: datetime
    seats: int = Field(default=5, ge=2, le=8)
    topic: str = Field(min_length=5, max_length=500)


class RoleIn(BaseModel):
    role: Role | None = None
    college_id: str | None = Field(default=None, max_length=40)


@router.get("/privacy/consent")
async def get_consent(db: SessionDep, user: CurrentUser) -> dict:
    given = await service.consents(db, user.id)
    current = [c for c in given if c.version == settings.consent_version]
    return {
        "version": settings.consent_version,
        "required": settings.consent_required,
        "retention_days": settings.audio_retention_days,
        "recording": any(c.kind == service.RECORDING for c in current),
        "share_readiness": any(c.kind == service.SHARE_READINESS for c in given),
    }


@router.post("/privacy/consent", status_code=status.HTTP_204_NO_CONTENT)
async def give_consent(payload: ConsentIn, db: SessionDep, user: CurrentUser) -> None:
    await service.grant(db, user, payload.kind, payload.session_id)


@router.delete("/privacy/consent/{kind}", status_code=status.HTTP_204_NO_CONTENT)
async def withdraw_consent(
    kind: Literal["recording", "share_readiness"], db: SessionDep, user: CurrentUser
) -> None:
    await service.withdraw(db, user, kind)


@router.get("/privacy/export")
async def export_data(db: SessionDep, user: CurrentUser) -> dict:
    return await service.export(db, user)


@router.delete("/privacy/sessions/{session_id}")
async def delete_data(session_id: uuid.UUID, db: SessionDep, user: CurrentUser) -> dict:
    return {"deleted": await service.delete_session_data(db, session_id, user)}


@router.post("/privacy/sessions/{session_id}/re-evaluation", status_code=202)
async def re_evaluation(
    session_id: uuid.UUID, payload: ReviewIn, db: SessionDep, user: CurrentUser
) -> dict:
    row = await service.request_review(db, session_id, user, payload.reason)
    return {"evaluation_version": row.evaluation_version}


@router.get("/slots")
async def list_slots(db: SessionDep, user: CurrentUser) -> list[dict]:
    return await booking.upcoming(db, user)


@router.post("/slots", status_code=status.HTTP_201_CREATED)
async def create_slot(payload: SlotIn, db: SessionDep, user: Organiser) -> dict:
    slot = await booking.create_slot(db, user, payload.starts_at, payload.seats, payload.topic)
    return {"id": str(slot.id)}


@router.post("/slots/{slot_id}/book", status_code=status.HTTP_204_NO_CONTENT)
async def book_slot(slot_id: uuid.UUID, db: SessionDep, user: CurrentUser) -> None:
    await booking.book(db, slot_id, user)


@router.get("/placement")
async def placement_view(db: SessionDep, user: Officer) -> dict:
    return {
        "students": await placement.readiness(db, user),
        "rooms": await placement.room_health(db, user),
    }


@router.patch("/admin/users/{email}", status_code=status.HTTP_204_NO_CONTENT)
async def set_role(email: str, payload: RoleIn, db: SessionDep, user: Admin) -> None:
    target = await auth_repo.get_user_by_email(db, email.lower())
    if target is None:
        raise NotFoundError("no such user")
    if payload.role is not None:
        target.role = payload.role.value
    if payload.college_id is not None:
        target.college_id = payload.college_id or None
    await db.flush()
