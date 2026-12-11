"""Contribution graph, six skills, verifier, second judge, agreement and coaching."""

from services.coaching.service import direct, profile
from services.common.config import settings
from services.common.contracts import (
    CandidateMetrics,
    EvaluationOutput,
    EvidenceItem,
    TranscriptSegment,
)
from services.evaluation import contribution_graph, second_judge, skills, validation, verifier
from services.llm import set_llm_provider
from services.llm.base import LLMResult


def seg(who, start, text, confidence=0.9):
    return TranscriptSegment(
        session_id="s",
        candidate_id=who,
        start=start,
        end=start + 5,
        text=text,
        confidence=confidence,
    )


TALK = [
    seg("B", 0, "Remote work saves commuting time."),
    seg("A", 6, "Building on that, the saved hours go into learning."),
    seg("B", 12, "Asha, what do you think about juniors?"),
    seg("A", 18, "Juniors lose mentoring unless teams schedule it."),
    seg("A", 90, "To sum up, Bharat raised time and we agreed juniors need mentoring."),
]


class Fake:
    name, model = "fake", "fake"

    def __init__(self, data):
        self.data = data

    async def complete_json(self, **_):
        return LLMResult(data=self.data, model="fake")


def _labels(*rows):
    return {"lines": [{"line": i, "type": t, "responds_to": r} for i, (t, r) in enumerate(rows)]}


async def test_model_graph_counts_new_points_and_uptake(monkeypatch):
    monkeypatch.setattr(settings, "evaluation_graph_model", True)
    set_llm_provider(
        Fake(_labels(("new", -1), ("build", 0), ("question", 1), ("new", 2), ("summary", 3)))
    )
    graph = await contribution_graph.build(TALK, {"A", "B"})
    counted = contribution_graph.counts(graph)
    assert graph["source"] == "model"
    assert counted["B"]["taken_up"] == 1  # A built on it
    assert counted["A"]["new"] == 1 and counted["A"]["contributions"] == 3


async def test_a_failed_model_graph_falls_back_and_says_uptake_is_unknown(monkeypatch):
    monkeypatch.setattr(settings, "evaluation_graph_model", True)
    set_llm_provider(Fake({"nonsense": 1}))
    graph = await contribution_graph.build(TALK, {"A", "B"})
    assert graph["source"] == "rules"
    assert contribution_graph.counts(graph)["A"]["taken_up"] is None


def _metrics(**changes):
    base = dict(
        session_id="s",
        candidate_id="A",
        speaking_seconds=15,
        participation_ratio=0.5,
        turns=3,
        interruptions=0,
        responses=2,
        questions=0,
    )
    return CandidateMetrics(**{**base, **changes})


def _skills(graph, metrics, moments=()):
    return skills.compute(
        "A", graph, metrics, list(moments), seats=2, names=["Bharat"], duration_seconds=300
    )


def test_six_skills_are_numbers_from_code_and_silence_is_not_zero():
    graph = contribution_graph.from_rules(TALK, {"A", "B"})
    graph["nodes"][4]["type"] = "summary"
    result = _skills(graph, _metrics(), [{"missed": False, "seconds": 12}])
    assert set(result) == set(skills.SKILLS)
    assert result["closing"]["score"] == 8.0  # a summary naming one other speaker
    assert result["giving_way"]["score"] == 10.0

    silent = _skills({"source": "rules", "nodes": []}, _metrics(turns=0, participation_ratio=0))
    assert silent["adding"]["score"] is None and silent["entering"]["score"] is None


def test_talking_longer_does_not_raise_any_skill():
    graph = contribution_graph.from_rules(TALK, {"A", "B"})
    even = _skills(graph, _metrics(participation_ratio=0.5))
    hog = _skills(graph, _metrics(participation_ratio=0.9, speaking_seconds=200))
    for name in skills.SKILLS:
        if even[name]["score"] is not None:
            assert hog[name]["score"] <= even[name]["score"]


def _output(*evidence, dimension="content", score=7.0):
    return EvaluationOutput(
        candidate_id="A",
        dimension=dimension,
        score=score,
        confidence=0.8,
        evidence=[EvidenceItem(timestamp=t, summary=s) for t, s in evidence],
    )


async def test_the_verifier_removes_claims_that_do_not_hold(monkeypatch):
    good = _output(
        ("00:06", 'Said "the saved hours go into learning"'),
        ("00:18", "Raised mentoring for juniors"),
        ("00:18", 'Said "robots will take every job"'),  # never said
        ("04:00", "Spoke about climate"),  # nobody spoke then
    )
    thin = _output(("00:06", "Mentioned learning"), dimension="behavior")
    set_llm_provider(Fake({"supported": [True, True, True]}))
    kept, missing = await verifier.verify({"A": [good, thin]}, TALK)
    assert [o.dimension for o in kept["A"]] == ["content"]
    assert len(kept["A"][0].evidence) == 2
    assert missing == {"A": ["behavior"]}

    # The quote exists but does not support the claim.
    set_llm_provider(Fake({"supported": [True, False]}))
    kept, missing = await verifier.verify({"A": [good]}, TALK)
    assert kept["A"] == [] and missing == {"A": ["content"]}


def test_unclear_audio_cannot_be_quoted():
    item = EvidenceItem(timestamp="00:06", summary="Said something")
    assert verifier.lines_for(item, "A", [seg("A", 6, "mumble", confidence=0.3)]) == []


def test_two_judges_are_averaged_and_a_wide_gap_is_flagged():
    combined, flags = second_judge.combine(
        {"A": [_output(score=8.0)]}, {"A": [_output(score=5.0)]}
    )
    assert combined["A"][0].score == 6.5
    assert combined["A"][0].confidence == 0.4
    assert flags == ["A/content: judges differ by 3.0"]


async def test_agreement_with_moderators_and_pairwise_ranking():
    result = validation.report(
        [
            {
                "scores": {"A": 80, "B": 60, "C": 40},
                "speaking_seconds": {"A": 10, "B": 50, "C": 90},
                "moderator_ranks": [["A", "B", "C"], ["A", "B", "C"]],
            }
        ]
    )
    assert result["product_agreement"] == 1.0
    assert result["speaking_time_baseline"] == -1.0

    set_llm_provider(Fake({"moved_more": "second"}))
    assert await validation.rank_contributions(["a", "b", "c"]) == [2, 1, 0]


def test_the_director_targets_the_weakest_skill_within_the_chosen_level():
    history = [{s: {"score": 9.0} for s in skills.SKILLS} | {"closing": {"score": 8.0}}]
    plan = direct(profile(history), "intermediate", last_passed=True)
    assert plan["focus"] == "closing"
    assert plan["pressure"] == "intermediate"  # never above what the student chose
    assert direct(profile([]), "advanced")["focus"] is None


async def test_the_golden_sessions_pass_only_in_the_expected_order(monkeypatch):
    from services.evaluation import golden_run

    cases = (({"B": 80, "A": 70, "C": 30}, True), ({"C": 80, "A": 70, "B": 3}, False))
    for scores, passes in cases:

        async def fake(case, scores=scores):
            return scores

        monkeypatch.setattr(golden_run, "score", fake)
        assert [r["passed"] for r in await golden_run.run()] == [passes]
