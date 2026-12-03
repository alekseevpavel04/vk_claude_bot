#!/usr/bin/env node
// harness-kit minimal guard, a Claude Code PreToolUse hook (Antigravity reaches it through agy_adapter).
// Installed only in projects that have no protections of their own.
//
//   stdin  {tool_name, tool_input, cwd}        Claude Code hook payload
//   deny   exit 2, reason on stderr
//   ask    exit 0, {"hookSpecificOutput": {"permissionDecision": "ask", ...}} on stdout
//   allow  exit 0, nothing
//
// Settings in .claude/guard.json (all optional): allow_write (extra folders the agent may write),
// protected (extra paths nobody edits but the user), paid (command patterns that cost money),
// deny_commands and ask_commands (extra regexes). Worker repos from .agents/harness.json are writable.
// Everything else is in the rules below, each with the reason it exists.

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(process.env.CLAUDE_PROJECT_DIR ?? path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..'));

const readJson = (f) => { try { return JSON.parse(fs.readFileSync(f, 'utf8')); } catch { return null; } };

// Policy files: an agent that can edit its own guard has no guard.
const PROTECTED = ['.claude/settings.json', '.claude/settings.local.json', '.claude/guard.json', '.claude/hooks/', '.agents/hooks.json', '.agents/agents/', '.agents/harness.json', '.git/hooks/', '.githooks/'];
// Secrets are named in .env.example and read by code, never shown to the model.
const SECRET = /(^|[\s'"=/\\(])(\.env(\.(?!example\b|sample\b|template\b)[\w-]+)?|[\w.-]+\.pem|[\w.-]+\.key|id_rsa|id_ed25519|\.netrc|\.git-credentials|\.credentials\.json|credentials\.json|[\w.-]+\.session)(?=$|[\s'"`;|&)<>])/i;
const PAID = ['modal run', 'modal deploy', 'modal launch', 'runpodctl create', 'runpodctl start', 'sky launch', 'vastai create', 'gcloud compute instances create', 'aws ec2 run-instances', 'az vm create'];

const norm = (p) => {
  let s = String(p ?? '').trim().replace(/^["']|["']$/g, '').replace(/\\/g, '/').replace(/^\/([a-z])\//i, '$1:/').replace(/^\/cygdrive\/([a-z])\//i, '$1:/');
  return process.platform === 'win32' ? s.toLowerCase() : s;
};
const abs = (p, cwd) => {
  const n = norm(p);
  return norm(path.resolve(norm(cwd ?? ROOT), n)).replace(/\/+$/, '');
};
const inside = (p, dir) => p === norm(dir).replace(/\/+$/, '') || p.startsWith(norm(dir).replace(/\/+$/, '') + '/');

function config(root) {
  const cfg = readJson(path.join(root, '.claude', 'guard.json')) ?? {};
  const h = readJson(path.join(root, '.agents', 'harness.json')) ?? {};
  return {
    allowWrite: [...(cfg.allow_write ?? []), ...(h.workers ?? []).map((w) => path.resolve(root, w.path))],
    protectedPaths: [...PROTECTED, ...(cfg.protected ?? [])],
    paid: [...PAID, ...(cfg.paid ?? [])],
    deny: (cfg.deny_commands ?? []).map((r) => new RegExp(r, 'i')),
    ask: (cfg.ask_commands ?? []).map((r) => new RegExp(r, 'i')),
  };
}

function protectedHit(p, root, c) {
  return c.protectedPaths.find((rel) => {
    const full = abs(rel, root);
    return rel.endsWith('/') ? inside(p, full) : p === full;
  });
}

function fileCheck(tool, file, cwd, root, c) {
  const p = abs(file, cwd);
  if (SECRET.test(` ${path.basename(p)} `)) return { action: 'deny', reason: `${tool} on a secrets file ${path.basename(p)}: secrets stay out of the model context; use the variable names from .env.example.` };
  if (tool === 'Read' || tool === 'Grep') {
    if (/\/\.claude\/projects\/.*\.jsonl$|\/\.gemini\/.*\.jsonl$/.test(p) && tool === 'Grep') return { action: 'deny', reason: 'grep on a session transcript (.jsonl): lines run to tens of MB and a greedy match ate the machine memory once; read it with a line-by-line python script with a size limit.' };
    return { action: 'allow' };
  }
  const hit = protectedHit(p, root, c);
  if (hit) return { action: 'deny', reason: `${tool} on ${hit}: policy files are edited by the user only; show the user the exact change.` };
  if (!inside(p, root) && !c.allowWrite.some((d) => inside(p, abs(d, root)))) return { action: 'deny', reason: `${tool} outside the project (${p}): add the folder to allow_write in .claude/guard.json if the user agrees.` };
  return { action: 'allow' };
}

const WRITE_VERB = /(^|[\s;|&(])(>>?|tee|cp|mv|rm|del|erase|rmdir|rd|copy|move|ren|touch|chmod|ln|install|Set-Content|Add-Content|Out-File|Copy-Item|Move-Item|Remove-Item|New-Item|Rename-Item|sed\s+-i|perl\s+-i|git\s+(checkout|restore)\s+--)(?=[\s>]|$)/i;

function commandCheck(cmd, cwd, root, c, agent) {
  const s = cmd.replace(/\s+/g, ' ');
  const deny = (reason) => ({ action: 'deny', reason });
  const ask = (reason, cat) => ({ action: 'ask', reason, cats: [cat] });

  if (/\bagy\b[^|;&]*\s(-p|--print|acp)\b/i.test(s) || /\bgemini\b[^|;&]*\s(-p|--prompt)\b/i.test(s))
    return deny('agy -p / agy acp / gemini -p started by an agent: the personal subscription terms forbid driving the CLI from a harness (issue #1493), the account risks a ban. Use a built-in subagent.');
  if (agent === 'antigravity' && /\bclaude\b[^|;&]*\s(-p|--print)\b/i.test(s))
    return deny('claude -p from Antigravity: an agent does not launch another agent CLI; use the worker subagent in .agents/agents/.');
  if (/git\s+push\b[^;|&]*\s(--force\b|-f\b|--force-with-lease\b|\+\S)/i.test(s)) return deny('force push rewrites the remote history; the user does it by hand if ever.');
  if (/git\s+commit\b[^;|&]*--no-verify|git\s+(-c\s+\S+\s+)?config\s+[^;|&]*core\.hooksPath|git\s+-c\s+core\.hooksPath/i.test(s)) return deny('skipping or moving git hooks turns off the checks the commit relies on.');
  if (/\bgh\s+(auth\s+token|repo\s+delete)\b/i.test(s)) return deny('gh auth token prints a credential, gh repo delete cannot be undone.');
  if (/(^|[\s;|&])(pkill|killall)\b|taskkill\b[^;|&]*\/im\b|Stop-Process\b[^;|&]*-Name\b/i.test(s)) return deny('killing by name hits other sessions and tools; stop a process by its PID.');
  if (/(^|[\s;|&])(printenv|env|set|Get-ChildItem\s+env:|gci\s+env:|ls\s+env:|dir\s+env:)\s*($|[;|&])/i.test(s)) return deny('dumping the environment shows secrets; check one variable by name, e.g. test -n "$NAME".');
  if (SECRET.test(` ${s} `) && !/^\s*(ls|dir|test\s+-[ef]|git\s+(status|check-ignore))\b/i.test(s)) return deny('the command touches a secrets file; secrets stay out of the model context, use the variable names from .env.example.');
  if (/(^|[\s;|&])(grep|rg|egrep|sed|awk|cat|type|Get-Content|gc|Select-String|sls)\b[^;|&]*\.jsonl\b/i.test(s) && /\.claude[\\/]+projects|\.gemini|transcript/i.test(s))
    return deny('grep, sed, awk or cat on a session transcript (.jsonl): lines run to tens of MB and once ate the machine memory; read it with python line by line with a size limit.');
  for (const re of c.deny) if (re.test(s)) return deny(`project rule ${re} in .claude/guard.json`);

  if (WRITE_VERB.test(s)) {
    for (const rel of c.protectedPaths) {
      const full = abs(rel, root);
      const short = rel.replace(/\/$/, '').toLowerCase();
      if (norm(s).includes(full) || norm(s).includes(short)) return deny(`the command writes near ${rel}: policy files are edited by the user only; show the user the exact change.`);
    }
  }

  if (/\bgit\s+push\b/i.test(s)) return ask('git push sends the code out: the user says yes on the exact branch and commits.', 'outbound');
  if (/\bgh\s+(pr\s+(create|merge)|repo\s+create|release\s+create|gist\s+create)\b|\bnpm\s+publish\b|\btwine\s+upload\b|\bdocker\s+push\b|\b(huggingface-cli|hf)\s+upload\b/i.test(s)) return ask('this publishes outside the machine: the user says yes on the exact files.', 'outbound');
  if (/\b(curl|wget)\b[^;|&]*\s(-d|--data\S*|-F|--form|-T|--upload-file|-X\s*(POST|PUT|PATCH|DELETE))\b|Invoke-(WebRequest|RestMethod)\b[^;|&]*-Method\s+(Post|Put|Patch|Delete)/i.test(s)) return ask('the request sends data out: the user checks what goes and where.', 'outbound');
  if (/(^|[\s;|&])(scp|rsync|sftp)\b/i.test(s)) return ask('copying to or from another machine: the user checks the target.', 'outbound');
  const paid = c.paid.find((p) => s.toLowerCase().includes(p.toLowerCase()));
  if (paid) return ask(`"${paid}" costs money: the user says yes on the sum and the cap.`, 'paid');
  if (/(^|[\s;|&])rm\s+(-\w*[rR]\w*|--recursive)\b|Remove-Item\b[^;|&]*-Recurse|(^|[\s;|&])(rmdir|rd)\s+\/s\b|git\s+clean\s+-\w*f|git\s+reset\s+--hard|git\s+checkout\s+--\s+\.|git\s+branch\s+-D\b|git\s+stash\s+(drop|clear)\b/i.test(s))
    return ask('this deletes files or history that may not come back: the user says yes on the exact paths.', 'delete');
  for (const re of c.ask) if (re.test(s)) return ask(`project rule ${re} in .claude/guard.json`, 'project');
  return { action: 'allow' };
}

// A paid run once went out as `python runner.py <pod url> start.sh`: the `modal run` sat in start.sh,
// written a moment before, and the guard saw only the runner. So every local script file named in a
// command (shell, PowerShell, batch, or a .txt fed to a runner) is read and its lines checked like
// commands. Python and JS sources are not: shell patterns misread code.
const SCRIPT_EXT = /\.(sh|bash|zsh|ps1|psm1|cmd|bat|txt)$/i;
function scriptChecks(cmd, cwd, root, c, agent) {
  const out = [];
  const tokens = cmd.match(/"[^"]*"|'[^']*'|[^\s;|&<>]+/g) ?? [];
  for (const t of tokens) {
    const name = t.replace(/^["']|["']$/g, '').replace(/^@/, '');
    if (!SCRIPT_EXT.test(name) || /(^|[\\/])deploy\.sh$/i.test(name)) continue;
    const file = abs(name, cwd);
    let text;
    try {
      if (fs.statSync(file).size > 256_000) continue;
      text = fs.readFileSync(file, 'utf8');
    } catch { continue; }
    for (const line of text.split(/\r?\n/)) {
      if (!line.trim() || /^\s*(#|rem\b|::)/i.test(line)) continue;
      const v = commandCheck(line, cwd, root, c, agent);
      if (v.action !== 'allow') out.push({ ...v, reason: `inside ${path.basename(file)}: ${v.reason}` });
    }
  }
  return out;
}

function strictest(vs) {
  return vs.find((v) => v.action === 'deny') ?? vs.find((v) => v.action === 'ask') ?? { action: 'allow' };
}

export function evaluate(payload, opts = {}) {
  const root = norm(opts.root ?? ROOT);
  const c = opts.cfg ?? config(opts.root ?? ROOT);
  const tool = payload.tool_name ?? '';
  const input = payload.tool_input ?? {};
  const cwd = payload.cwd ?? root;
  const agent = opts.agent ?? process.env.HARNESS_AGENT ?? 'claude';
  if (tool === 'Bash' || tool === 'PowerShell') {
    const cmd = String(input.command ?? '');
    const v = commandCheck(cmd, cwd, root, c, agent);
    if (v.action === 'deny') return v;
    return strictest([v, ...scriptChecks(cmd, cwd, root, c, agent)]);
  }
  if (['Write', 'Edit', 'MultiEdit', 'NotebookEdit'].includes(tool)) return fileCheck('Write', input.file_path ?? input.notebook_path ?? '', cwd, root, c);
  if (tool === 'Read') return fileCheck('Read', input.file_path ?? '', cwd, root, c);
  if (tool === 'Grep' || tool === 'Glob') return input.path ? fileCheck('Grep', input.path, cwd, root, c) : { action: 'allow' };
  return { action: 'allow' };
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  let input = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (d) => { input += d; });
  process.stdin.on('end', () => {
    let v;
    try {
      v = evaluate(JSON.parse(input || '{}'));
    } catch (e) {
      v = { action: 'deny', reason: `guard failed (${e.message}), blocking.` };
    }
    if (v.action === 'deny') {
      process.stderr.write(`guard: ${v.reason}\n`);
      process.exit(2);
    }
    if (v.action === 'ask') {
      process.stdout.write(JSON.stringify({ hookSpecificOutput: { hookEventName: 'PreToolUse', permissionDecision: 'ask', permissionDecisionReason: `guard: ${v.reason}` } }));
    }
    process.exit(0);
  });
}
