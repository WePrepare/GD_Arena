"""What a placement officer sees: their own college, only what students shared,
and no ranking of students anywhere (FR-29, NFR-19)."""

from statistics import mean

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.auth.models import User
from services.coaching import service as coaching
from services.common.errors import PermissionDeniedError
from services.evaluation.contribution_graph import counts
from services.evaluation.models import Report
from services.privacy.models import Consent
from services.privacy.service import SHARE_READINESS
from services.session.models import GDSession


def _college(officer: User) -> str:
    if not officer.college_id:
        raise PermissionDeniedError("your account is not linked to a college")
    return officer.college_id


async def readiness(session: AsyncSession, officer: User) -> list[dict]:
    result = await session.execute(
        select(User)
        .join(Consent, Consent.user_id == User.id)
        .where(
            User.college_id == _college(officer),
            Consent.kind == SHARE_READINESS,
            Consent.withdrawn_at.is_(None),
        )
        .order_by(User.full_name)  # by name: never by score
    )
    students = []
    for student in result.scalars().unique():
        history = await coaching.skill_history(session, student.id)
        students.append(
            {
                "name": student.full_name,
                "sessions": len(history),
                "skills": {k: v["score"] for k, v in coaching.profile(history).items()},
            }
        )
    return students


async def room_health(session: AsyncSession, officer: User) -> dict:
    result = await session.execute(
        select(Report)
        .join(GDSession, GDSession.id == Report.session_id)
        .where(GDSession.college_id == _college(officer), Report.candidate_label.is_(None))
    )
    top_shares, uptake = [], []
    for report in result.scalars():
        shares = list(report.body.get("participation", {}).values())
        if shares:
            top_shares.append(max(shares))
        graph = report.body.get("contribution_graph")
        if graph and graph.get("source") == "model":
            rows = counts(graph).values()
            new = sum(r["new"] for r in rows)
            if new:
                uptake.append(sum(r["taken_up"] or 0 for r in rows) / new)
    return {
        "rooms": len(top_shares),
        "average_largest_floor_share": round(mean(top_shares), 3) if top_shares else None,
        "average_ideas_taken_up": round(mean(uptake), 3) if uptake else None,
    }
