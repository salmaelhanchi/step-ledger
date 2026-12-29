"""The step record, its validation, the open step, and the append-only, hash-chained ledger."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DIR = ".step-ledger"
STEP_TYPES = ("build", "probe")
EXPECT = ("pass", "fail")
BASIS_KEYS = ("read", "inferred", "assumed", "known_gaps")


class StepError(ValueError):
    """Something the ledger refuses to do, with the reason."""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def ledger_path(root: Path) -> Path:
    return root / DIR / "ledger.jsonl"


def open_path(root: Path) -> Path:
    return root / DIR / "open.json"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _strings(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def goals(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The goals the human set, by id, oldest first, each with its children and its closure (or None)."""
    found = {r["id"]: {**r, "children": [], "closed": None} for r in records if r.get("kind") == "goal"}
    for r in records:
        if r.get("kind") == "goal" and r.get("parent") in found:
            found[r["parent"]]["children"].append(r["id"])
        elif r.get("kind") == "goal-close" and r.get("goal") in found:
            found[r["goal"]]["closed"] = r
    return found


def is_level0(goal: dict[str, Any]) -> bool:
    """A goal with no done-when check is an intent: it is reached only through child goals."""
    return not goal.get("done_when")


def check_list(commands: list[str]) -> list[dict[str, str]]:
    return [{"name": default_name(c.strip()), "run": c.strip(), "expect": "pass", "proves": ""}
            for c in commands if c.strip()]


def validate(raw: Any, known_goals: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Return the step in its stored shape, or raise StepError listing every problem."""
    if not isinstance(raw, dict):
        raise StepError("the step must be a JSON object")
    problems: list[str] = []
    goal, decision, kind = _text(raw.get("goal")), _text(raw.get("decision")), raw.get("type")
    if not goal:
        problems.append("goal is required: the id of a goal the human set (G-001)")
    elif goal not in known_goals:
        known = ", ".join(sorted(known_goals)) or "none yet"
        problems.append(f'goal {goal} does not exist (goals: {known}); the human sets goals with step-ledger goal "..."')
    elif known_goals[goal]["closed"]:
        problems.append(f"goal {goal} is closed")
    elif is_level0(known_goals[goal]):
        problems.append(f"goal {goal} is level 0 (no done-when check): steps cite a child goal; the human adds one "
                        f'with step-ledger goal "..." --parent {goal} --done-when "<command>"')
    if not decision:
        problems.append("decision is required")
    if kind not in STEP_TYPES:
        problems.append('type must be "build" or "probe"')

    predict = raw.get("predict") if isinstance(raw.get("predict"), dict) else {}
    files = predict.get("files", [])
    if not isinstance(files, list) or not all(isinstance(f, str) and f.strip() for f in files):
        problems.append("predict.files must be a list of paths")
        files = []
    files = sorted({Path(f.strip()).as_posix() for f in files})
    if kind == "probe" and files:
        problems.append("a probe changes no files: predict.files must be empty")

    checks = predict.get("checks", [])
    if not isinstance(checks, list) or not checks:
        problems.append("predict.checks needs at least one check: a step is closed on measured evidence")
        checks = []
    elif not all(isinstance(c, dict) and _text(c.get("run")) and c.get("expect") in EXPECT for c in checks):
        problems.append('every check needs "run" and "expect": "pass" or "fail"')

    alternatives = raw.get("alternatives", [])
    if not isinstance(alternatives, list) or not all(
        isinstance(a, dict) and _text(a.get("option")) for a in alternatives
    ):
        problems.append('alternatives must be a list of objects, each with an "option"')
        alternatives = []

    if problems:
        raise StepError("; ".join(problems))
    basis = raw.get("basis") if isinstance(raw.get("basis"), dict) else {}
    return {
        "goal": goal,
        "type": kind,
        "basis": {key: _strings(basis.get(key)) for key in BASIS_KEYS},
        "decision": decision,
        "alternatives": [
            {"option": _text(a["option"]), "rejected": _text(a.get("rejected")),
             "revisit_if": _text(a.get("revisit_if"))}
            for a in alternatives
        ],
        "predict": {
            "files": files,
            "checks": [
                {"name": _text(c.get("name")) or default_name(_text(c["run"])), "run": _text(c["run"]),
                 "expect": c["expect"], "proves": _text(c.get("proves"))}
                for c in checks
            ],
        },
    }


def default_name(run: str) -> str:
    return "pytest" if " pytest" in f" {run}" else (run if len(run) <= 40 else run[:37] + "...")


def _digest(entry: dict[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _lines(root: Path) -> list[str]:
    path = ledger_path(root)
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def read_records(root: Path) -> list[dict[str, Any]]:
    """Every readable record, oldest first. Unreadable lines are reported by verify()."""
    records = []
    for line in _lines(root):
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def harness_version() -> str:
    """A hash of step-ledger's own code, so that a change to the referee shows in the ledger."""
    digest = hashlib.sha256()
    for file in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(file.name.encode() + b"\0" + file.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()[:12]


def harness_changes(records: list[dict[str, Any]]) -> dict[str, str]:
    """For each record written by different harness code than the one before it: what changed."""
    changes = {}
    for before, entry in zip(records, records[1:], strict=False):
        old, new = before.get("harness"), entry.get("harness")
        if old != new:
            changes[entry["id"]] = (f"harness code changed between {before['id']} and {entry['id']} ({old} -> {new})"
                                    if old else f"harness version recorded from {entry['id']} on ({new}); "
                                                f"unknown for {before['id']} and earlier")
    return changes


def harness_note(records: list[dict[str, Any]]) -> str:
    """Set when the code running now is not the code that wrote the last record."""
    last = records[-1] if records else {}
    if not last.get("harness") or last["harness"] == harness_version():
        return ""
    return f"harness code changed since {last['id']} ({last['harness']} -> {harness_version()})"


def append(root: Path, entry: dict[str, Any]) -> dict[str, Any]:
    records = read_records(root)
    entry = {**entry, "harness": harness_version(), "prev": records[-1]["hash"] if records else None}
    entry["hash"] = _digest(entry)
    path = ledger_path(root)
    path.parent.mkdir(exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n")
    return entry


def verify(root: Path) -> list[str]:
    """Problems with the chain: a record edited after it was written, or one removed or inserted."""
    problems, prev = [], None
    for n, line in enumerate(_lines(root), 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            problems.append(f"line {n}: not valid JSON")
            prev = None
            continue
        name = entry.get("id", "?")
        if entry.get("prev") != prev:
            problems.append(f"line {n} ({name}): does not follow the record before it")
        if entry.get("hash") != _digest(entry):
            problems.append(f"line {n} ({name}): content changed after it was written")
        prev = entry.get("hash")
    return problems


def next_id(records: list[dict[str, Any]], prefix: str) -> str:
    count = sum(1 for r in records if str(r.get("id", "")).startswith(prefix + "-"))
    return f"{prefix}-{count + 1:03d}"


def load_open(root: Path) -> dict[str, Any] | None:
    path = open_path(root)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def save_open(root: Path, data: dict[str, Any]) -> None:
    path = open_path(root)
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")


def clear_open(root: Path) -> None:
    open_path(root).unlink(missing_ok=True)
