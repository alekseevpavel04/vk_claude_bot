#!/usr/bin/env node
// harness-kit status line for Claude Code and Antigravity: model, plan limits with the time to reset,
// context fill. Example: "Opus 5.5 · 5h 17% 3h 20m · wk 30% 4d 2h · ⧉ 82%", "gem 5h 53% 3h 20m".
//
// Reads only what the agent passes on stdin; no network, no tokens, no credential files, writes
// nothing. Polling a limits endpoint with a subscription token is what a foreign client does and
// gets an account flagged, so limits come from the agent or are not shown.
//   Claude Code   rate_limits.{five_hour,seven_day,spend_limit}.{used_percentage,resets_at (epoch s)}
//   Antigravity   quota.<bucket>.{used_percentage | remaining_fraction | remaining_percentage,
//                 reset_in_seconds | reset_time | reset_at | resets_at}
// Percentages are the used share; from 70% yellow, from 90% red.
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const RESET = '\x1b[0m';
const SEP = ' · ';
const CTX = '⧉';

const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const clamp = (v) => Math.max(0, Math.min(100, Math.round(v)));

function paint(pct, text) {
  if (pct >= 90) return `\x1b[30;41m ${text} ${RESET}`;
  if (pct >= 70) return `\x1b[30;43m ${text} ${RESET}`;
  return `\x1b[32m${text}${RESET}`;
}

export function usedPct(b) {
  if (num(b.used_percentage) !== null) return clamp(b.used_percentage);
  if (num(b.remaining_fraction) !== null) return clamp(100 - (b.remaining_fraction <= 1 ? b.remaining_fraction * 100 : b.remaining_fraction));
  if (num(b.remaining_percentage) !== null) return clamp(100 - b.remaining_percentage);
  return null;
}

export function resetSeconds(b, nowMs = Date.now()) {
  if (num(b.reset_in_seconds) !== null) return Math.max(0, Math.floor(b.reset_in_seconds));
  const at = b.resets_at ?? b.reset_at ?? b.reset_time;
  if (num(at) !== null) return Math.max(0, Math.floor(((at > 1e12 ? at : at * 1000) - nowMs) / 1000));
  if (typeof at === 'string' && at) {
    const ms = Date.parse(at);
    if (Number.isFinite(ms)) return Math.max(0, Math.floor((ms - nowMs) / 1000));
  }
  return null;
}

export function formatReset(sec) {
  if (sec === null || sec <= 0) return '';
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  if (d > 0) return h > 0 ? `${d}d ${h}h` : `${d}d`;
  if (h > 0) return m > 0 ? `${h}h ${m}m` : `${h}h`;
  return m > 0 ? `${m}m` : '<1m';
}

function label(key) {
  const k = key.toLowerCase();
  const known = { five_hour: '5h', seven_day: 'wk', spend_limit: 'spend', 'gemini-5h': 'gem 5h', gemini_5h: 'gem 5h', 'gemini-weekly': 'gem wk', gemini_weekly: 'gem wk', 'gemini-7d': 'gem wk', '3p-5h': '3p 5h', '3p_5h': '3p 5h', '3p-weekly': '3p wk', '3p_weekly': '3p wk' };
  return known[k] ?? k.replace(/^gemini[-_]/, 'gem ').replace(/[-_](weekly|7d|seven[-_]?day)$/, ' wk').replace(/[-_]+/g, ' ');
}

const rank = (k) => (/5h|five[_-]?hour/i.test(k) ? 1 : /weekly|7d|seven[_-]?day|wk/i.test(k) ? 2 : 3);

function modelLabel(d) {
  const m = d.model;
  if (!m) return '';
  return typeof m === 'string' ? m : m.display_name || m.name || m.id || '';
}

// Claude passes its own windows; Antigravity passes all buckets, of which the ones of the current model family are shown.
function buckets(d, model) {
  if (d.rate_limits && typeof d.rate_limits === 'object') {
    return Object.entries(d.rate_limits).filter(([, v]) => v && typeof v === 'object' && usedPct(v) !== null);
  }
  const q = d.quota;
  if (!q || typeof q !== 'object') return [];
  const all = Object.entries(q).filter(([, v]) => v && typeof v === 'object' && !v.disabled && usedPct(v) !== null);
  const gemini = !model || /gemini/i.test(model);
  const mine = all.filter(([k]) => (gemini ? /gemini|five_hour|seven_day/i.test(k) : !/gemini/i.test(k)));
  return mine.length ? mine : all;
}

function contextPct(d) {
  const cw = d.context_window;
  if (!cw || typeof cw !== 'object') return null;
  if (num(cw.used_percentage) !== null) return clamp(cw.used_percentage);
  if (num(cw.used_percent) !== null) return clamp(cw.used_percent);
  if (num(cw.remaining_percentage) !== null) return clamp(100 - cw.remaining_percentage);
  return null;
}

export function render(d, nowMs = Date.now()) {
  const parts = [];
  const model = modelLabel(d);
  if (model) parts.push(model);
  for (const [k, b] of buckets(d, model).sort(([a], [b2]) => rank(a) - rank(b2) || a.localeCompare(b2))) {
    const pct = usedPct(b);
    const left = formatReset(resetSeconds(b, nowMs));
    parts.push(paint(pct, left ? `${label(k)} ${pct}% ${left}` : `${label(k)} ${pct}%`));
  }
  const ctx = contextPct(d);
  if (ctx !== null) parts.push(paint(ctx, `${CTX} ${ctx}%`));
  return parts.join(SEP);
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  let d = {};
  try { d = JSON.parse(readFileSync(0, 'utf8') || '{}'); } catch { d = {}; }
  const line = render(d);
  if (line) process.stdout.write(line + '\n');
}
