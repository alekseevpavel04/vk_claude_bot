#!/usr/bin/env node
// harness-kit UserPromptSubmit hook: every user message goes to runs/prompts/YYYY-MM-DD.md with time
// and agent, so a decision said in chat can be found after a compact or in the other agent.
// runs/ is outside git. Prints nothing, never blocks.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(process.env.CLAUDE_PROJECT_DIR ?? path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..'));
try {
  const p = JSON.parse(fs.readFileSync(0, 'utf8') || '{}');
  const text = String(p.prompt ?? '').trim();
  if (text) {
    const now = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    const day = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
    const dir = path.join(ROOT, 'runs', 'prompts');
    fs.mkdirSync(dir, { recursive: true });
    const agent = process.env.HARNESS_AGENT ?? 'claude';
    const body = text.length > 20000 ? `${text.slice(0, 20000)}\n[cut, ${text.length} chars]` : text;
    fs.appendFileSync(path.join(dir, `${day}.md`), `\n## ${pad(now.getHours())}:${pad(now.getMinutes())} ${agent} ${String(p.session_id ?? '').slice(0, 8)}\n\n${body}\n`);
  }
} catch { /* a journal never blocks a message */ }
process.exit(0);
