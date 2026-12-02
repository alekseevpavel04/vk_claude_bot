#!/usr/bin/env node
// harness-kit: Antigravity hook adapter. Runs the project's Claude Code hooks (.claude/settings.json)
// on Antigravity events, so one set of protections and records serves both agents.
//
//   node .claude/hooks/agy_adapter.mjs pre|start|invoke|stop|post     (registered in .agents/hooks.json)
//
//   pre     PreToolUse: Antigravity tool call -> Claude-style payloads -> every matching Claude
//           PreToolUse hook. Exit 2 or permissionDecision deny gives deny, ask gives force_ask
//           (agy's own yes/no prompt; deny under --dangerously-skip-permissions, see askOrDeny),
//           everything else allow, which agy runs with no prompt. A hook that fails gives deny.
//   start   SessionStart hooks; their output (or STATE.md when there is none) is injected.
//   invoke  PreInvocation: UserPromptSubmit hooks with the user's last message, once per message.
//   stop    Stop hooks on the Antigravity transcript converted to the Claude shape, plus the
//           non-ASCII scan of worker repos. A block becomes {decision: continue}, at most twice a turn.
//
// Project settings live in .agents/harness.json (workers, start files, log limit). Policy lives in
// the hooks themselves; this file only translates payloads and maps decisions. Fails closed: an
// unreadable payload, a failing hook or an unknown tool that is not plainly read-only never allows.
// Antigravity protocol: antigravity.google/docs/hooks (stdin JSON, decision JSON on stdout).

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawn, spawnSync, execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(process.env.AGY_ADAPTER_ROOT ?? path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..'));
const CFG = readJson(path.join(ROOT, '.agents', 'harness.json')) ?? {};
const LOG_DIR = path.join(ROOT, CFG.log_dir ?? 'runs/agy_hooks');
// 300 a day ran out by noon on the first day and hid the probe that mattered; tests do not log.
const LOG_PER_DAY = CFG.log_per_day ?? 3000;
const NO_LOG = process.env.HARNESS_NO_LOG === '1';

const pick = (o, keys) => keys.map((k) => o?.[k]).find((v) => typeof v === 'string' && v.length > 0);
const CMD_KEYS = ['CommandLine', 'commandLine', 'command', 'Command', 'cmd'];
const CWD_KEYS = ['Cwd', 'cwd', 'WorkingDirectory', 'workingDirectory'];
const FILE_KEYS = ['TargetFile', 'targetFile', 'AbsolutePath', 'absolutePath', 'FilePath', 'filePath', 'file_path', 'Path', 'path', 'File', 'file'];
const URL_KEYS = ['Url', 'url', 'URL', 'uri', 'Uri'];
const QUERY_KEYS = ['Query', 'query', 'SearchPath', 'searchPath'];

// Tools that only list or ask, with nothing a guard looks at. invoke_subagent and send_message hand a
// brief or a report between sessions; every tool call of the subagent itself comes through here.
const READ_ONLY = /^(list_dir|list_directory|find_by_name|ask_question|ask_user|manage_task|todo|update_plan|update_steps|view_code_item|codebase_search|list_resources|list_skills|read_skill|invoke_subagent|send_message)$/i;

function readJson(file) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')); } catch { return null; }
}

function log(payload, decision) {
  if (NO_LOG) return;
  try {
    fs.mkdirSync(LOG_DIR, { recursive: true });
    const file = path.join(LOG_DIR, `${new Date().toISOString().slice(0, 10)}.jsonl`);
    const n = fs.existsSync(file) ? fs.readFileSync(file, 'utf8').split('\n').length - 1 : 0;
    if (n >= LOG_PER_DAY) return;
    const raw = JSON.stringify(payload);
    fs.appendFileSync(file, JSON.stringify({ t: new Date().toISOString(), decision, payload: raw.length > 4000 ? raw.slice(0, 4000) : payload }) + '\n');
  } catch { /* logging never changes a decision */ }
}

// ---- Claude hooks from .claude/settings.json ----

function bashPath() {
  if (process.env.HARNESS_BASH) return process.env.HARNESS_BASH;
  if (process.platform !== 'win32') return 'bash';
  for (const p of ['C:/Program Files/Git/bin/bash.exe', 'C:/Program Files (x86)/Git/bin/bash.exe']) if (fs.existsSync(p)) return p;
  return 'bash';
}

function matches(matcher, value) {
  if (matcher === undefined || matcher === '' || matcher === '*') return true;
  try { return new RegExp(`^(?:${matcher})$`).test(value); } catch { return matcher === value; }
}

// Command hooks of one event whose matcher fits; the adapter itself is never called back.
function claudeHooks(event, value) {
  const s = readJson(path.join(ROOT, '.claude', 'settings.json')) ?? {};
  const out = [];
  for (const group of s.hooks?.[event] ?? []) {
    if (value !== undefined && !matches(group.matcher, value)) continue;
    for (const h of group.hooks ?? []) {
      if (h.type !== 'command' || !h.command || /agy_adapter/.test(h.command)) continue;
      if ((CFG.skip_hooks ?? []).some((re) => new RegExp(re).test(h.command))) continue;
      out.push(h);
    }
  }
  return out;
}

function runHook(h, payload) {
  const r = spawnSync(bashPath(), ['-c', h.command], {
    input: JSON.stringify(payload),
    encoding: 'utf8',
    cwd: ROOT,
    timeout: (h.timeout ?? 60) * 1000,
    windowsHide: true,
    env: { ...process.env, CLAUDE_PROJECT_DIR: ROOT, HARNESS_AGENT: 'antigravity' },
  });
  let json = null;
  const text = (r.stdout ?? '').trim();
  if (text.startsWith('{')) { try { json = JSON.parse(text); } catch { /* plain text */ } }
  return { status: r.error ? -1 : r.status, stdout: text, stderr: (r.stderr ?? '').trim(), json, error: r.error?.message };
}

// Text a hook gives the model: additionalContext of the JSON form, or plain stdout.
const hookContext = (r) => (r.json ? r.json.hookSpecificOutput?.additionalContext ?? r.json.systemMessage ?? '' : r.stdout);

// ---- tool calls ----

// Antigravity tool call -> Claude Code style payloads.
function translate(name, args, cwd) {
  const n = name.toLowerCase();
  if (n.startsWith('mcp')) return [{ tool_name: `mcp__${name.replace(/^mcp_+/i, '')}`, tool_input: args }];
  const cmd = pick(args, CMD_KEYS);
  if (cmd) {
    const c = pick(args, CWD_KEYS) ?? cwd;
    // The shell behind run_command is PowerShell on Windows; check as both, the stricter wins.
    return [
      { tool_name: 'Bash', tool_input: { command: cmd }, cwd: c },
      { tool_name: 'PowerShell', tool_input: { command: cmd }, cwd: c },
    ];
  }
  const url = pick(args, URL_KEYS);
  if (url || /url|web|fetch/.test(n)) return [{ tool_name: 'WebFetch', tool_input: { url: url ?? JSON.stringify(args) } }];
  const file = pick(args, FILE_KEYS);
  if (/search|grep/.test(n)) return [{ tool_name: 'Grep', tool_input: { path: file ?? pick(args, QUERY_KEYS) ?? '.', pattern: pick(args, ['Query', 'query', 'pattern', 'Pattern']) ?? '' }, cwd }];
  if (file && /view|read|open/.test(n)) return [{ tool_name: 'Read', tool_input: { file_path: file }, cwd }];
  if (file && /write|create|replace|edit|delete|remove|move|rename|copy/.test(n)) {
    const content = pick(args, ['CodeContent', 'Content', 'content', 'ReplacementContent', 'Replacement', 'new_string']) ?? '';
    return [{ tool_name: /create|write/.test(n) ? 'Write' : 'Edit', tool_input: { file_path: file, content }, cwd }];
  }
  return null;
}

// true if an ancestor agy runs with --dangerously-skip-permissions, false if an agy ancestor runs
// without it, null if none could be read. Only called on gates, which are rare.
function skipsPermissions() {
  if (process.env.AGY_ADAPTER_PARENT_CMD !== undefined) return /--dangerously-skip-permissions/.test(process.env.AGY_ADAPTER_PARENT_CMD);
  try {
    let lines;
    if (process.platform === 'win32') {
      const ps = `$p=${process.pid}; for($i=0;$i -lt 6;$i++){ $w=Get-CimInstance Win32_Process -Filter "ProcessId=$p"; if(-not $w){break}; $w.Name + '|' + $w.CommandLine; $p=$w.ParentProcessId }`;
      lines = execFileSync('powershell', ['-NoProfile', '-Command', ps], { encoding: 'utf8', timeout: 10000, windowsHide: true }).split(/\r?\n/);
    } else {
      lines = [];
      let pid = process.pid;
      for (let i = 0; i < 6 && pid > 1; i++) {
        const row = execFileSync('ps', ['-o', 'ppid=,comm=,args=', '-p', String(pid)], { encoding: 'utf8' }).trim();
        const m = /^(\d+)\s+(\S+)\s+(.*)$/.exec(row);
        if (!m) break;
        lines.push(`${path.basename(m[2])}|${m[3]}`);
        pid = Number(m[1]);
      }
    }
    const agy = lines.filter((l) => /^agy(\.exe)?\|/i.test(l) || /antigravity/i.test(l.split('|')[0]));
    log({ mode: 'ancestors', chain: lines.filter(Boolean).map((l) => l.slice(0, 300)) }, agy.length ? 'found' : 'none');
    if (!agy.length) return null;
    return agy.some((l) => /--dangerously-skip-permissions/.test(l));
  } catch {
    return null;
  }
}

// ---- gates: the user answers in Antigravity's own prompt ----
//
// A hook's allow runs the call with no prompt, force_ask always prompts ("Always Allow" does not lift
// it). So agy started without --dangerously-skip-permissions asks only on gates. That flag approves
// every prompt, force_ask included (a git push went out that way in the first live probe), so under
// it, or when the parent cannot be read, a gate is refused and the start note tells the user to
// restart without the flag.
const NO_FLAG = 'Restart agy without --dangerously-skip-permissions: ordinary actions run without prompts anyway, and a gate like this one gets a yes/no prompt.';

function askOrDeny(reason) {
  const skip = skipsPermissions();
  if (skip === false) return { decision: 'force_ask', reason };
  const mode = skip === null ? 'agy flags unknown' : '--dangerously-skip-permissions';
  return { decision: 'deny', reason: `${reason} Refused: this session shows no permission prompts (${mode}). Tell the user in one line: ${NO_FLAG}` };
}

// ---- worker repos: English ASCII only, when the project says so ----

// A worker path may be relative to the project root (../repo), so one harness.json serves every machine.
const WORKERS = (CFG.workers ?? []).map((w) => ({ ...w, path: path.resolve(ROOT, String(w.path)).replace(/\\/g, '/') }));
const norm = (p) => String(p ?? '').replace(/\\/g, '/').replace(/^\/([a-z])\//i, '$1:/').replace(/\/+$/, '').toLowerCase();
const workerOf = (p) => WORKERS.find((w) => norm(p) === norm(w.path) || norm(p).startsWith(norm(w.path) + '/'));
const BAD_CHAR = /[^\t\n\r\x20-\x7E]/;

function touchedWorkers(args, cwd) {
  const hit = new Set();
  for (const v of [cwd, pick(args, CWD_KEYS), pick(args, FILE_KEYS)]) { const w = v && workerOf(v); if (w) hit.add(w); }
  const cmd = norm(pick(args, CMD_KEYS) ?? '');
  for (const w of WORKERS) {
    const base = path.basename(w.path).toLowerCase().replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    if (cmd.includes(norm(w.path)) || new RegExp(`(^|[\\s/"'])${base}(\\b|$)`).test(cmd)) hit.add(w);
  }
  return [...hit];
}

function strings(v, out = []) {
  if (typeof v === 'string') out.push(v);
  else if (Array.isArray(v)) v.forEach((x) => strings(x, out));
  else if (v && typeof v === 'object') Object.values(v).forEach((x) => strings(x, out));
  return out;
}

// The worker's own ascii guard if it has one (the same one its git hook runs), else the built-in check.
function asciiCheck(w, toolName, args) {
  if (!w.ascii) return null;
  const own = w.ascii_guard && path.join(w.path, w.ascii_guard);
  if (own && fs.existsSync(own)) {
    const payload = { hook_event_name: 'PreToolUse', tool_name: toolName, tool_input: { ...args, command: pick(args, CMD_KEYS), file_path: pick(args, FILE_KEYS) }, cwd: w.path };
    const r = spawnSync(process.execPath, [own], { input: JSON.stringify(payload), encoding: 'utf8', cwd: w.path, timeout: 15000 });
    if (r.status === 2) return r.stderr.trim();
    if (r.status !== 0) return `${w.path}: ascii guard failed (${r.status}), blocking.`;
    return null;
  }
  const bad = strings(args).find((s) => BAD_CHAR.test(s));
  return bad ? `${w.path}: non-ASCII text in the call (${JSON.stringify(bad.match(BAD_CHAR)[0])} in "${bad.slice(0, 60)}").` : null;
}

// Changed and untracked text files of a worker that hold non-ASCII characters.
function asciiScan(w) {
  const own = w.ascii_guard && path.join(w.path, w.ascii_guard);
  if (own && fs.existsSync(own)) {
    const r = spawnSync(process.execPath, [own, '--scan'], { encoding: 'utf8', cwd: w.path, timeout: 60000 });
    return r.status === 0 ? null : (r.stdout + r.stderr).trim().slice(0, 1500);
  }
  const st = spawnSync('git', ['-C', w.path, 'status', '--porcelain', '-z', '--untracked-files=all'], { encoding: 'utf8', timeout: 30000 });
  if (st.status !== 0) return null;
  const dirty = [];
  for (const rec of st.stdout.split('\0')) {
    const rel = rec.slice(3);
    if (!rel || rec.startsWith(' D') || rec.startsWith('D ')) continue;
    const f = path.join(w.path, rel);
    try {
      if (fs.statSync(f).size > 2_000_000) continue;
      const buf = fs.readFileSync(f);
      if (buf.includes(0)) continue;
      const lines = buf.toString('utf8').split('\n');
      const i = lines.findIndex((l) => BAD_CHAR.test(l));
      if (i >= 0) dirty.push(`${rel}:${i + 1}`);
    } catch { /* deleted or unreadable */ }
  }
  return dirty.length ? `non-ASCII in ${dirty.slice(0, 20).join(', ')}` : null;
}

// ---- modes ----

function decide(payload) {
  const call = payload.toolCall ?? {};
  const name = String(call.name ?? '');
  const args = call.args && typeof call.args === 'object' ? call.args : {};
  const cwd = payload.workspacePaths?.[0] ?? ROOT;
  if (!name) return { decision: 'deny', reason: 'agy_adapter: no tool name in the hook payload, blocking.' };
  if (READ_ONLY.test(name)) return { decision: 'allow' };
  // An agent reran a refused write with BypassSandbox: a protection that said no is not stepped around.
  if (Object.entries(args).some(([k, v]) => /bypass/i.test(k) && (v === true || /^"?true"?$/i.test(String(v))))) {
    return { decision: 'deny', reason: 'agy_adapter: running outside the sandbox (BypassSandbox) is refused. The sandbox said no, which is a rule that fired: tell the user in one line what is blocked and why.' };
  }
  const checks = translate(name, args, cwd);
  if (!checks) return askOrDeny(`agy_adapter: tool ${name} has no guard mapping, the user decides.`);
  for (const w of touchedWorkers(args, cwd)) {
    const why = asciiCheck(w, checks[0].tool_name, args);
    if (why) return { decision: 'deny', reason: `${why} Worker repos take English ASCII only: write there in English.` };
  }
  let gate = null;
  for (const p of checks) {
    const payloadC = { session_id: payload.conversationId ?? null, hook_event_name: 'PreToolUse', cwd: p.cwd ?? cwd, ...p };
    for (const h of claudeHooks('PreToolUse', p.tool_name)) {
      const r = runHook(h, payloadC);
      if (r.status === 2) return { decision: 'deny', reason: r.stderr || `hook refused: ${h.command}` };
      if (r.status !== 0) return { decision: 'deny', reason: `agy_adapter: hook failed (${r.error ?? `exit ${r.status}`}), blocking: ${h.command.slice(0, 160)} ${r.stderr.slice(0, 300)}` };
      const d = r.json?.hookSpecificOutput?.permissionDecision ?? (r.json?.decision === 'block' ? 'deny' : null);
      const why = r.json?.hookSpecificOutput?.permissionDecisionReason ?? r.json?.reason ?? '';
      if (d === 'deny') return { decision: 'deny', reason: why || `hook refused: ${h.command}` };
      if (d === 'ask') gate = gate ?? (why || `hook asks: ${h.command}`);
    }
  }
  return gate ? askOrDeny(gate) : { decision: 'allow' };
}

function startWatchdog() {
  if (!CFG.watchdog) return;
  const file = path.join(ROOT, CFG.watchdog);
  if (!fs.existsSync(file)) return;
  const [cmd, args] = file.endsWith('.ps1')
    ? ['powershell', ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', file, '-Start']]
    : [process.execPath, [file]];
  spawn(cmd, args, { detached: true, stdio: 'ignore', windowsHide: true }).unref();
}

function startContext(payload) {
  const notes = [];
  for (const h of claudeHooks('SessionStart', 'startup')) {
    const r = runHook(h, { session_id: payload.conversationId ?? null, hook_event_name: 'SessionStart', source: 'startup', cwd: ROOT });
    if (r.status === 0 && hookContext(r)) notes.push(hookContext(r));
  }
  if (!notes.length) {
    for (const rel of CFG.start_files ?? ['STATE.md']) {
      const f = path.join(ROOT, rel);
      if (fs.existsSync(f)) notes.push(`--- ${rel} ---\n${fs.readFileSync(f, 'utf8').slice(0, 3500)}`);
    }
  }
  const head = CFG.start_note ?? 'Project hooks run through agy_adapter. Start with AGENTS.md section 1.';
  const drift = settingsDrift();
  const flag = skipsPermissions() === true ? `This agy runs with --dangerously-skip-permissions, so gates (push, delete, paid runs) will be refused. Tell the user in one line at the start: ${NO_FLAG}` : '';
  return [head, ...(drift ? [drift] : []), ...(flag ? [flag] : []), ...notes].join('\n');
}

// The CLI may rewrite its settings file from its own copy, and a key set earlier silently goes away
// (the terminal sandbox came back on that way). Only the keys named in expect_agy_settings are read.
function settingsDrift() {
  const want = CFG.expect_agy_settings;
  if (!want || !Object.keys(want).length) return '';
  const file = process.env.HARNESS_AGY_SETTINGS ?? path.join(os.homedir(), '.gemini', 'antigravity-cli', 'settings.json');
  const have = readJson(file) ?? {};
  const off = Object.entries(want).filter(([k, v]) => JSON.stringify(have[k]) !== JSON.stringify(v));
  if (!off.length) return '';
  const list = off.map(([k, v]) => `${k} is ${JSON.stringify(have[k] ?? null)}, expected ${JSON.stringify(v)}`).join('; ');
  return `Antigravity settings drifted: ${list}. Tell the user in one line and give the command: close Antigravity, then python scripts/harness/agy_settings.py --no-sandbox --no-survey --apply.`;
}

const userText = (s) => String(s ?? '').replace(/^[\s\S]*<USER_REQUEST>/, '').replace(/<\/USER_REQUEST>[\s\S]*$/, '').trim();

// PreInvocation fires more than once a turn, so one message goes to the prompt hooks once.
function promptHook(payload) {
  const text = userText(payload.lastUserInput);
  if (!text) return '';
  const mark = path.join(LOG_DIR, 'last_prompt.json');
  const seen = readJson(mark) ?? {};
  const key = String(payload.conversationId ?? 'x');
  const sig = `${text.length}:${text.slice(0, 200)}:${text.slice(-200)}`;
  if (seen[key] === sig) return '';
  seen[key] = sig;
  fs.mkdirSync(LOG_DIR, { recursive: true });
  fs.writeFileSync(mark, JSON.stringify(seen));
  const notes = [];
  for (const h of claudeHooks('UserPromptSubmit')) {
    const r = runHook(h, { session_id: payload.conversationId ?? null, hook_event_name: 'UserPromptSubmit', prompt: text, cwd: ROOT });
    if (r.status === 2 || r.json?.decision === 'block') notes.push(`A project hook objects to this message: ${r.json?.reason ?? r.stderr}`);
    else if (r.status === 0 && hookContext(r)) notes.push(hookContext(r));
  }
  return notes.join('\n');
}

// Antigravity transcript -> the Claude transcript shape, so Stop hooks read one format.
const unq = (v) => { if (typeof v !== 'string') return v; try { return JSON.parse(v); } catch { return v; } };
export function claudeEntries(file) {
  if (!file || !fs.existsSync(file)) return [];
  const out = [];
  for (const line of fs.readFileSync(file, 'utf8').split('\n')) {
    if (!line.trim() || line.length > 2_000_000) continue;
    let r;
    try { r = JSON.parse(line); } catch { continue; }
    const ts = r.created_at;
    if (r.type === 'USER_INPUT') {
      const text = userText(r.content);
      if (text) out.push({ type: 'user', timestamp: ts, message: { role: 'user', content: text } });
    } else if (r.type === 'PLANNER_RESPONSE') {
      const parts = [];
      if (String(r.content ?? '').trim()) parts.push({ type: 'text', text: String(r.content) });
      for (const c of r.tool_calls ?? []) {
        const a = Object.fromEntries(Object.entries(c.args ?? {}).map(([k, v]) => [k, unq(v)]));
        const cmd = pick(a, CMD_KEYS);
        const file = pick(a, FILE_KEYS);
        if (cmd) parts.push({ type: 'tool_use', name: 'Bash', input: { command: cmd } });
        else if (file && /write|edit|replace/i.test(c.name)) parts.push({ type: 'tool_use', name: /edit|replace/i.test(c.name) ? 'Edit' : 'Write', input: { file_path: file } });
      }
      if (parts.length) out.push({ type: 'assistant', timestamp: ts, message: { role: 'assistant', content: parts } });
    }
  }
  return out;
}

function stopCheck(payload) {
  const reasons = [];
  for (const w of WORKERS.filter((x) => x.ascii)) {
    const dirty = asciiScan(w);
    if (dirty) reasons.push(`Worker repo ${w.path} has non-ASCII text, rewrite it in English: ${dirty}`);
  }
  const hooks = claudeHooks('Stop');
  // A turn may be pushed back at most twice; then the stop goes through and the log keeps the reason.
  const entries = claudeEntries(payload.transcriptPath);
  const lastUser = [...entries].reverse().find((e) => e.type === 'user')?.message.content ?? '';
  const convo = String(payload.conversationId ?? 'x').replace(/[^\w-]/g, '');
  const mark = path.join(LOG_DIR, `stop_${convo}.json`);
  const state = readJson(mark) ?? {};
  const turn = `${lastUser.length}:${lastUser.slice(0, 200)}`;
  const tries = state.turn === turn ? state.tries : 0;
  if (hooks.length && entries.length) {
    const tmp = path.join(os.tmpdir(), `agy_turn_${process.pid}.jsonl`);
    fs.writeFileSync(tmp, entries.map((e) => JSON.stringify(e)).join('\n') + '\n');
    try {
      for (const h of hooks) {
        const r = runHook(h, { session_id: payload.conversationId ?? null, hook_event_name: 'Stop', transcript_path: tmp, stop_hook_active: tries > 0, cwd: ROOT });
        if (r.status === 2) reasons.push(r.stderr);
        else if (r.json?.decision === 'block') reasons.push(r.json.reason ?? 'a Stop hook blocked the stop');
      }
    } finally {
      fs.rmSync(tmp, { force: true });
    }
  }
  if (!reasons.length || tries >= 2) return {};
  fs.mkdirSync(LOG_DIR, { recursive: true });
  fs.writeFileSync(mark, JSON.stringify({ turn, tries: tries + 1 }));
  return { decision: 'continue', reason: reasons.join('\n') };
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  const mode = process.argv[2] ?? 'pre';
  let input = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (d) => { input += d; });
  process.stdin.on('end', () => {
    let payload = {};
    let out;
    try {
      payload = JSON.parse(input || '{}');
      if (mode === 'start') {
        startWatchdog();
        out = { injectSteps: [{ systemMessage: { systemMessage: startContext(payload) } }] };
      } else if (mode === 'invoke') {
        const note = promptHook(payload);
        out = note ? { injectSteps: [{ systemMessage: { systemMessage: note } }] } : {};
      } else if (mode === 'stop') {
        out = stopCheck(payload);
      } else if (mode === 'post') {
        out = {};
      } else {
        out = decide(payload);
      }
    } catch (e) {
      out = mode === 'pre' ? { decision: 'deny', reason: `agy_adapter failed (${e.message}), blocking.` } : {};
    }
    log({ mode, ...payload }, out.decision ?? mode);
    process.stdout.write(JSON.stringify(out));
    process.exit(0);
  });
}
