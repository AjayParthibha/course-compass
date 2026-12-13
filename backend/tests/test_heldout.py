"""The held-out scenarios were frozen before tuning on the dev set. This fails if one of
them changes (including through a shared history it points to) or a new one appears
without the lock being updated on purpose."""

import hashlib
import json
from pathlib import Path

import yaml

EVAL = Path(__file__).resolve().parents[2] / "eval"


def fingerprints() -> dict[str, str]:
    out = {}
    for name in ("scenarios.yaml", "advisor_scenarios.yaml"):
        for s in yaml.safe_load((EVAL / name).read_text()):
            if s.get("split") == "heldout":
                blob = json.dumps(s, sort_keys=True)
                out[s["id"]] = hashlib.sha256(blob.encode()).hexdigest()[:16]
    return out


def frozen() -> dict[str, str]:
    lines = (EVAL / "heldout.lock").read_text().splitlines()
    return dict(line.split() for line in lines if line and not line.startswith("#"))


def test_heldout_scenarios_are_frozen():
    assert fingerprints() == frozen()
