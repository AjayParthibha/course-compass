"""Every experiment, one command, one version of the code: the tables for the report.

    uv run python -m harness.report                     # held-out set, solver experiments
    uv run python -m harness.report --split dev
    uv run python -m harness.report --with-llm --provider anthropic --repeats 5

Writes results/<stamp>-report/ with a CSV per experiment and report.md. The solver
experiments (planning correctness, local-first vs global vs rebuild, the question
strategies, the independent verifier) need no model. --with-llm also runs the advisor
comparison (planner-backed vs LLM alone) and the memory experiment with the grounding
judge, on the configured provider; those cost money, so they're opt-in.
"""

import argparse
import statistics as st
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from harness.meta import run_info
from harness.run import run_mode, write_csv

ROOT = Path(__file__).resolve().parents[1]
FILES = {"solver": ROOT / "scenarios.yaml", "advisor": ROOT / "advisor_scenarios.yaml"}
STRATEGIES = ("local", "global", "rebuild")
COLLEGES = {"cs-eng": "Engineering", "cs-as": "Arts & Sciences"}


def table(header: list[str], rows: list[list]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def score(rows: list[dict], ok) -> str:
    return f"{sum(ok(r) for r in rows)}/{len(rows)}" if rows else "–"


def median(values) -> str:
    values = [float(v) for v in values if v not in ("", None)]
    return f"{st.median(values):g}" if values else "–"


def mean(values) -> str:
    values = [float(v) for v in values if v not in ("", None)]
    return f"{st.mean(values):.2f}" if values else "–"


def correctness(validate: list[dict], model: list[dict], compare: list[dict]) -> str:
    """Right answer (feasible / infeasible as expected), by method and college."""
    out = []
    methods = [("Apply the edit as asked, then validate", validate, lambda r: r["correct"])]
    methods.append(("Same, checked by the CP-SAT model", model, lambda r: r["correct"]))
    for name in STRATEGIES:
        label = {"local": "Local-first repair", "global": "Global repair", "rebuild": "Rebuild"}
        methods.append((label[name], compare, lambda r, n=name: r[f"{n}_outcome"] == r["expected"]))
    for label, rows, ok in methods:
        cells = [score([r for r in rows if r["program"] == p], ok) for p in COLLEGES]
        out.append([label, *cells, score(rows, ok)])
    return table(["Method", *COLLEGES.values(), "All"], out)


def repair(compare: list[dict]) -> str:
    solved = [r for r in compare if r["global_outcome"] == "feasible"]
    failed = [r for r in compare if r["global_outcome"] == "infeasible"]
    out = []
    for name in STRATEGIES:
        out.append(
            [
                name,
                mean(r.get(f"{name}_cost") for r in solved),
                f"{median(r.get(f'{name}_changes') for r in solved)}",
                median(r[f"{name}_free"] for r in solved),
                median(r[f"{name}_ms"] for r in solved),
                median(r[f"{name}_ms"] for r in failed),
                score(compare, lambda r, n=name: r.get(f"{n}_verifier_agrees") in (True, None)),
            ]
        )
    lines = [
        table(
            [
                "Strategy",
                "Mean cost",
                "Median changes",
                "Median placements free",
                "Median ms (can be met)",
                "Median ms (can't)",
                "Verifier agrees",
            ],
            out,
        ),
        "",
        f"{len(solved)} requests can be met and {len(failed)} can't. Local-first reaches "
        f"global's proven minimum on "
        f"{sum(r.get('local_matches_global') is True for r in solved)}/{len(solved)}, and "
        f"needed a wider ring than the first on {sum(int(r['widenings']) > 0 for r in solved)}"
        f"/{len(solved)} of those; a request that can't be met always ends at the global "
        "fallback. Cost counts 2 per course or slot added or dropped and 1 per move or slot "
        "filled in place.",
    ]
    return "\n".join(lines)


def elicitation(by_strategy: dict[str, list[dict]]) -> str:
    out = []
    for name, rows in by_strategy.items():
        top = sum(int(r["top"]) for r in rows)
        out.append(
            [
                name,
                score(rows, lambda r: r["correct"]),
                f"{sum(int(r['overlap']) for r in rows)}/{top}",
                score(rows, lambda r: r["matches_ideal"]),
                sum(int(r["questions"]) for r in rows),
                sum(int(r["unnecessary"]) for r in rows),
            ]
        )
    return table(
        [
            "Strategy",
            "Asked when it should",
            "Top-3 picks matching the ideal",
            "Exact top 3",
            "Questions",
            "Unnecessary",
        ],
        out,
    )


def llm(args, out_dir: Path) -> str:
    """The paid experiments, each in its own process (each sets up a scratch database)."""
    common = ["--repeats", str(args.repeats)]
    for flag in ("provider", "model", "effort"):
        if getattr(args, flag):
            common += [f"--{flag}", getattr(args, flag)]
    sections = []
    for title, module, extra in (
        ("Advisor: planner-backed vs LLM alone", "harness.advisor", ["--split", args.split]),
        ("Memory on vs off, with grounding", "harness.memory", []),
    ):
        if args.split == "all" and module == "harness.advisor":
            extra = []
        run = subprocess.run(
            [sys.executable, "-m", module, *extra, *common],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        (out_dir / f"{module.split('.')[-1]}.log").write_text(run.stdout + run.stderr)
        lines = run.stdout.split("\n")
        # the per-run progress lines come first; the summary is the rest
        skip = ("running", "{")
        start = next((i for i, line in enumerate(lines) if not line.startswith(skip)), 0)
        log = module.split(".")[-1]
        body = "\n".join(lines[start:]).strip() or f"failed: see {log}.log"
        sections.append(f"## {title}\n\n```\n{body}\n```")
    return "\n\n".join(sections)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "heldout", "all"], default="heldout")
    parser.add_argument("--with-llm", action="store_true", help="also run the paid experiments")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--provider", choices=["openai", "anthropic", "scripted"])
    parser.add_argument("--model")
    parser.add_argument("--effort")
    args = parser.parse_args()
    split = None if args.split == "all" else args.split

    out_dir = ROOT / "results" / f"{datetime.now():%Y%m%d-%H%M%S}-report"
    validate = run_mode("validate", FILES["solver"], split)
    model = run_mode("model", FILES["solver"], split)
    compare = [row for f in FILES.values() for row in run_mode("repair_compare", f, split)]
    strategies = {
        "Adaptive (ours)": run_mode("elicit", FILES["solver"], split),
        "Fixed questionnaire": run_mode("elicit_fixed", FILES["solver"], split),
        "Never ask": run_mode("elicit_never", FILES["solver"], split),
    }
    for name, rows in [("validate", validate), ("model", model), ("repair_compare", compare)]:
        write_csv(rows, out_dir / f"{name}.csv")
    for name, rows in zip(
        ("elicit", "elicit_fixed", "elicit_never"), strategies.values(), strict=True
    ):
        write_csv(rows, out_dir / f"{name}.csv")

    info = run_info(with_model=False)
    parts = [
        f"# CourseCompass evaluation ({args.split} split)",
        f"Commit {info['commit']}, run {datetime.now():%Y-%m-%d %H:%M}.",
        "## Planning correctness\n\n" + correctness(validate, model, compare),
        "## Repair: local-first vs global vs rebuild\n\n" + repair(compare),
        "## Asking before recommending\n\n" + elicitation(strategies),
    ]
    if args.with_llm:
        parts.append(llm(args, out_dir))
    report = "\n\n".join(parts) + "\n"
    (out_dir / "report.md").write_text(report)
    print(report)
    print(f"wrote {out_dir.relative_to(ROOT.parent)}")


if __name__ == "__main__":
    main()
