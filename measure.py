"""What the harness measures itself: which files changed between two snapshots, and check results."""

from __future__ import annotations

import ast
import hashlib
import os
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

from step_ledger.record import DIR, StepError

TAIL_LINES = 15


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", check=True
    )
    return result.stdout


def repo_root(start: Path) -> Path:
    try:
        return Path(_git(start, "rev-parse", "--show-toplevel").strip()).resolve()
    except (subprocess.CalledProcessError, FileNotFoundError, NotADirectoryError) as exc:
        raise StepError(f"{start} is not inside a git repository") from exc


def _head(root: Path) -> str | None:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "HEAD"], cwd=root, capture_output=True, text=True
    )
    return result.stdout.strip() or None


def _ours(path: str) -> bool:
    return path == DIR or path.startswith(DIR + "/")


def _dirty_paths(root: Path) -> set[str]:
    parts = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all").split("\0")
    paths, i = set(), 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        status, path = entry[:2], entry[3:]
        paths.add(path)
        if "R" in status or "C" in status:
            paths.add(parts[i])
            i += 1
    return {p for p in paths if not _ours(p)}


def _hash(root: Path, path: str) -> str:
    file = root / path
    return hashlib.sha256(file.read_bytes()).hexdigest() if file.is_file() else "absent"


def snapshot(root: Path) -> dict[str, Any]:
    """HEAD, plus a content hash of every file that differs from HEAD (modified or untracked)."""
    return {"head": _head(root), "files": {p: _hash(root, p) for p in sorted(_dirty_paths(root))}}


def changed_files(before: dict[str, Any], after: dict[str, Any], root: Path) -> list[str]:
    paths = set(before["files"]) | set(after["files"])
    changed = {p for p in paths if before["files"].get(p) != after["files"].get(p)}
    if after["head"] and before["head"] != after["head"]:
        if before["head"]:
            listing = _git(root, "diff", "--name-only", "-z", before["head"], after["head"])
        else:
            listing = _git(root, "ls-tree", "-r", "--name-only", "-z", after["head"])
        changed |= set(listing.split("\0"))
    return sorted(p for p in changed if p and not _ours(p))


def is_plain_pytest(run: str) -> bool:
    """A single pytest command, so a report option can be appended to it safely."""
    return bool(PYTEST.search(run)) and not COMPOUND.search(run)


CMD_BUILTINS = {"call", "cd", "chdir", "copy", "del", "dir", "echo", "erase", "exit", "for", "if", "md", "mkdir",
                "move", "popd", "pushd", "rd", "rem", "ren", "rmdir", "set", "start", "type", "ver"}


def _segments(command: str) -> list[str]:
    """The commands joined by &, && , | or ||, ignoring those characters inside double quotes."""
    command = re.sub(r"\d*[<>]&\d", " ", command)
    parts, current, quoted = [], "", False
    for char in command:
        if char == '"':
            quoted = not quoted
        if char in "&|" and not quoted:
            parts.append(current)
            current = ""
        else:
            current += char
    return [p.strip() for p in [*parts, current] if p.strip()]


def missing_tool(command: str, root: Path) -> str | None:
    """A program in the command that does not exist. cmd.exe exits 1 for it, the same code grep uses for
    "no match", so on Windows it has to be looked up before running. Anything unclear is not reported."""
    if os.name != "nt":
        return None
    extensions = ["", *os.environ.get("PATHEXT", ".EXE;.BAT;.CMD").lower().split(";")]
    moved = False
    for segment in _segments(command):
        segment = os.path.expandvars(segment.lstrip("@( "))
        if segment.startswith('"'):
            tool = segment[1:].partition('"')[0]
        else:
            tool = re.split(r"[\s/<>]", segment, maxsplit=1)[0]
        name = tool.rstrip(".:)").lower()
        if name in CMD_BUILTINS:
            moved = moved or name in ("cd", "chdir", "pushd")
            continue
        if not tool or any(c in tool for c in "%$^!*"):
            continue
        has_folder = "\\" in tool or "/" in tool
        if has_folder and moved and not Path(tool).is_absolute():
            continue
        if any((root / (tool + ext)).is_file() for ext in extensions):
            continue
        if has_folder or shutil.which(tool) is None:
            return tool
    return None


def _setup_problem(report: Path) -> str:
    """The most common error among the tests that could not start."""
    messages = Counter((case.find("error").get("message") or "").partition("\n")[0][:160]
                       for case in ET.parse(report).iter("testcase") if case.find("error") is not None)
    return messages.most_common(1)[0][0] if messages else ""


def _verdict(exit_code: int, tests: list[dict[str, Any]] | None, report: Path | None) -> tuple[str, str]:
    """pass is exit 0 and fail is exit 1. Any other code means the check itself is broken, and so does a
    test run where nothing failed but some tests could not start."""
    if exit_code == 0:
        return "pass", ""
    if exit_code != 1:
        return "broken", f"exit {exit_code}, neither pass (0) nor fail (1)"
    errored = sum(f["errored"] for f in tests or [])
    if errored and not sum(f["failed"] for f in tests or []):
        return "broken", f"{errored} test(s) could not run, none failed: {_setup_problem(report)}"
    return "fail", ""


def run_check(root: Path, check: dict[str, str], timeout: float, report: Path | None = None) -> dict[str, Any]:
    command, tests, output = check["run"], None, ""
    exit_code: int | None = None
    start = time.perf_counter()
    missing = missing_tool(command, root)
    if missing:
        result, why = "broken", f"tool not found: {missing}"
    else:
        if report is not None and is_plain_pytest(command):
            report.parent.mkdir(parents=True, exist_ok=True)
            report.unlink(missing_ok=True)
            command = f'{command} --junit-xml="{report}"'
        try:
            done = subprocess.run(
                command, shell=True, cwd=root, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout,
            )
            exit_code, output = done.returncode, done.stdout + done.stderr
            tests = read_report(report, root) if report is not None and report.exists() else None
            result, why = _verdict(exit_code, tests, report)
        except subprocess.TimeoutExpired:
            result, why = "broken", f"timed out after {timeout:g} s"
    return {
        "name": check.get("name", ""),
        "run": check["run"],
        "expect": check["expect"],
        "proves": check.get("proves", ""),
        "result": result,
        "why": why,
        "exit": exit_code,
        "seconds": round(time.perf_counter() - start, 2),
        "tail": "\n".join(output.strip().splitlines()[-TAIL_LINES:]),
        "tests": tests,
    }


PYTEST = re.compile(r"(^|[\s\"'/\\])pytest(\.exe)?([\s\"']|$)")
COMPOUND = re.compile(r"&&|\|\||[|;]")


def humanize(name: str) -> str:
    """test_undeclared_file_is_a_surprise[x] -> 'undeclared file is a surprise (x)'."""
    base, _, params = name.partition("[")
    words = base.removeprefix("test_").removesuffix(".py").replace("_", " ").strip()
    return f"{words} ({params.rstrip(']')})" if params else words


class _Source:
    """Descriptions read from the test files themselves: a docstring's first line, else the name."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.trees: dict[str, ast.Module | None] = {}

    def file_for(self, classname: str) -> tuple[str, list[str]]:
        parts = classname.split(".")
        for cut in range(len(parts), 0, -1):
            candidate = "/".join(parts[:cut]) + ".py"
            if (self.root / candidate).is_file():
                return candidate, parts[cut:]
        return classname, []

    def _tree(self, file: str) -> ast.Module | None:
        if file not in self.trees:
            try:
                self.trees[file] = ast.parse((self.root / file).read_text(encoding="utf-8"))
            except (OSError, SyntaxError, ValueError):
                self.trees[file] = None
        return self.trees[file]

    @staticmethod
    def _first_line(node: ast.AST) -> str:
        doc = ast.get_docstring(node)
        return doc.strip().splitlines()[0] if doc else ""

    def about_file(self, file: str) -> str:
        tree = self._tree(file)
        return (self._first_line(tree) if tree else "") or humanize(Path(file).name)

    def about_test(self, file: str, classes: list[str], name: str) -> str:
        scope: ast.AST | None = self._tree(file)
        for cls in classes:
            scope = next((n for n in getattr(scope, "body", []) if isinstance(n, ast.ClassDef) and n.name == cls), None)
        base = name.partition("[")[0]
        for node in getattr(scope, "body", []):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == base:
                return self._first_line(node) or humanize(name)
        return humanize(name)


def read_report(report: Path, root: Path) -> list[dict[str, Any]]:
    """Per test file: counts, time, what the file covers, and each test with its outcome."""
    source, files = _Source(root), {}
    for case in ET.parse(report).iter("testcase"):
        outcome = next((label for tag, label in (("failure", "failed"), ("error", "errored"),
                                                 ("skipped", "skipped")) if case.find(tag) is not None), "passed")
        file, classes = source.file_for(case.get("classname", ""))
        name, seconds = case.get("name", ""), float(case.get("time") or 0)
        entry = files.setdefault(file, {"file": file, "about": source.about_file(file), "passed": 0,
                                        "failed": 0, "errored": 0, "skipped": 0, "seconds": 0.0, "tests": []})
        entry[outcome] += 1
        entry["seconds"] = round(entry["seconds"] + seconds, 2)
        entry["tests"].append({"name": name, "about": source.about_test(file, classes, name),
                               "outcome": outcome, "seconds": round(seconds, 2)})
    return [files[f] for f in sorted(files)]
