#!/usr/bin/env node
// Guard the docs lifecycle rules. Errors fail the run; warnings are the "go look at this" list.
//   node scripts/docs-lint.mjs
import fs from 'node:fs';
import path from 'node:path';
import {
  DIR_OF_TYPE,
  DOCS,
  ROOT,
  STATUS_OF_TYPE,
  daysSince,
  loadDocs,
  missingFields,
  walkDocs
} from './docs-lib.mjs';

const TODAY = new Date().toISOString().slice(0, 10);
const STALE_REFERENCE_DAYS = 90; // 活文档超过这个天数没动，需要人复核一次
const STALE_PROPOSAL_DAYS = 60; // 在途设计稿超过这个天数没动，要么推进要么关掉
const BIG_DOC_LINES = 900; // 超长文档建议拆分
// 允许放在 journal/ 以外的非 Markdown 资产（机器可读的基线文件）；目前没有。
const ASSET_WHITELIST = new Set([]);

const errors = [];
const warnings = [];
const err = (rel, msg) => errors.push(`${rel}: ${msg}`);
const warn = (rel, msg) => warnings.push(`${rel}: ${msg}`);

const docs = loadDocs();

for (const d of docs) {
  const { fm, docRel, rel } = d;

  if (!fm) {
    err(rel, '缺少 frontmatter（title/type/status/owner/read_when）');
    continue;
  }
  const missing = missingFields(fm);
  if (missing.length) err(rel, `frontmatter 缺字段：${missing.join(', ')}`);

  const dir = DIR_OF_TYPE[fm.type];
  if (!dir) {
    err(rel, `未知 type: ${fm.type}（可选 ${Object.keys(DIR_OF_TYPE).join(' / ')}）`);
    continue;
  }
  if (d.bucket !== dir)
    err(rel, `type: ${fm.type} 必须放在 docs/${dir}/，当前在 docs/${d.bucket}/`);

  const allowed = STATUS_OF_TYPE[fm.type];
  if (!allowed.includes(fm.status))
    err(rel, `type: ${fm.type} 的 status 只能是 ${allowed.join(' / ')}，当前是 ${fm.status}`);

  switch (fm.type) {
    case 'reference': {
      if (!fm.updated) err(rel, '活文档必须有 updated');
      else if (daysSince(fm.updated, TODAY) > STALE_REFERENCE_DAYS)
        warn(rel, `活文档 ${daysSince(fm.updated, TODAY)} 天未复核，确认是否仍然正确`);
      break;
    }
    case 'proposal': {
      if (!fm.updated) err(rel, '设计稿必须有 updated');
      if (fm.status === 'shipped' || fm.status === 'superseded')
        err(rel, `已 ${fm.status} 的设计稿必须把长期规则并入 reference/ 后移入 docs/archive/`);
      else if (daysSince(fm.updated, TODAY) > STALE_PROPOSAL_DAYS)
        warn(rel, `在途设计稿 ${daysSince(fm.updated, TODAY)} 天没动，推进或关掉`);
      break;
    }
    case 'roadmap': {
      if (!fm.review_by) err(rel, '路线图必须有 review_by（下次复核日期），否则无人负责它是否过期');
      else if (daysSince(fm.review_by, TODAY) > 0)
        err(rel, `路线图已过复核期（review_by: ${fm.review_by}），复核后更新日期或降级为 archive`);
      break;
    }
    case 'journal': {
      if (!fm.date) err(rel, '记录必须有 date');
      else if (!path.basename(docRel).startsWith(fm.date))
        err(rel, `记录文件名必须以 date（${fm.date}）开头`);
      break;
    }
    case 'archive': {
      if (!fm.superseded_by && !fm.folded_into && !fm.tracked_by)
        err(rel, '归档件必须说明去向：superseded_by / folded_into / tracked_by 至少一个');
      break;
    }
    case 'adr': {
      if (fm.status === 'superseded' && !fm.superseded_by)
        err(rel, 'superseded 的 ADR 必须写明 superseded_by');
      break;
    }
  }

  // 长文档要目录，不要拆分：拆分会打断跨文档按章节号的引用，读者的真实痛点是定位而不是行数。
  if (
    ['reference', 'proposals'].includes(d.bucket) &&
    d.lines > BIG_DOC_LINES &&
    !d.text.includes('<!-- toc:start -->')
  )
    err(rel, `${d.lines} 行超过 ${BIG_DOC_LINES} 行：需加目录区块，再跑 npm run docs:index`);

  // broken relative links
  for (const m of d.text.matchAll(/\]\(([^)\s]+?)(?:#[^)\s]*)?\)/g)) {
    const target = m[1];
    if (/^(https?:|mailto:|#|\/)/.test(target)) continue;
    const abs = path.resolve(path.dirname(d.abs), decodeURI(target));
    if (!fs.existsSync(abs)) err(rel, `断链：${target}`);
  }
}

// stray assets
for (const abs of walkDocs()) {
  const docRel = path.relative(DOCS, abs).split(path.sep).join('/');
  const bucket = docRel.split('/')[0];
  const name = path.basename(abs);
  if (name === '.DS_Store' || name.endsWith('.log')) {
    err(`docs/${docRel}`, '不该出现在 docs/（系统文件或运行日志）');
    continue;
  }
  // journal/ 允许带配套数据（如回测明细），但单个文件超过 1MB 就该放仓库外或走 LFS。
  if (bucket === 'journal') {
    const mb = fs.statSync(abs).size / 1024 / 1024;
    if (mb > 1) warn(`docs/${docRel}`, `${mb.toFixed(1)}MB，建议移出仓库或走 git-LFS`);
    continue;
  }
  if (docRel === 'README.md') continue;
  if (!docRel.endsWith('.md') && !ASSET_WHITELIST.has(docRel))
    err(`docs/${docRel}`, `docs/${bucket}/ 只放 .md；数据与成品放 docs/journal/ 或仓库外`);
}

// generated indexes must be current
const gen = await import('node:child_process');
try {
  gen.execFileSync('node', [path.join(ROOT, 'scripts/docs-index.mjs'), '--check'], {
    cwd: ROOT,
    stdio: 'pipe'
  });
} catch (e) {
  errors.push(String(e.stderr || '').trim() || '索引已过期，运行 npm run docs:index');
}

for (const w of warnings) console.log(`  warn  ${w}`);
for (const e of errors) console.error(`  error ${e}`);
console.log(
  `\ndocs-lint: ${docs.length} 篇文档，${errors.length} 个错误，${warnings.length} 个提醒`
);
if (errors.length) process.exit(1);
