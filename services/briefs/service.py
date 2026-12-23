import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.briefs.models import TopicBrief
from services.common.errors import NotFoundError
from services.llm import get_llm_provider
from services.observability.context import trace_context

_SCHEMA = {
    "type": "object",
    "required": ["facts"],
    "additionalProperties": False,
    "properties": {"facts": {"type": "array", "items": {"type": "string"}}},
}
_SYSTEM = (
    "Write a fact brief for a student group discussion: at most eight short, widely "
    "accepted facts, for both sides of the topic. Give a figure only if you are sure "
    "of it and name where it comes from. A person will check every line."
)


async def get(session: AsyncSession, topic: str) -> TopicBrief | None:
    return await session.scalar(select(TopicBrief).where(TopicBrief.topic == topic.strip()))


async def approved_facts(session: AsyncSession, topic: str) -> str:
    brief = await get(session, topic)
    return brief.facts if brief and brief.status == "approved" else ""


async def draft(session: AsyncSession, topic: str) -> TopicBrief:
    """A model's draft. It is not used until someone approves it."""
    with trace_context(purpose="brief"):
        result = await get_llm_provider().complete_json(
            system=_SYSTEM, prompt=f"Topic: {topic}", schema=_SCHEMA, max_tokens=900
        )
    facts = "\n".join(f"- {f.strip()}" for f in result.data.get("facts", []) if f.strip())
    brief = await get(session, topic)
    if brief is None:
        brief = TopicBrief(topic=topic.strip(), facts=facts)
        session.add(brief)
    else:
        brief.facts, brief.status, brief.reviewed_by = facts, "draft", None
    await session.flush()
    return brief


async def approve(
    session: AsyncSession, brief_id: uuid.UUID, reviewer_id: uuid.UUID, facts: str
) -> TopicBrief:
    brief = await session.get(TopicBrief, brief_id)
    if brief is None:
        raise NotFoundError("no such brief")
    brief.facts, brief.status, brief.reviewed_by = facts.strip(), "approved", reviewer_id
    await session.flush()
    return brief


async def bank(session: AsyncSession) -> list[TopicBrief]:
    result = await session.execute(select(TopicBrief).order_by(TopicBrief.topic).limit(500))
    return list(result.scalars())
