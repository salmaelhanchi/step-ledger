"""step-ledger: open a step with its prediction, close it on measured evidence, see everything.

Exit codes: 0 go on; 1 checkpoint (stop and wait for the human), or a sentence is missing or stale
(describe --list --strict); 2 refused."""

from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from collections.abc import Callable
from pathlib import Path

from step_ledger import compare, horizon, measure, record, structure, view
from step_ledger.record import StepError


def cmd_open(root: Path, args: argparse.Namespace) -> int:
    current = record.load_open(root)
    if current:
        raise StepError(f"{current['id']} is still open: close it first")
    raw = args.file.read_text(encoding="utf-8") if args.file else sys.stdin.read()
    records = record.read_records(root)
    try:
        step = record.validate(json.loads(raw), record.goals(records))
    except json.JSONDecodeError as exc:
        raise StepError(f"the step is not valid JSON: {exc}") from exc
    reason = horizon.refusal(horizon.replay(records), step["type"])
    if reason:
        raise StepError(reason)
    step_id = record.next_id(records, "S")
    record.save_open(
        root, {"id": step_id, "opened_at": record.now(), "step": step, "before": measure.snapshot(root)}
    )
    view.write(root)
    print(f"opened {step_id} ({step['type']}): {step['decision']}")
    print(f"  predicted files: {', '.join(step['predict']['files']) or 'none'}")
    for check in step["predict"]["checks"]:
        print(f"  predicted check: {view.predicted_check(check)}")
    return 0


def cmd_close(root: Path, args: argparse.Namespace) -> int:
    current = record.load_open(root)
    if current is None:
        raise StepError("no step is open")
    step = current["step"]
    changed = measure.changed_files(current["before"], measure.snapshot(root), root)
    reports = root / record.DIR / "reports"
    checks = [
        measure.run_check(root, c, args.timeout, reports / f"{current['id']}-check{i}.xml")
        for i, c in enumerate(step["predict"]["checks"], 1)
    ]
    found = compare.surprises(step, changed, checks)
    was = horizon.replay(record.read_records(root))
    sentences = structure.stored_since(root, current["opened_at"])
    closed = record.append(root, {
        "kind": "step", "id": current["id"], "opened_at": current["opened_at"],
        "closed_at": record.now(), **step,
        "actual": {"files": changed, "checks": checks, "sentences": sentences}, "surprises": found,
    })
    now = horizon.advance(was, closed)
    record.clear_open(root)
    view.write(root)

    print(f"{closed['id']} closed: " + (f"{len(found)} surprise(s)" if found else "prediction held"))
    for surprise in found:
        print(f"  surprise: {surprise}")
    records = record.read_records(root)
    pace = compare.pace(records)[closed["id"]]
    print(f"  pace: {view.pace_line(closed, pace)}")
    for note in [*pace["notes"], record.harness_changes(records).get(closed["id"], "")]:
        if note:
            print(f"  NOTE {note}")
    print(f"  measured files: {', '.join(changed) or 'none'}")
    for check in checks:
        print(f"  check {view.measured_check(check)}")
        for line in view.test_lines(check):
            if "FAILED" in line:
                print(f"    {line.strip()}")
        if check["result"] != check["expect"] and check["tail"]:
            print("\n".join(f"    | {line}" for line in check["tail"].splitlines()))
    probe = "; the next step must be a probe" if now.must_probe else ""
    print(f"level {was.level} -> {now.level}; {now.remaining} step(s) left before the next checkpoint{probe}")
    if now.checkpoint:
        print("CHECKPOINT: stop and wait for the human (they run: step-ledger resume)")
        return 1
    return 0


def cmd_resume(root: Path, args: argparse.Namespace) -> int:
    records = record.read_records(root)
    was = horizon.replay(records)
    if not was.checkpoint:
        print("nothing to resume: no checkpoint is pending")
        return 0
    entry = record.append(
        root, {"kind": "resume", "id": record.next_id(records, "R"), "at": record.now(), "note": args.note}
    )
    now = horizon.advance(was, entry)
    view.write(root)
    probe = "; the next step must be a probe" if now.must_probe else ""
    print(f"{entry['id']}: resumed; {now.remaining} step(s) before the next checkpoint{probe}")
    return 0


def cmd_tree(root: Path, args: argparse.Namespace) -> int:
    print(view.text(root))
    return 0


def cmd_view(root: Path, args: argparse.Namespace) -> int:
    path = view.write(root)
    print(f"view: {path}")
    if not args.no_open:
        webbrowser.open(path.as_uri())
    return 0


def cmd_goal(root: Path, args: argparse.Namespace) -> int:
    records = record.read_records(root)
    goals = record.goals(records)
    if args.close:
        return close_goal(root, args, records, goals)
    text = " ".join(args.text).strip()
    if not text:
        print("\n".join(view.goal_tree_lines(goals)) or 'no goals yet: the human sets one with step-ledger goal "..."')
        return 0
    if args.parent:
        if args.parent not in goals:
            raise StepError(f"parent {args.parent} does not exist")
        if goals[args.parent]["closed"]:
            raise StepError(f"parent {args.parent} is closed")
    done_when = record.check_list(args.done_when)
    entry = record.append(root, {"kind": "goal", "id": record.next_id(records, "G"), "text": text,
                                 "parent": args.parent, "done_when": done_when, "by": "human", "at": record.now()})
    view.write(root)
    level = "level 0: reached only through child goals" if not done_when else f"{len(done_when)} done-when check(s)"
    print(f"{entry['id']}: {text}  ({level}" + (f"; child of {args.parent})" if args.parent else ")"))
    return 0


def close_goal(root: Path, args: argparse.Namespace, records: list[dict], goals: dict[str, dict]) -> int:
    goal_id = args.close
    goal = goals.get(goal_id)
    if goal is None:
        raise StepError(f"goal {goal_id} does not exist")
    if goal["closed"]:
        raise StepError(f"goal {goal_id} is already closed ({goal['closed']['id']})")
    open_children = [c for c in goal["children"] if not goals[c]["closed"]]
    if open_children:
        raise StepError(f"goal {goal_id} still has open child goals: {', '.join(open_children)}")
    if record.is_level0(goal) and not goal["children"]:
        raise StepError(f"goal {goal_id} is level 0 and has no child goals: nothing shows it was reached")
    current = record.load_open(root)
    if current and current["step"]["goal"] == goal_id:
        raise StepError(f"step {current['id']} for goal {goal_id} is still open")
    reports = root / record.DIR / "reports"
    checks = [measure.run_check(root, c, args.timeout, reports / f"{goal_id}-close{i}.xml")
              for i, c in enumerate(goal.get("done_when") or [], 1)]
    for check in checks:
        print(f"  done-when {view.measured_check(check)}")
    failed = [c for c in checks if c["result"] != c["expect"]]
    if failed:
        raise StepError(f"goal {goal_id} stays open: {len(failed)} done-when check(s) failed")
    entry = record.append(root, {"kind": "goal-close", "id": record.next_id(records, "C"), "goal": goal_id,
                                 "by": "human", "at": record.now(), "note": args.note, "checks": checks})
    view.write(root)
    print(f"{entry['id']}: goal {goal_id} closed")
    return 0


def cmd_describe(root: Path, args: argparse.Namespace) -> int:
    if args.list:
        incomplete = False
        for entry in structure.summarize(root):
            state = "missing" if entry["llm"] is None else ("stale" if entry["llm"]["stale"] else "ok")
            incomplete = incomplete or state != "ok"
            if state != "ok" or args.all:
                print(f"{state:<8} {entry['path']}")
        return 1 if args.strict and incomplete else 0
    raw = args.file.read_text(encoding="utf-8") if args.file else sys.stdin.read()
    try:
        sentences = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise StepError(f"the summaries are not valid JSON: {exc}") from exc
    count = structure.describe(root, sentences)
    view.write(root)
    print(f"stored {count} summary sentence(s)")
    return 0


COMMANDS: dict[str, Callable[[Path, argparse.Namespace], int]] = {
    "open": cmd_open, "close": cmd_close, "resume": cmd_resume, "tree": cmd_tree, "view": cmd_view,
    "describe": cmd_describe, "goal": cmd_goal,
}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="step-ledger", description=__doc__.split("\n")[0])
    p.add_argument("--root", type=Path, default=Path.cwd(), help="a folder inside the git repository")
    sub = p.add_subparsers(dest="command", required=True)
    g = sub.add_parser("goal", help="the human sets or closes a goal; without text, print the goal tree")
    g.add_argument("text", nargs="*", help="what the work should achieve, in the human's words")
    g.add_argument("--parent", help="the goal this one helps reach")
    g.add_argument("--done-when", action="append", default=[], metavar="COMMAND",
                   help="a command that passes once the goal is reached (repeatable); none makes it level 0")
    g.add_argument("--close", metavar="GOAL", help="close this goal: its done-when checks run and must pass")
    g.add_argument("--note", default="", help="with --close: why the human closes it")
    g.add_argument("--timeout", type=float, default=600, help="with --close: seconds allowed per check")
    o = sub.add_parser("open", help="commit to a prediction before changing anything (step JSON on stdin)",
                       description='Each check needs "run" and "expect": "pass" is exit code 0, "fail" is exit code '
                                   '1 (grep: no match). Any other code, a missing program, a timeout, or tests that '
                                   'cannot start make the check broken, which is always a surprise. Say in "proves" '
                                   'what is shown when the check goes as predicted.')
    o.add_argument("--file", type=Path, help="read the step JSON from this file instead of stdin")
    c = sub.add_parser("close", help="measure the step, compare it with its prediction, record it")
    c.add_argument("--timeout", type=float, default=600, help="seconds allowed per check")
    r = sub.add_parser("resume", help="the human releases a checkpoint")
    r.add_argument("--note", default="", help="why the human lets the work go on")
    sub.add_parser("tree", help="print goals, steps, predictions and what was measured")
    v = sub.add_parser("view", help="write the live HTML view and open it in a browser")
    v.add_argument("--no-open", action="store_true", help="write the page without opening a browser")
    d = sub.add_parser("describe", help='store the LLM\'s one-sentence summary per file: {"path": "sentence"} on stdin')
    d.add_argument("--file", type=Path, help="read the JSON from this file instead of stdin")
    d.add_argument("--list", action="store_true", help="list code files whose sentence is missing or stale")
    d.add_argument("--all", action="store_true", help="with --list: also list files whose sentence is current")
    d.add_argument("--strict", action="store_true",
                   help="with --list: exit 1 when any sentence is missing or stale")
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = parser().parse_args(argv)
    try:
        return COMMANDS[args.command](measure.repo_root(args.root), args)
    except StepError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
