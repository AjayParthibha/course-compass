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

MAX_EVIDENCE = 60_000


def evidence(db, conversation_ids: list[int]) -> str:
    """The student's messages and every tool result in these conversations, as text."""
    rows = db.scalars(
        select(models.Message)
        .where(models.Message.conversation_id.in_(conversation_ids))
        .order_by(models.Message.id)
    ).all()
    out = []
    for m in rows:
        for item in m.content:
            if m.role == "user" and isinstance(item.get("content"), str):
                out.append(f"STUDENT: {item['content']}")
            elif item.get("type") == "function_call_output":  # OpenAI
                out.append(f"TOOL RESULT: {item['output']}")
            elif item.get("provider") == "anthropic" and item.get("role") == "user":
                for block in item["content"]:
                    if block.get("type") == "tool_result":
                        out.append(f"TOOL RESULT: {block.get('content')}")
    return "\n\n".join(out)[-MAX_EVIDENCE:]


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
