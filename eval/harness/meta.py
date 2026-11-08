"""What every results row records about the run, and what its tokens cost.

Prices are USD per million tokens (input, cached input, output), from each provider's
pricing page on 2026-12-12. Claude's cache writes cost 1.25x input; the advisor logs
them as plain input, so Claude costs here run slightly low.
"""

import subprocess
from pathlib import Path

from app.config import get_settings

ROOT = Path(__file__).resolve().parents[2]

PRICES = {
    "gpt-5.6-sol": (5.00, 0.50, 30.00),
    "gpt-5.6-terra": (2.00, 0.20, 12.00),
    "gpt-5.6-luna": (0.20, 0.02, 1.20),
    "gpt-6.1-terra": (1.00, 0.05, 5.00),
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "claude-opus-5-5": (4.00, 0.20, 20.00),
    "claude-sonnet-5-5": (2.00, 0.10, 10.00),
    "claude-haiku-5-5": (0.10, 0.01, 0.50),
}


def commit() -> str:
    """The code the run used: the short commit, marked when there are local changes."""
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--", "backend", "eval", "data"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except OSError:
        return "unknown"
    return f"{sha}+changes" if dirty else sha or "unknown"


def run_info(with_model: bool = True) -> dict:
    info = {"commit": commit()}
    if with_model:
        s = get_settings()
        info |= {"provider": s.advisor_provider, "model": s.model, "effort": s.advisor_effort}
    return info


def _num(v) -> float:
    return float(v) if v not in ("", None) else 0.0


def cost(rows: list[dict]) -> float | None:
    """USD for the rows' tokens, priced by each row's model; None if a model is unknown."""
    total = 0.0
    for r in rows:
        price = PRICES.get(r.get("model") or "gpt-5.6-terra")
        if price is None:
            return None
        tokens, cached = _num(r.get("input_tokens")), _num(r.get("cached_tokens"))
        out = _num(r.get("output_tokens"))
        total += ((tokens - cached) * price[0] + cached * price[1] + out * price[2]) / 1e6
    return total
