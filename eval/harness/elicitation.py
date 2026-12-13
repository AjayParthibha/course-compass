"""Scoring question strategies against what the student would have said.

Each elicitation scenario hides some preferences. The ideal top picks are the slot's
ranking with all of them known. A strategy asks its questions, a scripted student
answers each one from the hidden preferences (and has nothing to say on a dimension
they hold no preference on), and the top picks after those answers are compared with
the ideal. A question is unnecessary when leaving its answer out gives the same top
picks. Three strategies:

  adaptive  planner/elicit.py: ask only when likely answers lead to different picks
  fixed     onboarding's three questions, every time (the proposal's baseline)
  never     recommend from the profile alone
"""

from datetime import datetime

from app.planner.elicit import plan_question
from app.planner.eligible import list_eligible
from app.planner.recommend import rank, standard_courses
from app.schemas.profile import ProfileFact
from harness.scenario import Scenario

TOP = 3
# onboarding's questions (web/src/features/onboarding/goals.ts), asked in this order
QUESTIONNAIRE = ["career_track", "interest", "term_load"]
# the hidden dimensions a question can bring out: "what are you planning after
# graduating?" is answered with a career or with grad school
COVERS = {
    "career_track": ("career_track", "grad_school"),
    "interest": ("interest",),
    "term_load": ("term_load",),
}


def facts(prefs: dict[str, str]) -> list[ProfileFact]:
    when = datetime.now()
    return [
        ProfileFact(
            id=i, dimension=d, value=v, text=v, status="stated", created_at=when, updated_at=when
        )
        for i, (d, v) in enumerate(prefs.items(), 1)
    ]


def answer(dimension: str, hidden: dict[str, str]) -> dict[str, str]:
    return {d: v for d, v in hidden.items() if d in COVERS.get(dimension, (dimension,))}


def score(s: Scenario, catalog, program, strategy: str) -> dict | None:
    if s.request.slot is None:
        return None
    rid = s.request.slot.requirement
    req = next((r for r in program.all_requirements() if r.id == rid), None)
    if req is None:
        raise ValueError(f"{s.id}: no requirement {rid}")
    placements = s.placements(catalog)
    courses = list_eligible(req, s.request.slot.term, placements, catalog)
    standard = standard_courses(program)

    def top(prefs: dict[str, str]) -> list[str]:
        ranking = rank(courses, facts(prefs), placements, catalog, standard)
        return [r.course.code for r in ranking.courses[:TOP]]

    reason = ""
    if strategy == "never":
        asked = []
    elif strategy == "fixed":
        asked = list(QUESTIONNAIRE)
    else:
        plan = plan_question(
            courses, facts(s.profile), placements, catalog, standard, req.label.lower()
        )
        asked = [plan.ask.dimension] if plan.ask else []
        reason = plan.reason
    answers = {d: answer(d, s.hidden_preferences) for d in asked}

    def told(skip: str | None = None) -> dict[str, str]:
        out = dict(s.profile)
        for d, a in answers.items():
            if d != skip:
                out.update(a)
        return out

    picks = top(told())
    ideal = top({**s.profile, **s.hidden_preferences})
    unnecessary = [d for d in asked if set(top(told(skip=d))) == set(picks)]
    return {
        "predicted": "needs_info" if asked else "feasible",
        "eligible": len(courses),
        "questions": len(asked),
        "asked": " ".join(asked),
        "unnecessary": len(unnecessary),
        "picks": " | ".join(picks),
        "ideal": " | ".join(ideal),
        "overlap": len(set(picks) & set(ideal)),
        "top": len(ideal),
        "matches_ideal": set(picks) == set(ideal),
        "reason": reason,
    }
