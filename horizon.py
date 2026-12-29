"""The checkpoint rule, replayed from the ledger: steps whose prediction held earn longer runs;
a surprise stops everything until the human resumes, and the next step must be a probe."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

CAP = 5


@dataclass(frozen=True)
class Horizon:
    level: int = 1
    remaining: int = 1
    must_probe: bool = False
    checkpoint: bool = False


def advance(h: Horizon, entry: dict[str, Any]) -> Horizon:
    if entry["kind"] not in ("step", "resume"):
        return h
    if entry["kind"] == "resume":
        return Horizon(h.level, h.level, h.must_probe, False)
    if entry["surprises"]:
        return Horizon(1, 0, True, True)
    remaining = h.remaining - 1
    return Horizon(min(h.level + 1, CAP), remaining, False, remaining <= 0)


def replay(records: list[dict[str, Any]]) -> Horizon:
    h = Horizon()
    for entry in records:
        h = advance(h, entry)
    return h


def refusal(h: Horizon, step_type: str) -> str | None:
    if h.checkpoint:
        return "checkpoint: waiting for the human to run `step-ledger resume`"
    if h.must_probe and step_type != "probe":
        return "the last step had a surprise: the next step must be a probe"
    return None
