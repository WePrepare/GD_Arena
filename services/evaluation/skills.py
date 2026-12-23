"""The six skills, each a number computed in code from the graph and the measures.

None means "not enough to say", never zero. Speaking time alone raises nothing.
"""

import re

from services.common.contracts import CandidateMetrics
from services.evaluation.contribution_graph import counts

SKILLS = ("entering", "adding", "building", "giving_way", "steering", "closing")
NAMES = {
    "entering": "Entering",
    "adding": "Adding something new",
    "building": "Building on others",
    "giving_way": "Giving way",
    "steering": "Steering",
    "closing": "Closing",
}
_STEER_RE = re.compile(
    r"\b(let'?s (move|look|turn|come back)|next (point|question|issue)|"
    r"what do you think|your (view|take|thoughts)|we have not|we haven'?t|"
    r"to frame|the real question|can we agree)\b",
    re.IGNORECASE,
)


def _skill(score: float | None, basis: str) -> dict:
    return {"score": None if score is None else round(max(0.0, min(10.0, score)), 1), "basis": basis}


def compute(
    label: str,
    graph: dict,
    metrics: CandidateMetrics,
    moments: list[dict],
    *,
    seats: int,
    names: list[str],
    duration_seconds: float,
) -> dict[str, dict]:
    mine = [n for n in graph["nodes"] if n["speaker"] == label]
    row = counts(graph).get(label)
    total = len(mine)

    offered = len(moments)
    taken = sum(1 for m in moments if not m.get("missed"))
    first = min((n["start"] for n in mine), default=None)
    if first is None:
        entering = _skill(0.0 if offered else None, f"no contribution; {offered} openings offered")
    else:
        # Early entry earns full marks; one that comes at the very end earns none.
        early = 10.0 * max(0.0, 1.0 - first / max(duration_seconds * 0.6, 1.0))
        score = early if not offered else (early + 10.0 * taken / offered) / 2
        entering = _skill(
            score, f"first spoke at {int(first)} s; took {taken} of {offered} openings"
        )

    if not row:
        silent = _skill(None, "no contribution to measure")
        return {"entering": entering, **{s: silent for s in SKILLS if s != "entering"}}

    adding = _skill(10.0 * row["new"] / total, f"{row['new']} new points in {total}")
    if row["taken_up"] is not None and row["new"]:
        adding["basis"] += f"; others took up {row['taken_up']}"

    linked = sum(
        1
        for n in mine
        if n["responds_to"] is not None and n["type"] in ("build", "challenge", "question")
    )
    building = _skill(10.0 * linked / total, f"{linked} of {total} extended or tested a point")

    share, even = metrics.participation_ratio, 1.0 / max(seats, 1)
    over = max(0.0, share - even) / max(1.0 - even, 0.01)
    cut_rate = min(1.0, metrics.interruptions / total)
    giving_way = _skill(
        10.0 * (1.0 - min(1.0, over + cut_rate)),
        f"{metrics.interruptions} interruptions; {share:.0%} of the floor "
        f"against an even {even:.0%}",
    )

    others = [n.lower() for n in names if n]
    moves = sum(
        1
        for n in mine
        if _STEER_RE.search(n["text"])
        or (n["text"].rstrip().endswith("?") and any(o in n["text"].lower() for o in others))
    )
    steering = _skill(min(10.0, 4.0 * moves), f"{moves} lines framed, invited or moved the group on")

    summaries = [n for n in mine if n["type"] == "summary"]
    if not summaries:
        closing = _skill(0.0, "no summary offered")
    else:
        last = summaries[-1]["text"].lower()
        cited = sum(1 for o in others if o in last)
        closing = _skill(
            6.0 + min(4.0, 2.0 * cited), f"summarised, naming {cited} other speaker(s)"
        )

    return {
        "entering": entering,
        "adding": adding,
        "building": building,
        "giving_way": giving_way,
        "steering": steering,
        "closing": closing,
    }


def weakest(skills: dict[str, dict]) -> str | None:
    measured = [(v["score"], SKILLS.index(k), k) for k, v in skills.items() if v["score"] is not None]
    return min(measured)[2] if measured else None
