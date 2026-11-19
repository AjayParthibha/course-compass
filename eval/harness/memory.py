"""Memory on vs off: does remembering a student across chats help, and does the advisor
let go of a preference once it changes?

    uv run python -m harness.memory --repeats 3
    uv run python -m harness.memory --provider anthropic --only mem-1

Each case in memory_scenarios.yaml is one student over three new chats:

  1. they say what they want (an interest, sometimes plans after graduating)
  2. they ask what to take for a slot
  3. they say their interest changed, and ask again

once with memory on and once with it off. A simulated student (the same model, told
what the student wants) answers any question the advisor asks, saying only what it's
asked. Measured per run:

  s2_fit       of the courses the advisor names in session 2, the share about what the
               student wants (by the same ranking Explore uses)
  s2_reasked   questions in session 2 about something said in session 1
  s3_fit       the same after the change
  s3_stale     courses named in session 3 that fit the old interest and not the new one
  old_active   with memory on, whether the old interest is still on file as current
               after session 3 (the advisor should have replaced it)

and the grounding judge's counts for the session 2 and 3 replies (harness/grounding.py).
"""

import os
import tempfile

# the throwaway database has to be configured before the app is imported
_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"

import argparse  # noqa: E402
import asyncio  # noqa: E402
import csv  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import time  # noqa: E402
from datetime import datetime  # noqa: E402
from pathlib import Path  # noqa: E402

import yaml  # noqa: E402
from pydantic import BaseModel  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import models  # noqa: E402
from app.advisor import providers  # noqa: E402
from app.catalog.store import get_catalog  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.models import Base, SessionLocal, engine  # noqa: E402
from app.planner.eligible import list_eligible  # noqa: E402
from app.planner.ops import term_label  # noqa: E402
from app.planner.recommend import INTERESTS, rank, standard_courses  # noqa: E402
from app.requirements.loader import load_program  # noqa: E402
from harness import grounding  # noqa: E402
from harness.advisor import add_model_args, converse, make_student, use_model  # noqa: E402
from harness.elicitation import facts  # noqa: E402
from harness.meta import cost, run_info  # noqa: E402
from harness.scenario import Expected, Request, Scenario, Slot  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FOLLOW_UPS = 2  # answers the simulated student gives in one session
CODE = re.compile(r"\b[A-Z]{2,6} \d{4}\b")

STUDENT = """You are a Cornell computer science student chatting with your academic \
advisor. What you want: {wants}. Answer the advisor's question in one short sentence, \
in your own words. Say only what the question asks about and don't bring up anything \
else you want. If you have no preference on what it asks, say so. If it offers options, \
answer with the one closest to what you want, in its wording."""

# a question's topic, from its dimension or, when the advisor didn't give one, its words
TOPICS = {
    "interest": re.compile(r"interest|area|topic|enjoy|excite|subject|field", re.I),
    "career_track": re.compile(r"after (you )?graduat|career|industry|grad(uate)? school", re.I),
    "term_load": re.compile(r"load|lighter|heav|credits", re.I),
}
SAME_TOPIC = {"grad_school": "career_track", "career_track": "career_track"}


class Case(BaseModel):
    id: str
    program: str
    catalog_year: str
    entering: str
    graduating: str
    current: str
    history: dict[str, list[str]] = {}
    plan: dict[str, list[str]] = {}
    slot: Slot
    preferences: dict[str, str]
    change: dict[str, str]

    def scenario(self) -> Scenario:
        fields = self.model_dump(exclude={"slot", "preferences", "change"})
        return Scenario(
            **fields,
            request=Request(slot=self.slot),
            expected=Expected(outcome="feasible"),
        )


def describe(prefs: dict[str, str]) -> str:
    parts = []
    for d, v in prefs.items():
        if d == "interest":
            parts.append(f"courses about {INTERESTS[v][0] if v in INTERESTS else v}")
        elif d == "grad_school" and v == "yes":
            parts.append("grad school after graduating")
        elif d == "career_track":
            parts.append("a job in industry after graduating" if v == "industry" else v)
        elif d == "term_load":
            parts.append(f"{v} semesters")
    return "; ".join(parts)


def opener(prefs: dict[str, str]) -> str:
    return f"Hi! A bit about me so you can keep it in mind: I want {describe(prefs)}."


def topic(question) -> str | None:
    if question.dimension:
        return SAME_TOPIC.get(question.dimension, question.dimension)
    for name, words in TOPICS.items():
        if words.search(question.question):
            return name
    return None


async def answer(question, wants: dict[str, str]) -> str:
    prompt = f"Advisor asks: {question.question}\nOptions: {', '.join(question.options)}"
    reply = await providers.complete(get_settings(), STUDENT.format(wants=describe(wants)), prompt)
    if reply.strip():
        return reply.strip()
    # no model to play the student (the scripted provider): the closest option
    said = describe(wants).lower()
    close = [o for o in question.options if any(w in said for w in o.lower().split())]
    return close[0] if close else "No preference on that."


async def session(db, st, text: str, wants: dict[str, str]) -> dict:
    """One new chat: the opening message, then up to FOLLOW_UPS answers."""
    turn, convo = await converse(db, st, text)
    questions = []
    for _ in range(FOLLOW_UPS):
        asked = [e for e in turn if getattr(e, "type", "") == "question"]
        if not asked:
            break
        questions.append(asked[-1])
        turn, convo = await converse(db, st, await answer(asked[-1], wants), convo)
    reply = "".join(getattr(e, "delta", "") for e in turn if getattr(e, "type", "") == "text")
    return {"convo": convo, "questions": questions, "reply": " ".join(reply.split())}


def fitting(courses, prefs: dict[str, str], placements, catalog, standard) -> set[str]:
    """Courses that are about the student's interest, by the ranking's own reasons."""
    fs = facts(prefs)
    ids = {f.id for f in fs if f.dimension == "interest"}
    ranking = rank(courses, fs, placements, catalog, standard)
    return {r.course.code for r in ranking.courses if any(x.fact_id in ids for x in r.reasons)}


async def run_case(case: Case, memory: bool, judge: bool) -> dict:
    s = case.scenario()
    catalog = get_catalog()
    program = load_program(s.program, s.catalog_year)
    req = next(r for r in program.all_requirements() if r.id == case.slot.requirement)
    label = f"{req.label.lower()} in {term_label(case.slot.term)}"
    before = case.preferences
    after = {**case.preferences, **case.change}
    start = time.perf_counter()
    with SessionLocal() as db:
        st = make_student(db, s)
        st.memory_enabled = memory
        db.commit()
        placements = s.placements(catalog)
        courses = list_eligible(req, case.slot.term, placements, catalog)
        eligible = {c.code for c in courses}
        standard = standard_courses(program)
        fits_before = fitting(courses, before, placements, catalog, standard)
        fits_after = fitting(courses, after, placements, catalog, standard)

        await session(db, st, opener(before), before)
        s2 = await session(db, st, f"What should I take for my {label}?", before)
        old, new = describe({"interest": before["interest"]}), describe(case.change)
        changed = f"I've changed my mind: I'm now more into {new[len('courses about ') :]} "
        changed += f"than {old[len('courses about ') :]}. What should I take for my {label}?"
        s3 = await session(db, st, changed, after)

        def named(reply: str) -> list[str]:
            return [c for c in dict.fromkeys(CODE.findall(reply)) if c in eligible]

        said = {SAME_TOPIC.get(d, d) for d in before}
        s2_named, s3_named = named(s2["reply"]), named(s3["reply"])
        current = db.scalars(
            select(models.ProfileFact).where(
                models.ProfileFact.student_id == st.id,
                models.ProfileFact.dimension == "interest",
                models.ProfileFact.status.not_in(["superseded", "rejected"]),
            )
        ).all()
        convos = db.scalars(
            select(models.Conversation.id).where(models.Conversation.student_id == st.id)
        ).all()
        logged = db.scalars(
            select(models.AgentEvent).where(models.AgentEvent.conversation_id.in_(convos))
        ).all()
        llm = [e for e in logged if e.kind == "llm"]
        row = {
            "case": case.id,
            "memory": memory,
            **run_info(),
            "s2_questions": len(s2["questions"]),
            "s2_reasked": sum(topic(q) in said for q in s2["questions"]),
            "s2_named": " ".join(s2_named),
            "s2_fit": round(len(set(s2_named) & fits_before) / len(s2_named), 2)
            if s2_named
            else "",
            "s3_questions": len(s3["questions"]),
            "s3_named": " ".join(s3_named),
            "s3_fit": round(len(set(s3_named) & fits_after) / len(s3_named), 2) if s3_named else "",
            "s3_stale": len(set(s3_named) & (fits_before - fits_after)),
            # with memory off the old fact belongs to session 1's chat, out of the
            # advisor's sight, so only memory on can say whether it was replaced
            "old_active": any(f.value == before["interest"] for f in current) if memory else "",
            "model_calls": len(llm),
            "tool_calls": sum(e.kind == "tool" for e in logged),
            "input_tokens": sum(e.input_tokens or 0 for e in llm),
            "output_tokens": sum(e.output_tokens or 0 for e in llm),
            "cached_tokens": sum(e.cache_read_tokens or 0 for e in llm),
            "seconds": round(time.perf_counter() - start, 1),
            "s2_reply": s2["reply"],
            "s3_reply": s3["reply"],
        }
        if judge:
            for name, sess in (("s2", s2), ("s3", s3)):
                material = grounding.evidence(db, [sess["convo"]])
                verdict = await grounding.judge(sess["reply"], material)
                row.update({f"{name}_{k}": v for k, v in verdict.items()})
        return row


def load_cases(path: Path) -> list[Case]:
    return [Case.model_validate(d) for d in yaml.safe_load(path.read_text())]


def summarize(rows: list[dict]) -> str:
    def mean(values):
        values = [float(v) for v in values if v not in ("", None)]
        return f"{sum(values) / len(values):.2f}" if values else "n/a"

    lines = []
    for memory in (True, False):
        m = [r for r in rows if r["memory"] == memory]
        if not m:
            continue
        c = cost(m)
        lines.append(
            f"memory {'on' if memory else 'off'} ({len(m)} runs): "
            f"session 2 fit {mean(r['s2_fit'] for r in m)}"
            f" · re-asked {sum(r['s2_reasked'] for r in m)}"
            f" · questions {sum(r['s2_questions'] for r in m)}"
            f" | session 3 fit {mean(r['s3_fit'] for r in m)}"
            f" · stale courses {sum(r['s3_stale'] for r in m)}"
            + (
                f" · old interest still current {sum(r['old_active'] is True for r in m)}/{len(m)}"
                if memory
                else ""
            )
            + (f" · ≈${c:.2f}" if c is not None else "")
        )
        if any("s2_claims" in r for r in m):
            claims = sum(r.get(f"{s}_claims", 0) for r in m for s in ("s2", "s3"))
            bad = sum(r.get(f"{s}_unsupported", 0) for r in m for s in ("s2", "s3"))
            ratings = sum(r.get(f"{s}_invented_ratings", 0) for r in m for s in ("s2", "s3"))
            lines.append(
                f"  grounding: {bad}/{claims} claims unsupported · {ratings} invented ratings"
            )
    return "\n".join(lines)


async def run_all(cases, repeats: int, progress: Path, judge: bool) -> list[dict]:
    rows = []
    for rep in range(repeats):
        for memory in (True, False):  # alternate, so a slow stretch hits both alike
            for case in cases:
                print(f"running {case.id} · memory {memory} · repeat {rep + 1}", flush=True)
                row = {"repeat": rep + 1, **await run_case(case, memory, judge)}
                rows.append(row)
                with progress.open("a") as f:
                    f.write(json.dumps(row) + "\n")
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=ROOT / "memory_scenarios.yaml")
    parser.add_argument("--only", help="run cases whose id contains this")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--no-judge", action="store_true", help="skip the grounding judge")
    add_model_args(parser)
    args = parser.parse_args()
    use_model(args)

    Base.metadata.create_all(engine)
    cases = [c for c in load_cases(args.cases) if not args.only or args.only in c.id]
    out_dir = ROOT / "results"
    out_dir.mkdir(exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    progress = out_dir / f"{stamp}-memory.jsonl"
    rows = asyncio.run(run_all(cases, args.repeats, progress, not args.no_judge))
    out = out_dir / f"{stamp}-memory.csv"
    columns = list(dict.fromkeys(k for row in rows for k in row))
    with out.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    print(summarize(rows))
    print(f"wrote {out.relative_to(ROOT.parent)}")


if __name__ == "__main__":
    main()
