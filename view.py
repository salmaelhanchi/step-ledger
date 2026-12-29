"""What you see: a text tree and a self-refreshing HTML page, both built from the ledger alone."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from step_ledger import compare, horizon, record, structure

REFRESH_SECONDS = 3
PAD = " " * 9
OUTCOMES = ("passed", "failed", "errored", "skipped")
EXIT = {"pass": "exit 0", "fail": "exit 1"}


def gather(root: Path) -> dict[str, Any]:
    records = record.read_records(root)
    return {
        "root": root,
        "records": records,
        "horizon": horizon.replay(records),
        "open": record.load_open(root),
        "problems": record.verify(root),
        "structure": structure.summarize(root),
        "goals": record.goals(records),
        "pace": compare.pace(records),
        "harness_changes": record.harness_changes(records),
        "harness_note": record.harness_note(records),
    }


def goal_title(key: str, goals: dict[str, dict[str, Any]]) -> str:
    if key not in goals:
        return f"{key} (written by the LLM, not a human goal)"
    goal = goals[key]
    parent = f", child of {goal['parent']}" if goal.get("parent") else ""
    return f"{key}: {goal['text']} (set by the human{parent})"


def goal_status(goal: dict[str, Any]) -> str:
    level = "level 0" if record.is_level0(goal) else "checkable"
    return f"{'closed' if goal['closed'] else 'open'}, {level}"


def goal_tree_lines(goals: dict[str, dict[str, Any]]) -> list[str]:
    lines: list[str] = []

    def walk(goal_id: str, depth: int) -> None:
        goal = goals[goal_id]
        indent = "  " * depth
        lines.append(f"{indent}{goal_id}  [{goal_status(goal)}]  {goal['text']}")
        for check in goal.get("done_when") or []:
            lines.append(f"{indent}      done when: {check['run']} -> pass")
        if goal["closed"]:
            note = f": {goal['closed']['note']}" if goal["closed"].get("note") else ""
            lines.append(f"{indent}      closed by the human ({goal['closed']['id']}, {goal['closed']['at']}){note}")
        elif record.is_level0(goal) and not goal["children"]:
            lines.append(f"{indent}      needs child goals before any step")
        for child in goal["children"]:
            walk(child, depth + 1)

    for goal_id, goal in goals.items():
        if not goal.get("parent") or goal["parent"] not in goals:
            walk(goal_id, 0)
    return lines


def state_line(h: horizon.Horizon) -> str:
    parts = [f"level {h.level}", f"{h.remaining} step(s) left before the next checkpoint"]
    if h.checkpoint:
        parts.append("CHECKPOINT: waiting for the human")
    if h.must_probe:
        parts.append("next step must be a probe")
    return " | ".join(parts)


def name_of(check: dict[str, Any]) -> str:
    return check.get("name") or record.default_name(check["run"])


def counts(check: dict[str, Any]) -> str:
    files = check.get("tests") or []
    if not files:
        return ""
    return ", ".join(f"{n} {k}" for k in OUTCOMES if (n := sum(f.get(k, 0) for f in files)))


def file_counts(f: dict[str, Any]) -> str:
    return ", ".join(f"{f[k]} {k}" for k in OUTCOMES if f.get(k))


def verdict(check: dict[str, Any]) -> str:
    """What a reader needs, whatever exit code was predicted: did the check go as predicted?"""
    if check["result"] == "broken":
        return "broken"
    return "holds" if check["result"] == check["expect"] else "does not hold"


def how(check: dict[str, Any]) -> str:
    if check["result"] == "broken":
        return check["why"]
    if check["exit"] is None:
        return "timed out"
    return f"exit {check['exit']}, " + ("as predicted" if verdict(check) == "holds" else
                                        f"predicted {EXIT[check['expect']]}")


def predicted_check(check: dict[str, Any]) -> str:
    proves = f" (proves: {check['proves']})" if check.get("proves") else ""
    return f"{name_of(check)} -> {EXIT[check['expect']]}{proves}"


def measured_check(check: dict[str, Any]) -> str:
    tests = f", {counts(check)}" if counts(check) else ""
    return f"{name_of(check)}: {verdict(check).upper() if verdict(check) != 'holds' else 'holds'} " \
           f"({how(check)}, {check['seconds']} s{tests})"


def pace_line(entry: dict[str, Any], pace: dict[str, Any]) -> str:
    parts = [f"{compare.duration(pace['work'])} of work", f"{compare.duration(pace['checking'])} of checks"]
    if pace["after"]:
        parts.append(f"opened {compare.duration(pace['gap'])} after {pace['after']}")
    if entry["actual"].get("sentences"):
        parts.append(f"{entry['actual']['sentences']} file sentence(s) stored")
    return ", ".join(parts)


def file_marks(entry: dict[str, Any]) -> list[tuple[str, str]]:
    """Each file once: ('ok', f) predicted and changed, ('undeclared', f), ('unchanged', f)."""
    predicted, actual = set(entry["predict"]["files"]), set(entry["actual"]["files"])
    marks = [("ok", f) for f in sorted(predicted & actual)]
    marks += [("undeclared", f) for f in sorted(actual - predicted)]
    return marks + [("unchanged", f) for f in sorted(predicted - actual)]


def _status(entry: dict[str, Any]) -> str:
    return f"{len(entry['surprises'])} surprise(s)" if entry["surprises"] else "prediction held"


def _basis(entry: dict[str, Any]) -> list[str]:
    return [f"{key.replace('_', ' ')}: {value}" for key, values in entry["basis"].items() for value in values]


def _alternatives(entry: dict[str, Any]) -> list[str]:
    return [
        f"{a['option']}: rejected because {a['rejected'] or '?'}; revisit if {a['revisit_if'] or '?'}"
        for a in entry["alternatives"]
    ]


# ---------------------------------------------------------------- text tree

LABEL = 19


def _row(label: str, value: str) -> str:
    return f"{PAD}{label:<{LABEL}}{value}"


def test_lines(check: dict[str, Any]) -> list[str]:
    lines = []
    for f in check.get("tests") or []:
        lines.append(_row("", f"  {f['file']}  {file_counts(f)}  {f['seconds']} s  - {f['about']}"))
        lines += [_row("", f"    FAILED {t['name']}: {t['about']}") for t in f["tests"] if t["outcome"] == "failed"]
    return lines


def text(root: Path) -> str:
    g = gather(root)
    lines = [f"step-ledger  {g['root']}", f"state: {state_line(g['horizon'])}",
             "labels: (human) set by you · (LLM) written by the LLM · (measured) by the harness"]
    lines += [f"WARNING ledger {p}" for p in g["problems"]]
    lines += [f"NOTE {g['harness_note']}"] if g["harness_note"] else []
    tree = goal_tree_lines(g["goals"])
    lines += (["goals (set by the human):"] + [f"  {line}" for line in tree]) if tree else [
        "goals: none set by the human yet"]
    if g["open"]:
        step = g["open"]["step"]
        lines.append(f"open:  {g['open']['id']} {step['type']} for {step['goal']} since {g['open']['opened_at']}: "
                     f"{step['decision']}")
    goal = None
    for entry in g["records"]:
        if entry["id"] in g["harness_changes"]:
            lines.append(f"  NOTE {g['harness_changes'][entry['id']]}")
        if entry["kind"] == "resume":
            lines.append(f"  {entry['id']}  resumed (human)" + (f": {entry['note']}" if entry["note"] else ""))
            continue
        if entry["kind"] != "step":
            continue
        if entry["goal"] != goal:
            goal = entry["goal"]
            lines += ["", f"goal {goal_title(goal, g['goals'])}"]
        lines.append(f"  {entry['id']}  {entry['type']:<5}  {_status(entry)}")
        lines.append(_row("pace (measured)", pace_line(entry, g["pace"][entry["id"]])))
        lines += [_row("NOTE", n) for n in g["pace"][entry["id"]]["notes"]]
        lines.append(_row("decision (LLM)", entry["decision"]))
        lines.append(_row("predicted (LLM)", f"files: {', '.join(entry['predict']['files']) or 'none'}"))
        lines += [_row("", f"check: {predicted_check(c)}") for c in entry["predict"]["checks"]]
        lines.append(_row("measured", f"files: {', '.join(entry['actual']['files']) or 'none'}"))
        for check in entry["actual"]["checks"]:
            lines.append(_row("", f"check: {measured_check(check)}"))
            lines += test_lines(check)
        lines += [_row("surprise (measured)", s) for s in entry["surprises"]]
        lines += [_row("basis (LLM)", b) for b in _basis(entry)]
        lines += [_row("rejected (LLM)", a) for a in _alternatives(entry)]
    return "\n".join(lines)


# ---------------------------------------------------------------- HTML page

def _e(value: Any) -> str:
    return html.escape(str(value))


BY = {"human": "human", "llm": "LLM", "measured": "measured"}


def _by(who: str, text: str = "") -> str:
    return f'<span class="by {who}">{_e(text or BY[who])}</span>'


def _list(items: list[str]) -> str:
    if not items:
        return '<p class="none">none</p>'
    return "<ul>" + "".join(f"<li>{_e(i)}</li>" for i in items) + "</ul>"


MARK = {"ok": ("ok", "predicted, changed"), "undeclared": ("bad", "changed, not predicted"),
        "unchanged": ("warn", "predicted, not changed")}
OUTCOME = {"passed": ("ok", "pass"), "failed": ("bad", "FAIL"), "errored": ("broken", "could not run"),
           "skipped": ("warn", "skip")}
VERDICT = {"holds": ("ok", "shows"), "does not hold": ("bad", "does not show"), "broken": ("broken", "says nothing about")}


def _files_block(entry: dict[str, Any]) -> str:
    marks = file_marks(entry)
    if not marks:
        return '<p class="none">no file predicted, none changed</p>'
    rows = "".join(f'<li><span class="pill {MARK[m][0]}">{MARK[m][1]}</span> <code>{_e(f)}</code></li>'
                   for m, f in marks)
    return f'<ul class="plain">{rows}</ul>'


def _tests_block(check: dict[str, Any], key: str) -> str:
    parts = []
    for f in check.get("tests") or []:
        rows = "".join(
            f'<tr><td><span class="pill {OUTCOME[t["outcome"]][0]}">{OUTCOME[t["outcome"]][1]}</span></td>'
            f'<td>{_e(t["about"])}</td><td class="num">{t["seconds"]} s</td>'
            f'<td class="dim"><code>{_e(t["name"])}</code></td></tr>'
            for t in f["tests"]
        )
        summary = file_counts(f)
        opened = " open" if f["failed"] else ""
        parts.append(
            f'<details class="file" id="{_e(key)}:{_e(f["file"])}"{opened}><summary><code>{_e(f["file"])}</code> '
            f'<span class="dim">{_e(f["about"])}</span> <span class="num">{_e(summary)} &middot; {f["seconds"]} s</span>'
            f'</summary><table>{rows}</table></details>'
        )
    return "".join(parts)


def _check_row(check: dict[str, Any], measured: bool, key: str) -> str:
    label = "proves"
    if measured:
        good = verdict(check) == "holds"
        color, label = VERDICT[verdict(check)]
        badge = f'<span class="pill {color}">{verdict(check)}</span>'
        meta = f'{_e(how(check))} &middot; {check["seconds"]} s'
        extra = f' &middot; {_e(counts(check))}' if counts(check) else ""
        failed_output = (f'<pre>{_e(check["tail"])}</pre>'
                         if check["result"] != check["expect"] and check["tail"] else "")
        body = f'<code class="cmd">{_e(check["run"])}</code>{failed_output}{_tests_block(check, key)}'
        opened = "" if good else " open"
    else:
        badge, meta, extra = '<span class="pill wait">pending</span>', f'predicted {EXIT[check["expect"]]}', ""
        body, opened = f'<code class="cmd">{_e(check["run"])}</code>', ""
    proves = f'<div class="dim">{label}: {_e(check["proves"])}</div>' if check.get("proves") else ""
    return (f'<details class="check" id="{_e(key)}"{opened}><summary>{badge} <b>{_e(name_of(check))}</b> '
            f'<span class="dim">{meta}{extra}</span>{proves}</summary>{body}</details>')


def _why_block(entry: dict[str, Any]) -> str:
    return (f'<div class="cols"><div><h4>basis {_by("llm")}</h4>{_list(_basis(entry))}</div>'
            f'<div><h4>alternatives rejected {_by("llm")}</h4>{_list(_alternatives(entry))}</div></div>')


def _step_card(entry: dict[str, Any], pace: dict[str, Any]) -> str:
    surprises = "".join(f"<li>{_e(s)}</li>" for s in entry["surprises"])
    checks = "".join(_check_row(c, True, f"{entry['id']}:check{i}")
                     for i, c in enumerate(entry["actual"]["checks"], 1))
    surprise_block = (f'<h4>surprises {_by("measured", "found by the harness")}</h4>'
                      f'<ul class="surprises">{surprises}</ul>') if surprises else ""
    return f"""<section class="card {'bad' if entry['surprises'] else 'ok'}">
<header><b>{_e(entry['id'])}</b> <span class="tag">{_e(entry['type'])}</span>
<span class="status">{_e(_status(entry))}</span> {_by("measured")}
<span class="when">{_e(entry['opened_at'])} &rarr; {_e(entry['closed_at'])}</span></header>
<h3>{_by("llm", "LLM decision")} {_e(entry['decision'])}</h3>
<div class="dim">{_by("measured", "pace")} {_e(pace_line(entry, pace))}</div>
{"".join(f'<div class="note">{_e(n)}</div>' for n in pace["notes"])}
{surprise_block}
<h4>files {_by("llm", "predicted by the LLM")} {_by("measured", "changed, measured")}</h4>{_files_block(entry)}
<h4>checks {_by("llm", "chosen by the LLM")} {_by("measured", "run by the harness")}</h4>{checks}
{_why_block(entry)}
</section>"""


def _open_card(current: dict[str, Any]) -> str:
    step = current["step"]
    files = "".join(f"<li><code>{_e(f)}</code></li>" for f in step["predict"]["files"]) or "<li>none</li>"
    checks = "".join(_check_row(c, False, f"{current['id']}:open{i}")
                     for i, c in enumerate(step["predict"]["checks"], 1))
    return f"""<section class="card open">
<header><b>{_e(current['id'])}</b> <span class="tag">{_e(step['type'])}</span>
<span class="status">open: acting now</span> <span class="when">since {_e(current['opened_at'])}</span></header>
<h3>{_by("llm", "LLM decision")} {_e(step['decision'])}</h3>
<h4>files it will change {_by("llm", "predicted by the LLM")}</h4><ul class="plain">{files}</ul>
<h4>checks it will run {_by("llm", "chosen by the LLM")}</h4>{checks}
{_why_block(step)}
</section>"""


def _resume_card(entry: dict[str, Any]) -> str:
    note = f": {_e(entry['note'])}" if entry["note"] else ""
    return (f'<section class="card resume"><b>{_e(entry["id"])}</b> {_by("human")} resumed at '
            f'{_e(entry["at"])}{note}</section>')


def _goal_header(key: str, goals: dict[str, dict[str, Any]]) -> str:
    if key in goals:
        goal = goals[key]
        parent = f' <span class="num">child of {_e(goal["parent"])}</span>' if goal.get("parent") else ""
        closed = ' <span class="pill ok">closed</span>' if goal["closed"] else ""
        return (f'<h2 class="goal">goal {_e(key)} {_by("human", "set by you")} '
                f'<span class="text">{_e(goal["text"])}</span>{parent}{closed}</h2>')
    return (f'<h2 class="goal">goal {_by("llm", "written by the LLM, not a human goal")} '
            f'<span class="text">{_e(key)}</span></h2>')


def _timeline(g: dict[str, Any]) -> str:
    """Newest first, cards grouped under their goal; a goal with no step yet still shows."""
    items: list[tuple[str | None, str | None]] = []
    if g["open"]:
        items.append((g["open"]["step"]["goal"], _open_card(g["open"])))
    for entry in reversed(g["records"]):
        if entry["kind"] == "step":
            items.append((entry["goal"], _step_card(entry, g["pace"][entry["id"]])))
        elif entry["kind"] == "resume":
            items.append((None, _resume_card(entry)))
        elif entry["kind"] == "goal":
            items.append((entry["id"], None))
        if entry["id"] in g["harness_changes"]:
            items.append((None, f'<div class="note">{_e(g["harness_changes"][entry["id"]])}</div>'))
    groups: dict[str, list[str]] = {}
    last = ""
    for key, card in items:
        key = last if key is None else key
        groups.setdefault(key, [])
        if card:
            groups[key].append(card)
        last = key
    return "".join(_goal_header(key, g["goals"]) + ("".join(cards) or '<p class="none">no steps yet</p>')
                   for key, cards in groups.items())


def _goal_item(goal_id: str, goals: dict[str, dict[str, Any]], steps: dict[str, int]) -> str:
    goal = goals[goal_id]
    status = (f'<span class="pill ok">closed</span>' if goal["closed"] else '<span class="pill wait">open</span>')
    level = ('<span class="pill warn">level 0</span>' if record.is_level0(goal)
             else '<span class="pill info">checkable</span>')
    parts = [f'<div class="gline"><b>{_e(goal_id)}</b> {status} {level} {_by("human")} {_e(goal["text"])} '
             f'<span class="num">{steps.get(goal_id, 0)} step(s)</span></div>']
    for check in goal.get("done_when") or []:
        parts.append(f'<div class="line"><span class="who">done when</span> <code>{_e(check["run"])}</code> '
                     f'&rarr; pass</div>')
    if goal["closed"]:
        closure = goal["closed"]
        results = " · ".join(measured_check(c) for c in closure.get("checks") or [])
        note = f": {_e(closure['note'])}" if closure.get("note") else ""
        parts.append(f'<div class="line"><span class="who">closed</span> {_by("human")} {_e(closure["id"])} '
                     f'at {_e(closure["at"])}{note}' + (f' {_by("measured")} {_e(results)}' if results else "")
                     + "</div>")
    elif record.is_level0(goal) and not goal["children"]:
        parts.append('<div class="line none">needs child goals before any step can start</div>')
    children = "".join(_goal_item(c, goals, steps) for c in goal["children"])
    return f'<li>{"".join(parts)}{f"<ul>{children}</ul>" if children else ""}</li>'


def _goals_panel(g: dict[str, Any]) -> str:
    goals = g["goals"]
    if not goals:
        return ('<details class="panel" id="goals" open><summary><b>goals</b> <span class="num">none set by '
                'the human yet</span></summary></details>')
    steps: dict[str, int] = {}
    for entry in g["records"]:
        if entry["kind"] == "step":
            steps[entry["goal"]] = steps.get(entry["goal"], 0) + 1
    roots = [gid for gid, goal in goals.items() if not goal.get("parent") or goal["parent"] not in goals]
    closed = sum(1 for goal in goals.values() if goal["closed"])
    return (f'<details class="panel" id="goals" open><summary><b>goals</b> <span class="num">{len(goals)} set by '
            f'the human, {closed} closed</span></summary><ul class="goals">'
            f'{"".join(_goal_item(r, goals, steps) for r in roots)}</ul></details>')


def _changed_by(records: list[dict[str, Any]]) -> dict[str, list[str]]:
    changed: dict[str, list[str]] = {}
    for entry in records:
        if entry["kind"] == "step":
            for path in entry["actual"]["files"]:
                changed.setdefault(path, []).append(entry["id"])
    return changed


def _file_row(entry: dict[str, Any], changed_by: dict[str, list[str]]) -> str:
    path = entry["path"]
    badges = []
    if entry["test"]:
        badges.append(f'<span class="pill info">{len(entry["tests"])} test(s)</span>')
    if path in changed_by:
        badges.append(f'<span class="pill warn">changed by {_e(", ".join(changed_by[path]))}</span>')
    if entry["error"]:
        badges.append(f'<span class="pill bad">{_e(entry["error"])}</span>')
    measured = " · ".join(entry["facts"]) or "no classes, functions, exports or tables found"
    doc = f'<div class="line"><span class="who">code doc</span> {_e(entry["doc"])}</div>' if entry["doc"] else ""
    if entry["llm"]:
        stale = ' <span class="pill warn">stale: file changed since</span>' if entry["llm"]["stale"] else ""
        llm = f'<div class="line"><span class="who llm">LLM</span> {_e(entry["llm"]["text"])}{stale}</div>'
    else:
        llm = '<div class="line none"><span class="who llm">LLM</span> no sentence yet</div>'
    tests = ""
    if entry["tests"]:
        items = "".join(f"<li>{_e(t)}</li>" for t in entry["tests"])
        tests = (f'<details class="tests" id="tests:{_e(path)}"><summary>what the tests check</summary>'
                 f"<ul>{items}</ul></details>")
    return (f'<div class="frow"><div><code>{_e(path.rsplit("/", 1)[-1])}</code> '
            f'<span class="num">{entry["lines"]} lines</span> {" ".join(badges)}</div>'
            f'<div class="line"><span class="who">measured</span> {_e(measured)}</div>{doc}{llm}{tests}</div>')


def _folder(entries: list[dict[str, Any]]) -> dict[str, Any]:
    tree: dict[str, Any] = {"dirs": {}, "files": []}
    for entry in entries:
        node = tree
        for part in Path(entry["path"]).parts[:-1]:
            node = node["dirs"].setdefault(part, {"dirs": {}, "files": []})
        node["files"].append(entry)
    return tree


def _tally(node: dict[str, Any], changed_by: dict[str, list[str]]) -> tuple[int, int, int]:
    files, tests = len(node["files"]), sum(len(e["tests"]) for e in node["files"])
    changed = sum(1 for e in node["files"] if e["path"] in changed_by)
    for child in node["dirs"].values():
        f, t, c = _tally(child, changed_by)
        files, tests, changed = files + f, tests + t, changed + c
    return files, tests, changed


def _render_folder(node: dict[str, Any], prefix: str, changed_by: dict[str, list[str]]) -> str:
    out = []
    for name, child in sorted(node["dirs"].items()):
        label = name
        while not child["files"] and len(child["dirs"]) == 1:
            (sub, child), = child["dirs"].items()
            label += "/" + sub
        path = f"{prefix}{label}/"
        files, tests, changed = _tally(child, changed_by)
        meta = f"{files} file(s)" + (f", {tests} test(s)" if tests else "")
        flag = f' <span class="pill warn">{changed} changed</span>' if changed else ""
        out.append(f'<details class="dir" id="dir:{_e(path)}"><summary><b>{_e(label)}/</b> '
                   f'<span class="num">{meta}</span>{flag}</summary>'
                   f'{_render_folder(child, path, changed_by)}</details>')
    out += [_file_row(e, changed_by) for e in sorted(node["files"], key=lambda e: e["path"])]
    return "".join(out)


def _structure_panel(g: dict[str, Any]) -> str:
    entries = g["structure"]
    if not entries:
        return ""
    changed_by = _changed_by(g["records"])
    test_files = [e for e in entries if e["test"]]
    described = [e for e in entries if e["llm"]]
    stale = sum(1 for e in described if e["llm"]["stale"])
    head = (f"{len(entries)} code files · {len(test_files)} test files with "
            f"{sum(len(e['tests']) for e in test_files)} tests · LLM sentences: {len(described)} "
            f"({stale} stale, {len(entries) - len(described)} missing)")
    return (f'<details class="panel" id="structure" open><summary><b>project structure</b> '
            f'<span class="num">{_e(head)}</span></summary>{_render_folder(_folder(entries), "", changed_by)}'
            f"</details>")


KEEP_STATE = """<script>
const key = "step-ledger:" + location.pathname;
const saved = JSON.parse(localStorage.getItem(key) || "{}");
document.querySelectorAll("details[id]").forEach(d => {
  if (d.id in saved) d.open = saved[d.id];
  d.addEventListener("toggle", () => { saved[d.id] = d.open; localStorage.setItem(key, JSON.stringify(saved)); });
});
addEventListener("beforeunload", () => sessionStorage.setItem(key + ":y", String(scrollY)));
scrollTo(0, Number(sessionStorage.getItem(key + ":y") || 0));
</script>"""


STYLE = """
body{font:14px/1.5 system-ui,sans-serif;margin:0;background:#f4f4f1;color:#222}
.top{position:sticky;top:0;z-index:1;background:#1f2328;color:#fff;padding:10px 20px}
.top .state{font-size:15px;font-weight:600}.top .meta{opacity:.65;font-size:12px}
.warn-bar{background:#b00020;color:#fff;padding:6px 20px}
main{max-width:1050px;margin:12px auto 40px;padding:0 14px}
h2.goal{font-size:13px;text-transform:uppercase;letter-spacing:.04em;color:#666;margin:22px 0 4px}
.card{background:#fff;border-left:6px solid #999;border-radius:8px;padding:12px 16px;margin:10px 0;
 box-shadow:0 1px 2px rgba(0,0,0,.06)}
.card.ok{border-color:#2e7d32}.card.bad{border-color:#c62828}.card.open{border-color:#1565c0}
.card.resume{border-color:#888;color:#555;padding:8px 16px}
.tag{background:#eee;border-radius:4px;padding:0 6px;font-size:12px}
.status{font-weight:600;margin-left:6px}.bad .status{color:#c62828}.ok .status{color:#2e7d32}
.open .status{color:#1565c0}.when{float:right;color:#888;font-size:12px}
h3{margin:6px 0 6px;font-size:16px}
h4{margin:12px 0 4px;font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:#777}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:18px}
ul{margin:0;padding-left:18px}ul.plain{list-style:none;padding:0}ul.plain li{margin:2px 0}
.surprises{background:#fdecea;color:#8a1c1c;padding:6px 8px 6px 26px;border-radius:6px;margin:6px 0}
.pill{display:inline-block;min-width:44px;text-align:center;border-radius:10px;padding:0 8px;font-size:12px;
 font-weight:600}
.pill.ok{background:#e3f1e4;color:#1b5e20}.pill.bad{background:#fbe0e0;color:#b71c1c}
.pill.broken{background:#3a3a3a;color:#fff}
.note{background:#fff3d6;color:#6d4700;border-radius:6px;padding:4px 10px;margin:6px 0;font-size:13px}
.pill.warn{background:#fff3d6;color:#8a5a00}.pill.wait{background:#e3ecf8;color:#0d47a1}
details{margin:4px 0}details.check{border:1px solid #e6e6e2;border-radius:6px;padding:4px 10px}
details summary{cursor:pointer}details.file{margin:4px 0 4px 14px}
.dim{color:#777}.num{color:#555;font-size:12px;margin-left:6px}
code{font-size:12px}code.cmd{display:block;background:#f6f6f3;padding:6px;border-radius:4px;margin:6px 0;
 white-space:pre-wrap;word-break:break-all}
pre{background:#2b2b2b;color:#eee;padding:8px;border-radius:4px;overflow:auto;font-size:12px}
table{border-collapse:collapse;width:100%;margin:4px 0}td{padding:2px 6px;border-top:1px solid #f0f0ec;
 vertical-align:top}td.num{white-space:nowrap}.none{color:#aaa;margin:0}
details.panel{background:#fff;border-radius:8px;padding:10px 16px;margin:12px 0;box-shadow:0 1px 2px rgba(0,0,0,.06)}
details.dir{margin:2px 0 2px 4px;padding-left:10px;border-left:2px solid #ecece7}
.frow{padding:6px 8px;margin:4px 0 4px 14px;border-radius:6px;background:#fafaf8}
.line{font-size:13px;margin:1px 0}.who{display:inline-block;min-width:70px;font-size:11px;color:#888;
 text-transform:uppercase}.who.llm{color:#6a3fb5}.pill.info{background:#ece7f7;color:#4a2a8a}
details.tests{margin-left:74px;font-size:13px}
.by{display:inline-block;font-size:10px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;
 border-radius:3px;padding:0 5px;margin:0 2px;vertical-align:middle}
.by.human{background:#dcefff;color:#0b5a87}.by.llm{background:#efe7fb;color:#5b2ea6}
.by.measured{background:#e4f2e6;color:#1f6b2a}h2.goal .text{text-transform:none;color:#333;font-size:14px}
.top .by{opacity:1}
ul.goals,ul.goals ul{list-style:none;padding-left:18px;margin:4px 0}ul.goals{padding-left:0}
ul.goals ul{border-left:2px solid #ecece7}.gline{margin:6px 0 2px}
"""


def page(root: Path) -> str:
    g = gather(root)
    steps = [r for r in g["records"] if r["kind"] == "step"]
    surprised = sum(1 for r in steps if r["surprises"])
    warnings = "".join(f'<div class="warn-bar">ledger {_e(p)}</div>' for p in g["problems"])
    note = f'<div class="note">{_e(g["harness_note"])}</div>' if g["harness_note"] else ""
    body = _timeline(g) or '<p class="none">no steps yet</p>'
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="{REFRESH_SECONDS}">
<title>step-ledger</title><style>{STYLE}</style></head>
<body><div class="top"><div class="state">{_e(state_line(g['horizon']))}</div>
<div class="meta">{len(steps)} step(s), {surprised} with surprises &middot; {_e(g['root'])} &middot;
newest first &middot; refreshes every {REFRESH_SECONDS} s &middot; harness {record.harness_version()} &middot; labels: {_by("human", "set by you")}
{_by("llm", "written by the LLM")} {_by("measured", "measured by the harness")}</div></div>
{warnings}<main>{note}{_goals_panel(g)}{_structure_panel(g)}{body}</main>{KEEP_STATE}</body></html>
"""


def write(root: Path) -> Path:
    path = root / record.DIR / "view.html"
    path.parent.mkdir(exist_ok=True)
    path.write_text(page(root), encoding="utf-8")
    return path
