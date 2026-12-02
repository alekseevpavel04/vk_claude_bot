#!/usr/bin/env node
// Makes .claude/skills a link to .agents/skills, so Claude Code and Antigravity read the same skill files.
//
//   node scripts/harness/link_agents.mjs [--root DIR]           create the link if missing
//   node scripts/harness/link_agents.mjs [--root DIR] --check   only verify, exit 1 if missing or wrong
//
// On Windows a directory junction (no admin rights needed), elsewhere a symlink. git would see every
// skill twice through it, so .claude/skills goes to .gitignore. A real .claude/skills folder is
// never moved here: its skills are moved to .agents/skills by hand, after the user's yes.

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const argv = process.argv.slice(2);
const at = argv.indexOf('--root');
const root = at >= 0 ? path.resolve(argv[at + 1]) : path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const target = path.join(root, '.agents', 'skills');
const link = path.join(root, '.claude', 'skills');
const checkOnly = argv.includes('--check');
const norm = (p) => path.resolve(p).replace(/[\\/]+$/, '').toLowerCase();

if (!fs.existsSync(target)) {
  console.log(`missing target ${target}`);
  process.exit(1);
}
let stat = null;
try {
  stat = fs.lstatSync(link);
} catch (err) {
  if (err.code !== 'ENOENT') throw err;
}
if (stat === null) {
  if (checkOnly) {
    console.log(`missing ${link}, run: node scripts/harness/link_agents.mjs`);
    process.exit(1);
  }
  fs.mkdirSync(path.dirname(link), { recursive: true });
  fs.symlinkSync(target, link, process.platform === 'win32' ? 'junction' : 'dir');
  console.log(`created link ${link} -> ${target}`);
  process.exit(0);
}
if (!stat.isSymbolicLink()) {
  console.log(`${link} is a real ${stat.isDirectory() ? 'directory' : 'file'}, not a link to ${target}; move its skills to .agents/skills first`);
  process.exit(1);
}
const points = fs.readlinkSync(link);
if (norm(path.resolve(path.dirname(link), points)) !== norm(target)) {
  console.log(`${link} points to ${points}, expected ${target}`);
  process.exit(1);
}
console.log(`ok ${link} -> ${target}`);
