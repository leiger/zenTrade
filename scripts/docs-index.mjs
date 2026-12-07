#!/usr/bin/env node
// Regenerate every docs index from frontmatter. Single source of truth = the docs themselves.
//   node scripts/docs-index.mjs           write docs/README.md, CLAUDE.md, AGENTS.md regions
//   node scripts/docs-index.mjs --check   exit 1 if any region is stale (used by docs-lint)
import fs from 'node:fs';
import path from 'node:path';
import { BUCKETS, ROOT, loadDocs, replaceRegion } from './docs-lib.mjs';

const check = process.argv.includes('--check');
const docs = loadDocs();

const esc = (s = '') => String(s).replace(/\|/g, '\\|');
const statusBadge = (fm) => {
  if (fm.type === 'roadmap') return `roadmap · 复核 ${fm.review_by || '未定'}`;
  if (fm.type === 'journal') return fm.date || 'frozen';
  if (fm.status === 'superseded') return `superseded → ${fm.superseded_by || '?'}`;
  if (fm.status === 'shipped')
    return `shipped → ${fm.folded_into ? path.basename(fm.folded_into) : 'archived'}`;
  return fm.status;
};

// ---------- docs/README.md : full index ----------
function fullIndex() {
  const out = [];
  for (const b of BUCKETS) {
    const items = docs.filter((d) => d.bucket === b.dir && d.fm);
    if (!items.length) continue;
    out.push(
      `### ${b.label}`,
      '',
      `> ${b.rule}`,
      '',
      '| 文档 | 何时读 | 状态 |',
      '| --- | --- | --- |'
    );
    for (const d of items) {
      const href = `./${d.docRel.split(path.sep).join('/')}`;
      out.push(
        `| [${esc(d.fm.title)}](${href}) | ${esc(d.fm.read_when)} | ${esc(statusBadge(d.fm))} |`
      );
    }
    out.push('');
  }
  return out.join('\n').trim();
}

// ---------- CLAUDE.md / AGENTS.md : compact routing list ----------
// 刻意用列表而不是表格：这一段每轮都会被加载进上下文，表格的列宽填充会把体积放大好几倍。
function compactIndex() {
  const labels = {
    reference: 'reference — 活文档，必须永远正确',
    decisions: 'decisions — ADR，重开某个技术决策时',
    proposals: 'proposals — 在途设计稿，交付后必须归档'
  };
  const out = [];
  for (const bucket of ['reference', 'decisions', 'proposals']) {
    const items = docs.filter((d) => d.bucket === bucket && d.fm);
    if (!items.length) continue;
    out.push(`**${labels[bucket]}**`, '');
    for (const d of items) {
      const href = `docs/${d.docRel.split(path.sep).join('/')}`;
      out.push(`- [${d.fm.title}](${href}) — ${d.fm.read_when}`);
    }
    out.push('');
  }
  const journal = docs.filter((d) => d.bucket === 'journal').length;
  const archive = docs.filter((d) => d.bucket === 'archive').length;
  out.push(
    '',
    `另有 ${journal} 篇 [journal](docs/journal/)（带日期的讨论 / 回测 / 分析记录，写完即冻结）与 ${archive} 篇 [archive](docs/archive/)（已交付或已被取代，**不代表当前事实**）。完整索引见 [docs/README.md](docs/README.md)。`
  );
  return out.join('\n');
}

// ---------- long docs : in-file table of contents ----------
// GitHub-style anchor slug: lowercase, drop punctuation, spaces -> hyphens. CJK is kept.
const slug = (heading) =>
  heading
    .toLowerCase()
    .replace(/[^\w一-鿿\s-]/g, '')
    .trim()
    .replace(/ /g, '-'); // one hyphen per space, like GitHub — do not collapse runs

function tocFor(doc) {
  const items = [];
  let inFence = false;
  for (const line of doc.text.split('\n')) {
    if (line.startsWith('```')) inFence = !inFence;
    if (inFence) continue;
    const m = /^## (.+)$/.exec(line);
    if (m && m[1].trim() !== '目录') items.push(m[1].trim());
  }
  return items.map((h) => `- [${h}](#${slug(h)})`).join('\n');
}

const targets = [
  [path.join(ROOT, 'docs/README.md'), fullIndex()],
  [path.join(ROOT, 'CLAUDE.md'), compactIndex()],
  [path.join(ROOT, 'AGENTS.md'), compactIndex()],
  ...docs.filter((d) => d.text.includes('<!-- toc:start -->')).map((d) => [d.abs, tocFor(d), 'toc'])
];

let stale = 0;
for (const [file, body, marker] of targets) {
  // 本仓库根目录没有 prettier 等依赖，生成结果原样写入；输出是确定性的，--check 可直接比对。
  const { next } = replaceRegion(file, body, marker ?? 'docs-index');
  if (next === fs.readFileSync(file, 'utf8')) continue;
  stale++;
  if (check) {
    console.error(`索引已过期：${path.relative(ROOT, file)}（运行 npm run docs:index）`);
  } else {
    fs.writeFileSync(file, next);
    console.log(`updated ${path.relative(ROOT, file)}`);
  }
}

if (check && stale) process.exit(1);
if (!check && !stale) console.log('索引已是最新');
