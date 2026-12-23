"""AI-suggested discussion topics.

`POST /api/v1/topics/suggest` returns one fresh topic — current affairs,
technology or business — so a candidate who has no topic in mind can let the
model pick. Falls back to a curated list when the LLM is the offline stub or
fails, so the button always works.
"""

import logging
import random

from fastapi import APIRouter
from pydantic import BaseModel, Field

from services.auth.deps import CurrentUser
from services.common.config import settings
from services.llm import LLMError, get_llm_provider

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/topics", tags=["topics"])

CATEGORIES = {
    "technical": "a technical or engineering question (AI, software, cloud, security, data, hardware)",
    "news": "a recent news development from the last year or two (technology, economy, policy, world events)",
    "incident": "a real, well-known incident or case (an outage, data breach, corporate failure, layoff, product recall or scandal) and what it should teach us",
    "controversial": "a genuinely controversial, polarising question where reasonable people disagree strongly",
    "any": "anything interesting: technical, recent news, a real incident or a controversy",
}

FALLBACK = {
    "technical": [
        "Will AI coding assistants reduce the need for junior developers?",
        "Should open-source AI models be restricted for safety reasons?",
        "Is a microservices architecture overused for early-stage products?",
        "Should companies replace passwords with passkeys entirely?",
    ],
    "news": [
        "Should India prioritise manufacturing or services for the next decade of growth?",
        "Should social media be age-restricted by law?",
        "Can renewable energy alone meet rising power demand by 2035?",
        "Are tariffs an effective tool to protect domestic industry?",
    ],
    "incident": [
        "The 2024 CrowdStrike outage grounded flights worldwide: should critical software updates be rolled out slowly?",
        "After major data breaches, should executives be held personally liable?",
        "Did mass tech layoffs show that companies over-hired, or that they treat staff as disposable?",
        "Should a company be allowed to train AI on user data without explicit opt-in?",
    ],
    "controversial": [
        "Should companies make remote work the default?",
        "Is hustle culture in startups sustainable?",
        "Should big tech be broken up to protect competition?",
        "Should AI-generated art be allowed to win awards?",
    ],
}

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["topic"],
    "properties": {"topic": {"type": "string"}},
}


class SuggestRequest(BaseModel):
    category: str = Field(default="any", max_length=30)
    avoid: str | None = Field(default=None, max_length=500)


class SuggestResponse(BaseModel):
    topic: str
    source: str  # "ai" | "fallback"


def _fallback(category: str, avoid: str | None) -> str:
    pool = FALLBACK.get(category) or [t for ts in FALLBACK.values() for t in ts]
    options = [t for t in pool if t != avoid] or pool
    return random.choice(options)


@router.post("/suggest", response_model=SuggestResponse)
async def suggest_topic(body: SuggestRequest, _user: CurrentUser) -> SuggestResponse:
    category = body.category if body.category in CATEGORIES else "any"
    if category == "any":
        category = random.choice([c for c in CATEGORIES if c != "any"])
    if settings.llm_provider != "stub":
        try:
            avoid = f" Do not repeat this one: {body.avoid!r}." if body.avoid else ""
            result = await get_llm_provider().complete_json(
                system=(
                    "You write group-discussion topics for placement and interview practice. "
                    "Each topic is a single debatable question or statement of at most 20 words, "
                    "specific, concrete and balanced enough that two sides can be argued. "
                    "No preamble, no quotation marks."
                ),
                prompt=f"Suggest one fresh topic: {CATEGORIES[category]}.{avoid}",
                schema=SCHEMA,
                max_tokens=200,
            )
            topic = str(result.data.get("topic", "")).strip().strip('"')
            if len(topic) >= 5:
                return SuggestResponse(topic=topic[:300], source="ai")
        except LLMError as exc:
            logger.warning("topic suggestion failed, using fallback", extra={"error": str(exc)})
    return SuggestResponse(topic=_fallback(category, body.avoid), source="fallback")
