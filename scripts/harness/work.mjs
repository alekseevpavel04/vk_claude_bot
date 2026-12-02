#!/usr/bin/env node
// Claude Code bridge to a worker repo from .agents/harness.json: one prompt to the worker's headless
// Claude Code session, resumed between rounds.
//
//   node scripts/harness/work.mjs <worker> [--new] [--session NAME] [--file brief.txt] [prompt words...]
//
// The worker runs with its own project settings only (no user CLAUDE.md, skills or hooks) and without
// MCP servers, on the model named in harness.json (a session without an explicit model inherits the
// caller's). Session ids and a log go to runs/work-<worker>/. For an ascii worker the prompt is refused
// if it is not printable ASCII, and the repo is scanned after the round.
// Antigravity does not use this: an agent there may not start an agent CLI (issue #1493); it calls the
// worker subagent .agents/agents/<worker>.md instead.

import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const BAD_CHAR = /[^\t\n\r\x20-\x7E]/g;
const die = (msg, code = 2) => { process.stderr.write(`${msg}\n`); process.exit(code); };

if (process.env.HARNESS_AGENT === 'antigravity') die('refused: in Antigravity a worker round goes to the subagent in .agents/agents/, not through claude -p');
const argv = process.argv.slice(2);
const name = argv.shift();
const cfg = JSON.parse(fs.readFileSync(path.join(ROOT, '.agents', 'harness.json'), 'utf8'));
const worker = (cfg.workers ?? []).find((w) => w.name === name);
if (worker) worker.path = path.resolve(ROOT, worker.path);
if (!worker) die(`usage: node scripts/harness/work.mjs <worker> [--new] [--session NAME] [--file brief.txt] [prompt...]\nworkers: ${(cfg.workers ?? []).map((w) => w.name).join(', ') || 'none in .agents/harness.json'}`);

let fresh = false;
let sessionName = null;
let prompt = null;
const words = [];
while (argv.length) {
  const a = argv.shift();
  if (a === '--new') fresh = true;
  else if (a === '--session') sessionName = argv.shift();
  else if (a === '--file') prompt = fs.readFileSync(argv.shift(), 'utf8');
  else words.push(a);
}
prompt ??= words.join(' ');
if (!prompt.trim()) die('empty prompt');
if (worker.ascii) {
  const bad = [...prompt.matchAll(BAD_CHAR)];
  if (bad.length) die(`refused: prompt has ${bad.length} non-ASCII character(s), first at offset ${bad[0].index}; worker repos take English ASCII`, 3);
}
if (sessionName !== null && !/^[a-z0-9-]+$/.test(sessionName)) die('--session takes lowercase letters, digits and hyphens');

const state = path.join(ROOT, 'runs', `work-${name}`);
fs.mkdirSync(state, { recursive: true });
const sessionFile = path.join(state, sessionName ? `session-${sessionName}.txt` : 'session.txt');
const session = !fresh && fs.existsSync(sessionFile) ? fs.readFileSync(sessionFile, 'utf8').trim() : null;

const args = ['-p', '--output-format', 'stream-json', '--verbose', '--setting-sources', 'project,local', '--strict-mcp-config', '--permission-mode', worker.permission_mode ?? 'acceptEdits'];
args.push('--model', process.env.HARNESS_WORK_MODEL || worker.model || 'opus');
if (session) args.push('--resume', session);

const started = new Date().toISOString();
const run = spawnSync('claude', args, { cwd: worker.path, input: prompt, encoding: 'utf8', maxBuffer: 1 << 28, shell: process.platform === 'win32' });
if (run.error) throw run.error;

const texts = [];
let out = null;
for (const line of run.stdout.split('\n')) {
  if (!line.trim().startsWith('{')) continue;
  let ev;
  try { ev = JSON.parse(line); } catch { continue; }
  if (ev.type === 'assistant') for (const c of ev.message?.content ?? []) if (c.type === 'text' && c.text.trim()) texts.push(c.text.trim());
  if (ev.type === 'result') out = ev;
}
const logLine = (o) => fs.appendFileSync(path.join(state, 'log.jsonl'), `${JSON.stringify(o)}\n`);
if (!out) {
  logLine({ started, prompt, raw_stdout: run.stdout.slice(-20000), stderr: run.stderr, status: run.status });
  die(`worker returned no result (exit ${run.status}).\nstdout: ${run.stdout.slice(-2000)}\nstderr: ${run.stderr.slice(-2000)}`, 4);
}
if (out.session_id) fs.writeFileSync(sessionFile, out.session_id);
logLine({ started, prompt, session_id: out.session_id, is_error: out.is_error, num_turns: out.num_turns, duration_ms: out.duration_ms, cost_usd: out.total_cost_usd, texts });

process.stdout.write(`${texts.join('\n\n---\n\n')}\n\n--- session ${out.session_id} | turns ${out.num_turns} | ${Math.round((out.duration_ms ?? 0) / 1000)} s | error ${out.is_error}\n`);
const requests = texts.join('\n').split('\n').filter((l) => /^\s*NEEDS OPERATOR:/.test(l)).map((l) => l.trim());
process.stdout.write(`--- operator requests: ${requests.length}\n${requests.map((r) => `  ! ${r}\n`).join('')}`);

if (worker.ascii) {
  const st = spawnSync('git', ['-C', worker.path, 'status', '--porcelain', '-z', '--untracked-files=all'], { encoding: 'utf8' });
  const dirty = [];
  for (const rec of (st.stdout ?? '').split('\0')) {
    const rel = rec.slice(3);
    const f = rel && path.join(worker.path, rel);
    if (!f || !fs.existsSync(f) || fs.statSync(f).isDirectory() || fs.statSync(f).size > 2_000_000) continue;
    const buf = fs.readFileSync(f);
    if (!buf.includes(0) && /[^\t\n\r\x20-\x7E]/.test(buf.toString('utf8'))) dirty.push(rel);
  }
  process.stdout.write(`--- ascii scan: ${dirty.length ? `non-ASCII in ${dirty.join(', ')}` : 'clean'}\n`);
  if (dirty.length) process.exit(5);
}
