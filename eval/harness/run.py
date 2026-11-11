"""Run evaluation scenarios and write a CSV of results.

    uv run python -m harness.run --mode validate
    uv run python -m harness.run --mode validate --split heldout
    uv run python -m harness.run --mode repair_global --scenarios advisor_scenarios.yaml
    uv run python -m harness.run --mode repair_compare

    uv run python -m harness.run --mode elicit         # also elicit_fixed, elicit_never

Each mode is a function (scenario, catalog, program) -> dict of result columns. A mode
returns None for a scenario it doesn't apply to (a repair mode on a scenario with no
structured request), and the scenario is left out of that run.
"""

import argparse
import csv
import time
from datetime import datetime
from pathlib import Path

from pydantic import TypeAdapter

from app.catalog.store import get_catalog
from app.planner.audit import audit
from app.planner.initial import seed_slots
from app.planner.ops import OpError, apply_ops
from app.planner.solver import RepairRequest, check_plan, repair
from app.planner.validate import validate
from app.requirements.loader import load_program
from app.schemas.plans import PlanOp
from harness import elicitation
from harness.meta import run_info
from harness.scenario import Scenario, load_scenarios
from verifier import verify

ROOT = Path(__file__).resolve().parents[1]
parse_ops = TypeAdapter(list[PlanOp])


def run_validate(s: Scenario, catalog, program) -> dict | None:
    """Baseline: apply the requested edits as-is and check the result."""
    if s.request.slot is not None:
        return None  # a "what should I take?" question, not an edit
    placements = s.placements(catalog)
    try:
        placements = apply_ops(
            placements, parse_ops.validate_python(s.resolved_ops()), catalog, s.terms
        )
    except OpError as e:
        return {"predicted": "infeasible", "error": str(e)}
    violations = validate(placements, s.terms, catalog, s.max_credits)
    blocking = [v for v in violations if v.blocking]
    result = audit(placements, program, catalog)
    missing = [r.id for r in result.requirements if r.status == "missing"]
    return {
        "predicted": "feasible" if not blocking else "infeasible",
        "blocking_violations": len(blocking),
        "warnings": len(violations) - len(blocking),
        "missing_requirements": " ".join(missing),
        "moves": 0,
    }


def run_model(s: Scenario, catalog, program) -> dict | None:
    """The CP-SAT model in check mode on the same edited plan; should match validate."""
    if s.request.slot is not None:
        return None
    placements = s.placements(catalog)
    try:
        placements = apply_ops(
            placements, parse_ops.validate_python(s.resolved_ops()), catalog, s.terms
        )
    except OpError as e:
        return {"predicted": "infeasible", "error": str(e)}
    checked = check_plan(
        placements, s.terms, s.current, catalog, program, max_credits=s.max_credits
    )
    if not checked.feasible:
        return {"predicted": checked.status, "moves": 0}
    best = check_plan(
        placements,
        s.terms,
        s.current,
        catalog,
        program,
        max_credits=s.max_credits,
        requirements="maximize",
    )
    tops = [r.id for st in program.sets for r in st.requirements]
    return {
        "predicted": checked.status,
        "missing_requirements": " ".join(r for r in tops if r not in best.satisfied),
        "moves": 0,
    }


def _repair(s: Scenario, catalog, program, strategy: str):
    placements = seed_slots(s.placements(catalog), s.terms, s.current, program, catalog)
    request = RepairRequest(**s.request.constraints)
    r = repair(
        placements,
        s.terms,
        s.current,
        catalog,
        program,
        request,
        max_credits=s.max_credits,
        strategy=strategy,
    )
    return r, _second_check(r, placements, s, catalog, program, request)


def _second_check(r, placements, s: Scenario, catalog, program, request) -> dict:
    """The independent verifier on the repaired plan: whether it agrees the plan has no
    blocking problem, and which requirements it finds met before but not after."""
    if r.status != "solved":
        return {}
    after = apply_ops(placements, r.ops, catalog, s.terms)
    caps = request.term_caps
    before = verify(placements, s.terms, catalog, program, s.max_credits, caps)
    report = verify(after, s.terms, catalog, program, s.max_credits, caps)
    met = {rid for rid, ok in before.requirements.items() if ok}
    broke = sorted(met & report.unmet())
    return {
        "verifier_ok": report.ok,
        "verifier_broke": " ".join(broke),
        "verifier_agrees": report.ok == (r.blocking == 0) and not broke,
    }


def _outcome(r) -> str:
    return {"solved": "feasible", "infeasible": "infeasible"}.get(r.status, "timeout")


def _solve(s: Scenario, catalog, program, strategy: str) -> dict | None:
    """The solver alone on the scenario's structured request, starting from the plan
    onboarding would build (history plus open slots)."""
    if s.request.constraints is None:
        return None
    r, second = _repair(s, catalog, program, strategy)
    return {
        "predicted": _outcome(r),
        "moves": r.moved,
        "changes": r.moved + r.added + r.removed + r.replaced,
        "cost": r.cost,
        "free": r.free,
        "widenings": r.widenings,
        "optimal": r.optimal,
        "blocking_violations": r.blocking,
        "solver_ms": r.runtime_ms,
        "conflicts": " | ".join(r.conflicts),
        **second,
    }


def run_repair_compare(s: Scenario, catalog, program) -> dict | None:
    """Local-first, global and rebuild side by side on the same request: the
    disruption each one causes (cost and changes, against global's proven minimum),
    how much of the plan each one opened up, how many times local-first widened, and
    how long each took. "predicted" is local-first's answer."""
    if s.request.constraints is None:
        return None
    out: dict = {}
    for name in ("local", "global", "rebuild"):
        r, second = _repair(s, catalog, program, name)
        out[f"{name}_outcome"] = _outcome(r)
        if second:
            out[f"{name}_verifier_agrees"] = second["verifier_agrees"]
        if r.status == "solved":
            out[f"{name}_cost"] = r.cost
            out[f"{name}_changes"] = r.moved + r.added + r.removed + r.replaced
        out[f"{name}_free"] = r.free
        out[f"{name}_ms"] = r.runtime_ms
        out[f"{name}_blocking"] = r.blocking
        if name == "local":
            out["widenings"] = r.widenings
    if "local_cost" in out and "global_cost" in out:
        out["local_matches_global"] = out["local_cost"] == out["global_cost"]
    return {"predicted": out["local_outcome"], **out}


def run_elicit(s: Scenario, catalog, program) -> dict | None:
    return elicitation.score(s, catalog, program, "adaptive")


def run_elicit_fixed(s: Scenario, catalog, program) -> dict | None:
    return elicitation.score(s, catalog, program, "fixed")


def run_elicit_never(s: Scenario, catalog, program) -> dict | None:
    return elicitation.score(s, catalog, program, "never")


def run_repair_global(s: Scenario, catalog, program) -> dict | None:
    return _solve(s, catalog, program, "global")


def run_repair_local(s: Scenario, catalog, program) -> dict | None:
    return _solve(s, catalog, program, "local")


def run_rebuild(s: Scenario, catalog, program) -> dict | None:
    return _solve(s, catalog, program, "rebuild")


MODES = {
    "validate": run_validate,
    "model": run_model,
    "repair_global": run_repair_global,
    "repair_local": run_repair_local,
    "repair_compare": run_repair_compare,
    "rebuild": run_rebuild,
    "elicit": run_elicit,
    "elicit_fixed": run_elicit_fixed,
    "elicit_never": run_elicit_never,
}


def run_mode(mode: str, path: Path, split: str | None = None) -> list[dict]:
    catalog = get_catalog()
    info = run_info(with_model=False)
    rows = []
    for s in load_scenarios(path, split):
        program = load_program(s.program, s.catalog_year)
        start = time.perf_counter()
        result = MODES[mode](s, catalog, program)
        if result is None:
            continue
        rows.append(
            {
                "scenario": s.id,
                "mode": mode,
                **info,
                "program": s.program,
                "split": s.split,
                "expected": s.expected.outcome,
                **result,
                "correct": result.get("predicted") == s.expected.outcome,
                "runtime_ms": round((time.perf_counter() - start) * 1000, 1),
            }
        )
    return rows


def write_csv(rows: list[dict], out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    columns = list(dict.fromkeys(k for row in rows for k in row))
    with out.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=sorted(MODES), default="validate")
    parser.add_argument("--split", choices=["dev", "heldout"])
    parser.add_argument("--scenarios", type=Path, default=ROOT / "scenarios.yaml")
    args = parser.parse_args()

    rows = run_mode(args.mode, args.scenarios, args.split)
    out = ROOT / "results" / f"{datetime.now():%Y%m%d-%H%M%S}-{args.mode}.csv"
    write_csv(rows, out)
    correct = sum(r["correct"] for r in rows)
    print(f"{correct}/{len(rows)} correct · wrote {out.relative_to(ROOT.parent)}")


if __name__ == "__main__":
    main()
