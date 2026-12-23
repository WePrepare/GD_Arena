"""A second model judges each skill; a wide gap is flagged for a person."""

import logging

from services.common.config import settings
from services.common.contracts import EvaluationOutput
from services.llm import use_llm_provider

logger = logging.getLogger(__name__)


def second_provider():
    if not settings.second_judge_model:
        return None
    from services.llm.openai_provider import OpenAIProvider

    return OpenAIProvider(
        model=settings.second_judge_model,
        api_key=settings.fallback_llm_api_key.strip() or None,
        base_url=settings.fallback_llm_base_url.strip() or None,
    )


def combine(
    first: dict[str, list[EvaluationOutput]], second: dict[str, list[EvaluationOutput]]
) -> tuple[dict[str, list[EvaluationOutput]], list[str]]:
    """Average the two judges; returns the outputs and "label/dimension" disagreements."""
    disagreements: list[str] = []
    combined: dict[str, list[EvaluationOutput]] = {}
    for label, outputs in first.items():
        other = {o.dimension: o for o in second.get(label, [])}
        combined[label] = []
        for output in outputs:
            peer = other.get(output.dimension)
            if peer is None:
                combined[label].append(output)
                continue
            gap = abs(output.score - peer.score)
            confidence = (output.confidence + peer.confidence) / 2
            if gap > settings.judge_disagreement_points:
                disagreements.append(f"{label}/{output.dimension}: judges differ by {gap:.1f}")
                confidence /= 2
            combined[label].append(
                output.model_copy(
                    update={
                        "score": round((output.score + peer.score) / 2, 2),
                        "confidence": round(confidence, 3),
                    }
                )
            )
    return combined, disagreements


async def run_second(agents, context, packets, tools, provider):
    """Score every candidate again with `provider`."""
    from services.evaluation.agents.base import run_agent_batch

    outputs: dict[str, list[EvaluationOutput]] = {}
    with use_llm_provider(provider):
        for agent in agents:
            for run in await run_agent_batch(agent, context, packets, tools):
                if run.output is not None:
                    outputs.setdefault(run.candidate_label, []).append(run.output)
    return outputs
