"""Set the Antigravity CLI options a harness-kit project needs, in ~/.gemini/antigravity-cli/settings.json.

    python scripts/harness/agy_settings.py [--workers DIR ...] [--no-sandbox] [--no-survey] [--drop TEXT ...]
                                           [--statusline CMD] [--settings FILE] [--apply]

Without --apply it prints the change and writes nothing. With --apply it keeps a backup next to the
file (settings.json.bak-harness, the first one is never overwritten) and writes.

  --workers     folders outside the project the agent works in: trusted, and write_file rules
                in the form the CLI itself writes (path without the drive letter).
  --no-sandbox  enableTerminalSandbox false. On Windows 11 the AppContainer terminal sandbox
                refused writes on a second drive even inside the workspace and after explicit
                NTFS grants; with it off the PreToolUse hooks of .agents/hooks.json guard every call.
  --drop        remove allow rules containing TEXT (e.g. an old bridge script agy must not run).
  --statusline  set statusLine to this command.
  --no-survey   showFeedbackSurvey false: no "How's the CLI experience" prompt after a task, where a
                stray digit key would answer it instead of going to the conversation.

A key set by this script was gone a few hours later while a session ran, most likely rewritten by the
CLI from its own copy, so apply with Antigravity closed. The adapter compares the file with
expect_agy_settings of .agents/harness.json on every session start and says what drifted.
"""
import argparse
import json
import shutil
import sys
from pathlib import Path

DEFAULT = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"


def plan(s, workers, no_sandbox, drop, statusline, no_survey=False):
    s = json.loads(json.dumps(s))
    if no_survey:
        s["showFeedbackSurvey"] = False
    if no_sandbox:
        s["enableTerminalSandbox"] = False
        if s.get("toolPermission") == "proceed-in-sandbox":
            s["toolPermission"] = "request-review"
    if not workers and not drop:
        if statusline:
            s["statusLine"] = {"type": "command", "command": statusline, "enabled": True}
        return s
    allow = s.setdefault("permissions", {}).setdefault("allow", [])
    allow[:] = [r for r in allow if not any(d in r for d in drop)]
    for w in workers:
        w = w.replace("\\", "/").rstrip("/")
        bare = w[2:] if len(w) > 1 and w[1] == ":" else w
        allow[:] = [r for r in allow if r != f"write_file({w}/)"]
        if f"write_file({bare}/)" not in allow:
            allow.append(f"write_file({bare}/)")
        trusted = s.setdefault("trustedWorkspaces", [])
        win = w.replace("/", "\\") if sys.platform == "win32" else w
        if win not in trusted:
            trusted.append(win)
    if statusline:
        s["statusLine"] = {"type": "command", "command": statusline, "enabled": True}
    return s


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--settings", type=Path, default=DEFAULT)
    ap.add_argument("--workers", nargs="*", default=[])
    ap.add_argument("--no-sandbox", action="store_true")
    ap.add_argument("--drop", nargs="*", default=[])
    ap.add_argument("--statusline")
    ap.add_argument("--no-survey", action="store_true")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    before = json.loads(a.settings.read_text(encoding="utf-8")) if a.settings.exists() else {}
    after = plan(before, a.workers, a.no_sandbox, a.drop, a.statusline, a.no_survey)
    keys = ("enableTerminalSandbox", "toolPermission", "permissions", "trustedWorkspaces", "statusLine", "showFeedbackSurvey")
    for k in keys:
        if before.get(k) != after.get(k):
            print(f"{k}:\n  before {json.dumps(before.get(k), ensure_ascii=False)}\n  after  {json.dumps(after.get(k), ensure_ascii=False)}")
    if before == after:
        print("nothing to change")
        return 0
    if not a.apply:
        print("dry run, nothing written (add --apply)")
        return 0
    if a.settings.exists():
        first = a.settings.with_name(a.settings.name + ".bak-harness")
        bak = first if not first.exists() else a.settings.with_name(a.settings.name + ".bak-harness-prev")
        shutil.copy2(a.settings, bak)
        print("backup", bak)
    a.settings.parent.mkdir(parents=True, exist_ok=True)
    a.settings.write_text(json.dumps(after, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("written", a.settings)
    return 0


if __name__ == "__main__":
    sys.exit(main())
