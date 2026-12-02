"""Check that the entry files of the project are present, small and fresh.

Usage:
  python scripts/harness/state_check.py [--root DIR] [--now YYYY-MM-DDTHH:MM] [--quiet] [--sizes]

Read only, stdlib only. One line per finding, then a verdict; exit 1 on any FAIL.
--quiet prints the verdict line only, --sizes checks sizes only (git pre-commit).
Markers may be Russian or English. Settings: "state_check" in .agents/harness.json
(limits, task_dirs, day_log).

FAIL
  missing  STATE.md, or the NOW.md named on the "Active task:" line of STATE.md;
  size     a file over its limit (below); any rule file over 24,000 bytes, which
           Antigravity truncates without a word;
  state    "Updated:" of STATE.md older than the last "- HH:MM" line of today's
           day log minus 60 minutes (only when a day log is configured);
  now      "Updated:" of the active NOW.md older than the newest file of its task
           folder (briefs/ left out) minus 2 hours;
  rules    "Synced with DECISIONS up to: N" in RULES.md differs from the last
           "## N." heading of DECISIONS.md (only when both exist);
  unsaved  section "Not recorded" of STATE.md is not empty.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
AGY_LIMIT = 24000
LIMITS = {
    "STATE.md": 3072,
    "docs/RULES.md": 12288,
    "RULES.md": 12288,
    "AGENTS.md": 14336,
    "GEMINI.md": 14336,
    "CLAUDE.md": 3072,
}
NOW_LIMIT = 6144
RULE_FILES = ("AGENTS.md", "GEMINI.md", "CLAUDE.md")
TASK_DIRS = ("raw/tasks", "tasks", "docs/tasks")
STATE_LAG = timedelta(minutes=60)
NOW_LAG = timedelta(hours=2)

UPDATED = re.compile(r"^(?:Обновлено|Updated):\s*(\d{4}-\d{2}-\d{2})\s+(\d{1,2}:\d{2})", re.M)
ACTIVE = re.compile(r"^(?:Активная задача|Active task):\s*(.*)$", re.M)
NO_TASK = re.compile(r"^(нет|none|no|-|—)\b", re.I)
RULES_SYNC = re.compile(r"^(?:Сверено с DECISIONS до решения|Synced with DECISIONS up to):\s*(\d+)", re.M)
DECISION_HEAD = re.compile(r"^##\s+(\d+)\.", re.M)
DAY_TIME = re.compile(r"^- (\d{1,2}):(\d{2})\b", re.M)
HEADING = re.compile(r"^(#+)\s+(.*)$")
EMPTY_MARK = re.compile(r"^(пусто|нет|ничего|empty|none|nothing|-)\.?$", re.I)
UNSAVED_TITLES = ("Не записано", "Not recorded")


def settings(root):
    p = root / ".agents" / "harness.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("state_check", {})
    except (OSError, ValueError):
        return {}


def updated_at(text):
    m = UPDATED.search(text)
    return datetime.strptime(f"{m[1]} {m[2]}", "%Y-%m-%d %H:%M") if m else None


def last_decision(text):
    nums = [int(n) for n in DECISION_HEAD.findall(text)]
    return max(nums) if nums else None


def last_day_time(text, day):
    times = [(int(h), int(m)) for h, m in DAY_TIME.findall(text) if int(h) < 24 and int(m) < 60]
    if not times:
        return None
    h, m = max(times)
    return datetime(day.year, day.month, day.day, h, m)


def section(text, titles):
    """Body lines of the first heading starting with one of titles, up to the next heading of the same or higher level."""
    out, level = None, None
    for line in text.splitlines():
        h = HEADING.match(line)
        if h and out is not None and len(h[1]) <= level:
            break
        if out is not None:
            out.append(line)
        elif h and h[2].strip().strip("«»").startswith(titles):
            out, level = [], len(h[1])
    return out


def unsaved_lines(state_text):
    body = section(state_text, UNSAVED_TITLES) or []
    return [s for s in (l.strip() for l in body)
            if s and not EMPTY_MARK.match(s) and not (s.startswith("<!--") and s.endswith("-->"))]


def now_path(root, state_text, cfg):
    """(path or None, error or None) of the NOW.md the "Active task:" line names."""
    m = ACTIVE.search(state_text)
    if m is None:
        return None, "missing line 'Active task: ...' (or 'Активная задача:') in STATE.md"
    value = m[1].strip().strip("`")
    if not value or NO_TASK.match(value):
        return None, None
    named = re.search(r"[\w./\\-]*NOW\.md", value)
    if named:
        return root / named[0].replace("\\", "/"), None
    task = value.split()[0].strip("`(),")
    for d in cfg.get("task_dirs", TASK_DIRS):
        p = root / d / task / "NOW.md"
        if p.exists():
            return p, None
    return None, f"missing NOW.md of the active task {task} (looked in {', '.join(cfg.get('task_dirs', TASK_DIRS))})"


def size_fails(root, cfg):
    fails = []
    limits = {**LIMITS, **cfg.get("limits", {})}
    for rel, limit in limits.items():
        p = root / rel
        if p.exists() and p.stat().st_size > limit:
            fails.append(f"size {rel} is {p.stat().st_size} bytes, limit {limit}")
    for rel in RULE_FILES:
        p = root / rel
        if p.exists() and p.stat().st_size > AGY_LIMIT and limits.get(rel, 0) >= AGY_LIMIT:
            fails.append(f"size {rel} is {p.stat().st_size} bytes, Antigravity truncates rule files over {AGY_LIMIT}")
    now_limit = cfg.get("now_limit", NOW_LIMIT)
    for d in cfg.get("task_dirs", TASK_DIRS):
        for p in sorted((root / d).glob("*/NOW.md")):
            if p.stat().st_size > now_limit:
                fails.append(f"size {p.relative_to(root).as_posix()} is {p.stat().st_size} bytes, limit {now_limit}")
    return fails


def check(root, now, cfg):
    fails, warns = size_fails(root, cfg), []
    state_file = root / "STATE.md"
    if not state_file.exists():
        return fails + ["missing STATE.md"], warns
    state = state_file.read_text(encoding="utf-8")
    now_md, err = now_path(root, state, cfg)
    if err:
        fails.append(err)
    elif now_md is not None:
        check_now(root, now_md, fails)
    check_state_fresh(root, state, now, cfg, fails, warns)
    loose = unsaved_lines(state)
    if loose:
        fails.append(f"unsaved section «Not recorded» in STATE.md has {len(loose)} lines: write them to their files, then empty it")
    check_rules_sync(root, fails)
    return fails, warns


def check_now(root, now_md, fails):
    rel = now_md.relative_to(root).as_posix() if now_md.is_relative_to(root) else str(now_md)
    if not now_md.exists():
        fails.append(f"missing {rel} of the active task")
        return
    upd = updated_at(now_md.read_text(encoding="utf-8"))
    if upd is None:
        fails.append(f"now {rel} has no line 'Updated: YYYY-MM-DD HH:MM'")
        return
    folder = now_md.parent
    newest, newest_path = None, None
    for p in folder.rglob("*"):
        r = p.relative_to(folder)
        if not p.is_file() or r.parts[0] == "briefs" or r == Path("NOW.md") or "__pycache__" in r.parts:
            continue
        m = datetime.fromtimestamp(p.stat().st_mtime)
        if newest is None or m > newest:
            newest, newest_path = m, r.as_posix()
    if newest is not None and upd < newest - NOW_LAG:
        fails.append(f"now {rel} updated {upd:%Y-%m-%d %H:%M}, but {newest_path} changed {newest:%Y-%m-%d %H:%M}: bring NOW.md up to date")


def check_state_fresh(root, state, now, cfg, fails, warns):
    upd = updated_at(state)
    if upd is None:
        fails.append("state STATE.md has no line 'Updated: YYYY-MM-DD HH:MM'")
        return
    pattern = cfg.get("day_log", "raw/days/{YYYY-MM}/{YYYY-MM-DD}.md")
    if not pattern:
        return
    today = now.date()
    day = root / pattern.replace("{YYYY-MM-DD}", f"{today:%Y-%m-%d}").replace("{YYYY-MM}", f"{today:%Y-%m}")
    if not day.parent.parent.exists():
        return
    if not day.exists():
        warns.append(f"day no day log {day.relative_to(root).as_posix()}, STATE.md freshness not checked")
        return
    last = last_day_time(day.read_text(encoding="utf-8"), today)
    if last is not None and upd < last - STATE_LAG:
        fails.append(f"state STATE.md updated {upd:%Y-%m-%d %H:%M}, day log has an entry at {last:%H:%M}: bring STATE.md up to date")


def check_rules_sync(root, fails):
    rules = next((root / r for r in ("docs/RULES.md", "RULES.md") if (root / r).exists()), None)
    dec = next((root / d for d in ("docs/DECISIONS.md", "DECISIONS.md") if (root / d).exists()), None)
    if rules is None or dec is None:
        return
    rel = rules.relative_to(root).as_posix()
    m = RULES_SYNC.search(rules.read_text(encoding="utf-8"))
    if m is None:
        fails.append(f"rules {rel} has no line 'Synced with DECISIONS up to: N'")
        return
    last = last_decision(dec.read_text(encoding="utf-8"))
    if last is not None and last != int(m[1]):
        fails.append(f"rules {rel} is synced to decision {m[1]}, {dec.relative_to(root).as_posix()} ends at {last}: read the new decisions into {rel}")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--now", type=datetime.fromisoformat, default=None)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--sizes", action="store_true", help="size limits only, for the git pre-commit hook")
    a = ap.parse_args()
    root, now = a.root.resolve(), a.now or datetime.now()
    cfg = settings(root)
    if a.sizes:
        fails = size_fails(root, cfg)
        for f in fails:
            print("FAIL", f)
        return 1 if fails else 0
    fails, warns = check(root, now, cfg)
    if not a.quiet:
        print(f"state_check {root.as_posix()} at {now:%Y-%m-%d %H:%M}")
        for f in fails:
            print("FAIL", f)
        for w in warns:
            print("WARN", w)
    first = f"; {fails[0]}" if a.quiet and fails else ""
    print(f"VERDICT: {'FAIL' if fails else 'PASS'} ({len(fails)} fail, {len(warns)} warn{first})")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
