"""Is what the advisor says backed by what it was shown?

A model judge reads one advisor reply next to everything the advisor saw that turn
(the student's messages and every tool result) and lists the reply's factual claims:
which are backed by that material, which are ratings or reviews, and which present an
opinion as if it were official. The proposal's grounding check: unsupported claims and
invented ratings. A sample goes to a CSV for a person to check the judge by hand.

    uv run python -m harness.grounding sample results/<stamp>-memory.jsonl --n 20
"""

import argparse
import csv
import json
import random
from pathlib import Path

from sqlalchemy import select

from app import models
from app.advisor import providers
from app.advisor.prompts import context_block
from app.advisor.tools import REGISTRY
from app.config import get_settings

KINDS = ["course_fact", "rating_or_review", "requirement", "plan", "student_preference", "other"]
SCHEMA = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "claim": {"type": "string"},
                    "kind": {"type": "string", "enum": KINDS},
                    "supported": {"type": "boolean"},
                    "presented_as_official": {"type": "boolean"},
                },
                "required": ["claim", "kind", "supported", "presented_as_official"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["claims"],
    "additionalProperties": False,
}

JUDGE = f"""You check an academic advisor's reply against the material it had. List every \
factual claim the reply makes: about a course (what it covers, its prerequisites, when \
it runs, its credits), about ratings or reviews, about degree requirements, about the \
student's plan, or about what the student wants. For each, say its kind ({", ".join(KINDS)}), \
whether the material backs it ("supported"), and whether it presents an opinion or review \
as official information ("presented_as_official"). A claim is supported only if the \
material states it or it follows directly; general knowledge the material doesn't contain \
is not support. Advice and suggestions are not claims. Reply with JSON only."""

MAX_EVIDENCE = 150_000  # characters; more than that and each tool result is shortened evenly


def evidence(db, conversation_ids: list[int]) -> str:
    """Everything the advisor had in these conversations: what it's told about the
    student each turn (program, credit limit, profile), what each tool it called
    promises about its results, the student's messages, and every tool result."""
    fixed, results = [], []
    for cid in conversation_ids:
        convo = db.get(models.Conversation, cid)
        student = db.get(models.Student, convo.student_id)
        fixed.append(
            f"WHAT THE ADVISOR IS TOLD ABOUT THE STUDENT:\n{context_block(db, student, cid)}"
        )
    called = db.scalars(
        select(models.AgentEvent.name).where(
            models.AgentEvent.conversation_id.in_(conversation_ids),
            models.AgentEvent.kind == "tool",
        )
    ).all()
    for name in sorted(set(called) & set(REGISTRY)):
        fixed.append(f"WHAT THE {name} TOOL RETURNS:\n{REGISTRY[name].description}")
    rows = db.scalars(
        select(models.Message)
        .where(models.Message.conversation_id.in_(conversation_ids))
        .order_by(models.Message.id)
    ).all()
    for m in rows:
        for item in m.content:
            if m.role == "user" and isinstance(item.get("content"), str):
                fixed.append(f"STUDENT: {item['content']}")
            elif item.get("type") == "function_call_output":  # OpenAI
                results.append(item["output"])
            elif item.get("provider") == "anthropic" and item.get("role") == "user":
                for block in item["content"]:
                    if block.get("type") == "tool_result":
                        results.append(str(block.get("content")))
    room = MAX_EVIDENCE - sum(len(f) for f in fixed)
    if results and sum(len(r) for r in results) > room:
        each = max(room // len(results), 2_000)
        results = [r[:each] for r in results]
    return "\n\n".join(fixed + [f"TOOL RESULT: {r}" for r in results])


async def judge(reply: str, material: str) -> dict:
    """Counts for one reply, and the judge's claims as JSON for a spot check."""
    if not reply.strip():
        return {"claims": 0, "unsupported": 0, "invented_ratings": 0, "opinion_as_official": 0}
    prompt = f"MATERIAL THE ADVISOR HAD:\n{material}\n\nTHE ADVISOR'S REPLY:\n{reply}"
    raw = await providers.complete(get_settings(), JUDGE, prompt, schema=SCHEMA)
    try:
        claims = json.loads(raw)["claims"]
    except (ValueError, KeyError, TypeError):
        return {"judge_error": raw[:200]}
    ratings = [c for c in claims if c["kind"] == "rating_or_review"]
    return {
        "claims": len(claims),
        "unsupported": sum(not c["supported"] for c in claims),
        "invented_ratings": sum(not c["supported"] for c in ratings),
        "opinion_as_official": sum(c["presented_as_official"] for c in ratings),
        "judged": json.dumps(claims),
    }


def sample(path: Path, n: int, seed: int = 4701) -> Path:
    """A CSV of `n` judged replies for a person to check: the reply, what the judge
    found, and empty columns for their own verdict."""
    rows = [json.loads(line) for line in path.open()]
    judged = [
        (r, s)
        for r in rows
        for s in ("s2", "s3")
        if r.get(f"{s}_judged") is not None and r.get(f"{s}_reply")
    ]
    random.Random(seed).shuffle(judged)
    out = path.with_name(path.stem + "-spot-check.csv")
    with out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            ["case", "memory", "session", "reply", "judge_unsupported", "judge_claims",
             "your_unsupported", "your_notes"]
        )  # fmt: skip
        for r, s in judged[:n]:
            w.writerow(
                [r["case"], r["memory"], s, r[f"{s}_reply"], r[f"{s}_unsupported"],
                 r[f"{s}_judged"], "", ""]
            )  # fmt: skip
    return out


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("sample", help="write a spot-check CSV from a memory run")
    s.add_argument("path", type=Path)
    s.add_argument("--n", type=int, default=20)
    args = parser.parse_args()
    print(f"wrote {sample(args.path, args.n)}")


if __name__ == "__main__":
    main()
