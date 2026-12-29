# step-ledger

**Open a step with its prediction, close it on measured evidence, see everything.**

A small, zero-dependency Python CLI for coding with LLMs (Claude Code, etc.). Before changing code, the agent commits to what files it will touch and which checks will pass or fail. When the step closes, `step-ledger` measures the actual git diff and check results itself, records everything in an append-only hash-chained ledger, and stops for a human checkpoint whenever reality surprises the prediction.

No API keys. No background server. No database. Just Python 3.11+ and `git`.

---

## Why

When an LLM edits a codebase freely, it is easy to lose track of:
- what the human actually asked for vs. what the LLM decided,
- what was checked vs. what was assumed,
- when an edit touched unexpected files or broke something quietly.

`step-ledger` separates three sources of truth in every record and in the live view:
- **`human`** — goals, closures, and checkpoint releases set by you
- **`LLM`** — decisions, reasoning basis, rejected alternatives, predictions, and file summaries
- **`measured`** — git diffs, check exit codes, pytest JUnit reports, timing, and ledger integrity

---

## Quick start

Requires **Python 3.11+** and **git**. Run inside any git repository.

> *Update this section with your install command once published (e.g., `pip install git+https://github.com/<you>/step-ledger.git` or `pip install -e .`).*

### 1. The human sets a goal (and a checkable child goal)

A goal without `--done-when` is **level 0** (an intent). Steps can only run against a child goal that has at least one `--done-when` command.

```bash
step-ledger goal "Make CSV imports reliable"
# G-001: Make CSV imports reliable  (level 0: reached only through child goals)

step-ledger goal "Reject malformed dates with a clear error" \
  --parent G-001 \
  --done-when "pytest tests/test_import.py"
# G-002: Reject malformed dates with a clear error  (1 done-when check(s); child of G-001)
