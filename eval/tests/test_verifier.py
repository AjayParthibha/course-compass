"""The independent verifier against the app's validator and against brute force."""

import random
from functools import cache
from itertools import product
from pathlib import Path

from app.catalog.store import get_catalog
from app.planner.initial import seed_slots
from app.planner.validate import validate
from app.requirements.loader import load_program
from app.schemas.plans import Placement
from app.schemas.requirements import Program, Requirement, RequirementSet
from harness.scenario import load_scenarios
from verifier import verify
from verifier.check import _assign

EVAL = Path(__file__).resolve().parents[1]


@cache
def scenario_plans():
    catalog = get_catalog()
    out = {}
    for name in ("scenarios.yaml", "advisor_scenarios.yaml"):
        for s in load_scenarios(EVAL / name):
            # many scenarios share a history and a plan; each distinct one once
            key = repr((s.program, s.catalog_year, s.current, s.max_credits, s.history, s.plan))
            if key not in out:
                program = load_program(s.program, s.catalog_year)
                plan = seed_slots(s.placements(catalog), s.terms, s.current, program, catalog)
                out[key] = (s, program, plan)
    return list(out.values())


def test_blocking_problems_agree_with_the_app_on_random_edits():
    """Move, drop and copy planned courses at random; both checkers must call the same
    plans broken (prerequisite order, credits over the cap, a course planned twice)."""
    catalog = get_catalog()
    rng = random.Random(4701)
    plans = list(scenario_plans())
    for _ in range(300):
        s, _, plan = rng.choice(plans)
        future = s.terms[s.terms.index(s.current) + 1 :]
        plan = list(plan)
        for _ in range(rng.randint(1, 4)):
            planned = [p for p in plan if p.status == "planned" and p.course]
            if not planned:
                break
            p = rng.choice(planned)
            roll = rng.random()
            if roll < 0.6:
                plan[plan.index(p)] = p.model_copy(update={"term": rng.choice(future)})
            elif roll < 0.8:
                plan.remove(p)
            else:
                plan.append(p.model_copy(update={"id": p.id + "-copy", "term": rng.choice(future)}))
        caps = {rng.choice(future): rng.choice([12, 15])} if rng.random() < 0.3 else {}
        app = [v for v in validate(plan, s.terms, catalog, s.max_credits, caps) if v.blocking]
        ours = verify(plan, s.terms, catalog, max_credits=s.max_credits, term_caps=caps)
        assert bool(app) == bool(ours.blocking), (s.id, [v.message for v in app], ours.blocking)


def test_starter_plans_agree_with_the_app_and_meet_the_core():
    catalog = get_catalog()
    for s, program, plan in scenario_plans():
        report = verify(plan, s.terms, catalog, program, s.max_credits)
        app = [v for v in validate(plan, s.terms, catalog, s.max_credits) if v.blocking]
        assert report.ok == (not app), (s.id, report.blocking)
        for rid in ("intro", "core", "e4000"):
            assert report.requirements[rid] is True, (s.id, rid)


def test_the_assignment_matches_brute_force():
    """Every way to give each item to one of the rules it fits (or none)."""
    rng = random.Random(7)
    for _ in range(200):
        rules = {r: rng.randint(1, 2) for r in "abc"}
        edges = {i: rng.sample(list(rules), rng.randint(0, 3)) for i in range(rng.randint(0, 5))}
        best = 0
        for choice in product(*[[None, *edges[i]] for i in edges]):
            got = {r: sum(c == r for c in choice) for r in rules}
            if all(got[r] <= rules[r] for r in rules):
                best = max(best, sum(got.values()))
        assert sum(_assign(edges, rules).values()) == best


def test_a_course_counts_once_and_an_open_slot_only_for_its_rule():
    catalog = get_catalog()
    rules = [
        Requirement(id="a", label="a", kind="courses", courses=["CS 3110"]),
        Requirement(id="b", label="b", kind="courses", courses=["CS 3110", "CS 4820"], count=1),
        Requirement(id="c", label="c", kind="courses", courses=["CS 4410"], count=1),
    ]
    program = Program(
        id="t",
        label="t",
        college="t",
        catalog_year="x",
        sets=[
            RequirementSet(id="t", label="t", catalog_year="x", source_url="x", requirements=rules)
        ],
    )

    def plan(*items):
        """Course codes, or a rule id for an open slot."""
        out = []
        for i, item in enumerate(items):
            course, slot = (item, None) if " " in item else (None, item)
            out.append(
                Placement(
                    id=str(i), term="FA25", course=course, slot=slot, credits=3, status="completed"
                )
            )
        return out

    met = verify(plan("CS 3110"), ["FA25"], catalog, program).requirements
    assert (met["a"], met["b"]) in ((True, False), (False, True))
    met = verify(plan("CS 3110", "CS 4820", "c"), ["FA25"], catalog, program).requirements
    assert met == {"a": True, "b": True, "c": True}
    met = verify(plan("CS 3110", "CS 4820", "a"), ["FA25"], catalog, program).requirements
    assert met["c"] is False
