"""The project's code and test files, each summarized two ways: facts the harness reads from the
code itself, and an optional sentence written by the LLM, kept with the file's hash so that it
shows as stale once the file changes."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from step_ledger.measure import humanize
from step_ledger.record import DIR, StepError, now

CODE = (".py", ".ts", ".tsx", ".js", ".jsx", ".sql")
LISTED = 8

TS_EXPORT = re.compile(
    r"^export\s+(?:default\s+)?(?:async\s+)?(function|class|const|let|interface|type|enum)\s+(\w+)", re.M
)
TS_IMPORT = re.compile(r"""^import\s[^;]*?from\s+["'](\.[^"']+)["']""", re.M)
TS_TEST = re.compile(r"""\b(?:it|test)\(\s*["'`]([^"'`]+)["'`]""")
SQL_OBJECT = re.compile(
    r"\b(CREATE|ALTER)\s+(?:OR\s+REPLACE\s+)?(?:UNIQUE\s+)?(TABLE|INDEX|VIEW|FUNCTION|SCHEMA|TYPE|TRIGGER)"
    r"\s+(?:IF\s+(?:NOT\s+)?EXISTS\s+)?([\w.\"]+)",
    re.I,
)


def code_files(root: Path) -> list[str]:
    """Tracked and new (not ignored) files with a code extension."""
    listing = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root, capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout
    return sorted({p for p in listing.split("\0") if p.endswith(CODE) and (root / p).is_file()})


def is_test(path: str) -> bool:
    name = Path(path).name
    return (name.startswith("test_") or name.endswith("_test.py") or ".test." in name
            or ".spec." in name or "tests" in Path(path).parts[:-1])


def _names(items: list[str]) -> str:
    shown = ", ".join(items[:LISTED])
    return shown + (f" (+{len(items) - LISTED} more)" if len(items) > LISTED else "")


def _python(text: str, project: set[str]) -> dict[str, Any]:
    tree = ast.parse(text)
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    functions = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and not n.name.startswith("test")]
    public = [f for f in functions if not f.startswith("_")]
    uses: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            if node.level or module.split(".")[0] in project:
                uses.add(module)
        elif isinstance(node, ast.Import):
            uses.update(a.name for a in node.names if a.name.split(".")[0] in project)
    tests = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
             and n.name.startswith("test")]
    for cls in classes:
        tests += [f"{cls.name}.{n.name}" for n in cls.body
                  if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")]
    facts = []
    if classes:
        facts.append(f"classes: {_names([c.name for c in classes])}")
    if public or len(functions) > len(public):
        private = len(functions) - len(public)
        facts.append(f"functions: {_names(public) or 'none public'}" + (f" (+{private} private)" if private else ""))
    if uses:
        facts.append(f"uses: {_names(sorted(uses))}")
    doc = ast.get_docstring(tree)
    return {"facts": facts, "tests": [humanize(t.split(".")[-1]) for t in tests],
            "doc": doc.strip().splitlines()[0] if doc else ""}


def _typescript(text: str) -> dict[str, Any]:
    exports = [f"{kind} {name}" for kind, name in TS_EXPORT.findall(text)]
    local = sorted(set(TS_IMPORT.findall(text)))
    facts = ([f"exports: {_names(exports)}"] if exports else []) + ([f"uses: {_names(local)}"] if local else [])
    return {"facts": facts, "tests": TS_TEST.findall(text), "doc": ""}


def _sql(text: str) -> dict[str, Any]:
    found: dict[str, list[str]] = {}
    for verb, kind, name in SQL_OBJECT.findall(text):
        found.setdefault("creates" if verb.upper() == "CREATE" else "alters", []).append(
            f"{kind.lower()} {name.strip(chr(34))}")
    return {"facts": [f"{verb}: {_names(items)}" for verb, items in found.items()], "tests": [], "doc": ""}


def file_sha(root: Path, path: str) -> str:
    return hashlib.sha256((root / path).read_bytes()).hexdigest()


def store_path(root: Path) -> Path:
    return root / DIR / "summaries.json"


def load_sentences(root: Path) -> dict[str, dict[str, str]]:
    path = store_path(root)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def stored_since(root: Path, moment: str) -> int:
    return sum(1 for s in load_sentences(root).values() if s["at"] >= moment)


def describe(root: Path, sentences: Any) -> int:
    """Store the LLM's sentence for each file, with the hash of the file as it is now."""
    if not isinstance(sentences, dict) or not sentences:
        raise StepError('give a JSON object: {"path/to/file.py": "one sentence on what it does"}')
    known = set(code_files(root))
    problems = [f"{p}: not a code file of this project" for p in sentences if p not in known]
    problems += [f"{p}: the sentence is empty" for p, s in sentences.items()
                 if not isinstance(s, str) or not s.strip()]
    if problems:
        raise StepError("; ".join(problems))
    stored = load_sentences(root)
    for path, sentence in sentences.items():
        stored[path] = {"text": " ".join(sentence.split()), "sha": file_sha(root, path), "at": now()}
    store_path(root).parent.mkdir(exist_ok=True)
    store_path(root).write_text(json.dumps(stored, indent=1, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    return len(sentences)


def summarize(root: Path) -> list[dict[str, Any]]:
    """One entry per code file: lines, measured facts, tests, and the LLM sentence with its state."""
    files = code_files(root)
    project = {part for f in files if f.endswith(".py") for part in Path(f).parts[:-1]}
    sentences = load_sentences(root)
    entries = []
    for path in files:
        try:
            text = (root / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        try:
            if path.endswith(".py"):
                measured = _python(text, project)
            elif path.endswith(".sql"):
                measured = _sql(text)
            else:
                measured = _typescript(text)
            error = ""
        except SyntaxError as exc:
            measured, error = {"facts": [], "tests": [], "doc": ""}, f"does not parse: {exc.msg} (line {exc.lineno})"
        sentence = sentences.get(path)
        llm = None
        if sentence:
            llm = {"text": sentence["text"], "stale": sentence["sha"] != file_sha(root, path), "at": sentence["at"]}
        entries.append({"path": path, "lines": text.count("\n") + 1, "test": is_test(path),
                        **measured, "error": error, "llm": llm})
    return entries
