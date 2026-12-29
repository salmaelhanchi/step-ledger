"""Prediction against measurement: every mismatch is a surprise. Also each step's pace against the
steps before it: an unusually long step is flagged, but it is not a surprise and stops nothing."""

from __future__ import annotations

from datetime import datetime
from statistics import median
from typing import Any

LONG_SECONDS = 300
LONG_FACTOR = 3
MIN_HISTORY = 3


def surprises(step: dict[str, Any], changed: list[str], checks: list[dict[str, Any]]) -> list[str]:
    predicted, actual = set(step["predict"]["files"]), set(changed)
    found = [f"undeclared file changed: {p}" for p in sorted(actual - predicted)]
    found += [f"predicted change did not happen: {p}" for p in sorted(predicted - actual)]
    for check in checks:
        if check["result"] == "broken":
            found.append(f"check is broken, so it shows nothing ({check['why']}): {check['run']}")
        elif check["result"] != check["expect"]:
            found.append(f"check expected {check['expect']}, got {check['result']} (exit {check['exit']}): "
                         f"{check['run']}")
    return found


def duration(seconds: float) -> str:
    return f"{seconds:.0f} s" if seconds < 90 else f"{seconds / 60:.0f} min"


def _unusual(seconds: float, history: list[float]) -> bool:
    return (len(history) >= MIN_HISTORY and seconds > LONG_SECONDS
            and seconds > LONG_FACTOR * median(history))


def pace(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """For each step: the time spent working in it (checks excluded), the time between the record before it
    and its opening, which no step accounts for, and a note when either is far above the steps before."""
    found: dict[str, dict[str, Any]] = {}
    works: list[float] = []
    gaps: list[float] = []
    before: tuple[str, datetime] | None = None
    for entry in records:
        ended = datetime.fromisoformat(entry.get("closed_at") or entry["at"])
        if entry["kind"] == "step":
            opened = datetime.fromisoformat(entry["opened_at"])
            checking = sum(c["seconds"] for c in entry["actual"]["checks"])
            work = max(0.0, (ended - opened).total_seconds() - checking)
            gap = max(0.0, (opened - before[1]).total_seconds()) if before else 0.0
            notes = []
            if _unusual(work, works):
                notes.append(f"long step: {duration(work)} of work, usually {duration(median(works))}")
            if before and _unusual(gap, gaps):
                notes.append(f"{duration(gap)} between {before[0]} and opening this step, "
                             f"usually {duration(median(gaps))}: no step records what happened then")
            found[entry["id"]] = {"work": work, "gap": gap, "after": before[0] if before else "",
                                  "checking": checking, "notes": notes}
            works.append(work)
            gaps.append(gap)
        before = (entry["id"], ended)
    return found
