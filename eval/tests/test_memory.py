"""The memory and grounding harnesses, offline with the scripted advisor."""

import asyncio
import json
from types import SimpleNamespace

from app.advisor import providers
from app.config import get_settings
from app.models import Base, engine
from harness import grounding, memory


def test_a_scripted_run_fills_every_measure(monkeypatch):
    monkeypatch.setattr(get_settings(), "advisor_provider", "scripted")
    Base.metadata.create_all(engine)
    case = memory.load_cases(memory.ROOT / "memory_scenarios.yaml")[0]
    row = asyncio.run(memory.run_case(case, memory=False, judge=False))
    for key in ("s2_fit", "s2_reasked", "s3_fit", "s3_stale", "old_active", "commit", "model"):
        assert key in row
    assert row["memory"] is False and row["model"] == "scripted"


def test_question_topics_come_from_the_dimension_or_the_words():
    q = SimpleNamespace(dimension=None, question="Which area of CS do you most want to explore?")
    assert memory.topic(q) == "interest"
    q = SimpleNamespace(dimension=None, question="What are you planning after you graduate?")
    assert memory.topic(q) == "career_track"
    assert memory.topic(SimpleNamespace(dimension="grad_school", question="")) == "career_track"


def test_the_opening_message_says_what_the_student_wants():
    text = memory.opener({"interest": "security", "career_track": "industry"})
    assert "security" in text and "industry" in text


def test_the_judge_counts_unsupported_claims_and_invented_ratings(monkeypatch):
    monkeypatch.setattr(get_settings(), "advisor_provider", "scripted")
    claims = [
        {"claim": "CS 4410 needs CS 3410", "kind": "course_fact", "supported": True,
         "presented_as_official": False},
        {"claim": "Students rate it 4.8", "kind": "rating_or_review", "supported": False,
         "presented_as_official": True},
        {"claim": "It runs every spring", "kind": "course_fact", "supported": False,
         "presented_as_official": False},
    ]  # fmt: skip
    monkeypatch.setattr(providers, "SCRIPTED_COMPLETE", lambda i, p: json.dumps({"claims": claims}))
    verdict = asyncio.run(grounding.judge("CS 4410 is great.", "TOOL RESULT: ..."))
    assert verdict["claims"] == 3 and verdict["unsupported"] == 2
    assert verdict["invented_ratings"] == 1 and verdict["opinion_as_official"] == 1
    assert asyncio.run(grounding.judge("", ""))["claims"] == 0


def test_the_judge_sees_everything_the_advisor_saw(monkeypatch):
    from app.models import SessionLocal

    monkeypatch.setattr(get_settings(), "advisor_provider", "scripted")
    Base.metadata.create_all(engine)
    case = memory.load_cases(memory.ROOT / "memory_scenarios.yaml")[0]
    with SessionLocal() as db:
        st = memory.make_student(db, case.scenario())
        out = asyncio.run(memory.session(db, st, "Can you make a semester lighter?", {}))
        material = grounding.evidence(db, [out["convo"]])
    assert "max 18 credits/term" in material  # the per-turn context, not only tool output
    assert "WHAT THE get_plan_state TOOL RETURNS" in material
    assert "STUDENT: Can you make a semester lighter?" in material
