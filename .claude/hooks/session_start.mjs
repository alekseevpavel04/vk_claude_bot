#!/usr/bin/env node
// harness-kit SessionStart hook for Claude Code (Antigravity gets the same text through agy_adapter start).
// Prints the start order, STATE.md and the verdict of scripts/harness/state_check.py; the agent sees it as context.
import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(process.env.CLAUDE_PROJECT_DIR ?? path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..'));
let source = 'startup';
try { source = JSON.parse(fs.readFileSync(0, 'utf8') || '{}').source ?? source; } catch { /* no payload */ }

const now = new Date();
const pad = (n) => String(n).padStart(2, '0');
const stamp = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}`;
const out = [`[start] ${stamp} (${source}). Read STATE.md, then NOW.md of the active task, then docs/RULES.md (AGENTS.md section 1).`];
if (source === 'compact') out.push('Context was compacted: what the conversation knew and the files do not is lost; restore from the files.');

const state = path.join(ROOT, 'STATE.md');
out.push(fs.existsSync(state) ? `--- STATE.md ---\n${fs.readFileSync(state, 'utf8').slice(0, 3500)}` : 'STATE.md is missing.');

const check = path.join(ROOT, 'scripts', 'harness', 'state_check.py');
if (fs.existsSync(check)) {
  for (const py of ['python', 'python3', 'py']) {
    const r = spawnSync(py, [check, '--root', ROOT, '--quiet'], { encoding: 'utf8', timeout: 15000, windowsHide: true });
    if (r.error) continue;
    out.push(`state_check: ${(r.stdout || r.stderr).trim()}`);
    break;
  }
}
process.stdout.write(out.join('\n') + '\n');
