// 文档生命周期工具（docs-index.mjs / docs-lint.mjs）共用的辅助函数。零依赖，只用 node 内置模块。
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
export const DOCS = path.join(ROOT, 'docs');

/** type -> the single directory that type is allowed to live in */
export const DIR_OF_TYPE = {
  reference: 'reference',
  adr: 'decisions',
  proposal: 'proposals',
  roadmap: 'proposals',
  journal: 'journal',
  archive: 'archive'
};

/** type -> allowed status values */
export const STATUS_OF_TYPE = {
  reference: ['active'],
  adr: ['accepted', 'superseded'],
  proposal: ['draft', 'active', 'shipped', 'superseded'],
  roadmap: ['active'],
  journal: ['frozen'],
  archive: ['shipped', 'superseded']
};

export const BUCKETS = [
  {
    dir: 'reference',
    label: '活文档 · reference',
    rule: '必须永远正确。过时即 bug，就地修改，不新增同类文档。'
  },
  {
    dir: 'decisions',
    label: '决策 · decisions (ADR)',
    rule: '不可变。改变主意就新写一条，把旧条标记 superseded。'
  },
  {
    dir: 'proposals',
    label: '在途设计稿 · proposals',
    rule: '有时效。交付后把长期规则并入 reference，原稿移入 archive。'
  },
  {
    dir: 'journal',
    label: '记录 · journal',
    rule: '写完即冻结。文件名带日期，永不更新，只增不改。'
  },
  {
    dir: 'archive',
    label: '归档 · archive',
    rule: '已交付或已被取代。可以读，但不构成当前事实。'
  }
];

const REQUIRED = ['title', 'type', 'status', 'owner', 'read_when'];

/** Minimal frontmatter reader — flat `key: value` pairs only, which is all this schema uses. */
export function parseFrontmatter(text) {
  if (!text.startsWith('---\n')) return null;
  const end = text.indexOf('\n---', 4);
  if (end === -1) return null;
  const fm = {};
  for (const line of text.slice(4, end).split('\n')) {
    const at = line.indexOf(':');
    if (at === -1) continue;
    fm[line.slice(0, at).trim()] = line.slice(at + 1).trim();
  }
  return fm;
}

export function walkDocs(dir = DOCS) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = path.join(dir, e.name);
    return e.isDirectory() ? walkDocs(p) : [p];
  });
}

/** All indexed docs: every docs/**‍/*.md except the generated README. */
export function loadDocs() {
  return walkDocs()
    .filter((p) => p.endsWith('.md') && p !== path.join(DOCS, 'README.md'))
    .map((abs) => {
      const text = fs.readFileSync(abs, 'utf8');
      return {
        abs,
        rel: path.relative(ROOT, abs),
        docRel: path.relative(DOCS, abs),
        bucket: path.relative(DOCS, abs).split(path.sep)[0],
        fm: parseFrontmatter(text),
        lines: text.split('\n').length,
        text
      };
    })
    .sort((a, b) => a.docRel.localeCompare(b.docRel));
}

export function missingFields(fm) {
  return REQUIRED.filter((k) => !fm?.[k]);
}

export function daysSince(dateStr, today) {
  const d = Date.parse(dateStr);
  if (Number.isNaN(d)) return null;
  return Math.floor((Date.parse(today) - d) / 86400000);
}

/** Replace the region between `<!-- <marker>:start -->` and `<!-- <marker>:end -->`. */
export function replaceRegion(file, body, marker = 'docs-index') {
  const START = `<!-- ${marker}:start -->`;
  const END = `<!-- ${marker}:end -->`;
  const text = fs.readFileSync(file, 'utf8');
  const a = text.indexOf(START);
  const b = text.indexOf(END);
  if (a === -1 || b === -1) throw new Error(`${file}: 缺少 docs-index 标记`);
  const next = `${text.slice(0, a + START.length)}\n\n${body}\n\n${text.slice(b)}`;
  return { changed: next !== text, next };
}
