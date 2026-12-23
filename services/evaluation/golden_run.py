"""Regression check for prompts and models: `python -m services.evaluation.golden_run`.

Each file in `golden/` is a discussion with the order a person would rank the
speakers in. A change that stops matching it should not ship. Needs a real
model; with the stub provider the order means nothing.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from services.common.contracts import RollingState, TranscriptSegment
from services.evaluation.graph import run_graph
from services.evaluation.validation import rank_agreement
from services.llm import get_llm_provider
from services.metrics.engine import SpeakerSpan, compute_metrics
from services.session.models import DEFAULT_WEIGHTS

GOLDEN = Path(__file__).parent / "golden"
MIN_AGREEMENT = 0.5
MAX_SPREAD = 2.0  # points out of 100


async def score(case: dict) -> dict[str, float]:
    segments = [
        TranscriptSegment(
            session_id=case["name"],
            candidate_id=s["speaker"],
            start=s["start"],
            end=s["end"],
            text=s["text"],
            confidence=0.95,
        )
        for s in case["segments"]
    ]
    spans = [
        SpeakerSpan(candidate_label=s.candidate_id, start=s.start, end=s.end) for s in segments
    ]
    labels = sorted({s.candidate_id for s in segments})
    final = await run_graph(
        session_id=f"golden-{case['name']}",
        topic=case["topic"],
        gd_type=case.get("gd_type", "general"),
        duration_seconds=case["duration_seconds"],
        candidates=labels,
        segments=segments,
        metrics=compute_metrics(case["name"], spans, segments, labels),
        rolling_state=RollingState.empty(case["name"]),
        weights=DEFAULT_WEIGHTS,
    )
    return {label: result.overall for label, result in final.get("scores", {}).items()}


async def run(folder: Path = GOLDEN) -> list[dict]:
    results = []
    for path in sorted(folder.glob("*.json")):
        case = json.loads(path.read_text(encoding="utf-8"))
        scores = await score(case)
        expected = case["expect_order"]
        agreement = rank_agreement(expected, sorted(scores, key=lambda k: -scores[k]))
        passed = set(expected) <= set(scores) and (agreement or 0) >= MIN_AGREEMENT
        results.append(
            {"case": case["name"], "scores": scores, "agreement": agreement, "passed": passed}
        )
    return results


async def spread(runs: int, folder: Path = GOLDEN) -> list[dict]:
    """Score each case several times: the same words must get nearly the same score."""
    results = []
    for path in sorted(folder.glob("*.json")):
        case = json.loads(path.read_text(encoding="utf-8"))
        scores = [await score(case) for _ in range(runs)]
        worst = max(
            max(s.get(k, 0) for s in scores) - min(s.get(k, 0) for s in scores)
            for k in case["expect_order"]
        )
        results.append({"case": case["name"], "spread": worst, "passed": worst <= MAX_SPREAD})
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reruns", type=int, default=0, help="check repeat scoring instead")
    reruns = parser.parse_args().reruns
    if get_llm_provider().name == "stub":
        print("no model configured: set LLM_PROVIDER and a key to run the golden sessions")
        sys.exit(2)
    results = asyncio.run(spread(reruns) if reruns > 1 else run())
    print(json.dumps(results, indent=2))
    sys.exit(0 if results and all(r["passed"] for r in results) else 1)


if __name__ == "__main__":
    main()
