# zenTrade Docs

zenTrade（Next.js 前端 `zentrade-app/` + FastAPI 后端 `zentrade-backend/`）的文档。按需读，不要一次读完。

## 文档怎么分类

**按生命周期分，不按主题分。** 主题目录会把「必须永远正确的规范」和「上线就过期的方案」混在一起，
结果是没人知道哪句话还算数。所以只有五个桶，每个桶一条维护契约：

| 桶 | 契约 |
| --- | --- |
| `reference/` | 活文档。必须永远正确，过时即 bug；就地修改，宁可合并不要新增同类。 |
| `decisions/` | ADR。写下就不改，改变主意就新写一条并把旧条标 `superseded`。 |
| `proposals/` | 在途设计稿与路线图。有时效，交付后必须收敛（见下）。 |
| `journal/` | 带日期的讨论、回测、分析记录。写完即冻结，永不更新——所以它们不会腐烂。 |
| `archive/` | 已交付或已被取代的原稿。可以读，但**不构成当前事实**，不进精简索引。 |

### 三条硬规则

1. **设计稿交付后必须收敛。** 把「以后都要这么做」的部分并进 `reference/`，把「为什么选这个方案」
   写成一条 ADR，原稿移入 `archive/` 并在 frontmatter 里写明 `folded_into`。
   `docs-lint` 会拦住停留在 `proposals/` 的 `shipped` 文档。
2. **文档只描述「现状如何」，永不描述「正在做什么」。** 本仓库是单人仓库，没有 issue 流程：
   正在推进的设计写在 `proposals/`（`status: active`），做完就按第 1 条收敛；
   `reference/` 里不写「计划」「TODO」「下一步」。
3. **路线图必须有 `review_by`。** 路线图是最容易腐烂的一类，没有复核日期就没人为它的过期负责。

### 回测与分析结论写新的 journal

回测报告、数据分析都是某一天、某个口径下的结论。重跑之后**新写一篇带日期的 journal**，
在新文里说明和旧结论的差异，不要回头改旧报告。

### 每篇文档的 frontmatter

```yaml
---
title: 本地开发
type: reference # reference | adr | proposal | roadmap | journal | archive
status: active # 各 type 的合法值见 scripts/docs-lib.mjs
updated: 2026-12-06 # journal 用 date（且文件名以 date 开头）；roadmap 另需 review_by
owner: leiger
read_when: 在本机跑起前后端、拿线上数据做回测时
---
```

- `archive` 必须写去向：`folded_into` / `superseded_by` / `tracked_by` 至少一个。
- `read_when` 是路由信号：人和 AI 都靠它决定「要不要打开这 500 行」，所以写具体的触发场景，
  不要写文档摘要。

### 工具

```bash
npm run docs:index   # 从 frontmatter 重新生成下方索引 + CLAUDE.md / AGENTS.md 的索引区块
npm run docs:lint    # 检查 frontmatter、目录归属、过期、断链、索引是否最新
```

索引**不要手写**——它由 `npm run docs:index` 从各文档的 frontmatter 生成，三处索引同源，不会再漂移。
脚本只用 node 内置模块，不需要先装依赖。

## 索引

<!-- docs-index:start -->

### 活文档 · reference

> 必须永远正确。过时即 bug，就地修改，不新增同类文档。

| 文档 | 何时读 | 状态 |
| --- | --- | --- |
| [Claude Code 工作流](./reference/claude-workflow.md) | 想知道本仓库有哪些 Claude Code skills、各自什么时候用、自动化不能碰的红线，或在新机器上恢复这套工作流时 | active |
| [本地开发与线上数据](./reference/local-dev.md) | 在本机跑起前后端、确认端口与环境变量、或要拿线上历史库在本地跑回测时 | active |
| [Musk Quant 原站算法逆向规格](./reference/musk-quant-strategy-spec.md) | 实现或核对 Musk Quant 的泊松 / bootstrap / VR / 形态比较等计算口径、需要对照原站 bundle 行号时 | active |
| [线上服务器：连接方式与操作规范](./reference/production-server.md) | 要 SSH 到线上服务器看日志、查容器状态、导出线上库，或想知道哪些线上操作可以直接做、哪些必须先问用户时 | active |
| [策略登记表：每条策略的状态、证据与晋级 / 退役条件](./reference/strategy-registry.md) | 新增或调整策略、改某条策略的状态（在用 / 影子 / 退役）、想知道某条策略现在凭什么在用或为什么不在用、或要判断影子记录够不够晋级时 | active |

### 决策 · decisions (ADR)

> 不可变。改变主意就新写一条，把旧条标记 superseded。

| 文档 | 何时读 | 状态 |
| --- | --- | --- |
| [ADR 0001：策略分「在用 / 影子 / 退役」三个状态，没有证据的策略转影子而不是关闭](./decisions/0001-strategy-stages.md) | 想知道为什么策略实例有 stage 字段、为什么没有正期望证据的策略没有被删除或关闭、影子记录为什么比继续回测更重要时 | accepted |

### 在途设计稿 · proposals

> 有时效。交付后把长期规则并入 reference，原稿移入 archive。

| 文档 | 何时读 | 状态 |
| --- | --- | --- |
| [后端加固：行情口径、数据可信度与文档 / skill 体系](./proposals/backend-hardening.md) | 改动 X Monitor / Musk Quant 的策略判断、价格快照、推文计数，或想知道 2026-12 这轮修复为什么这么改时 | active |

### 记录 · journal

> 写完即冻结。文件名带日期，永不更新，只增不改。

| 文档 | 何时读 | 状态 |
| --- | --- | --- |
| [X Monitor 待验证的发推特征线索](./journal/2026-03-23-x-monitor-2.md) | 给条件概率表找候选特征（特斯拉跌幅、SpaceX 发射、周末、董事会后沉默）时；都未验证 | 2026-03-23 |
| [Musk Quant 量化分析模块实现总结](./journal/2026-07-07-musk-quant-implementation.md) | 追溯 Musk Quant 模块 2026-07 首次落地做了什么、页面结构与当时的优化轮次时 | 2026-07-07 |
| [策略回测报告（2026-07-07，last-trade 口径）](./journal/2026-07-07-strategy-backtest.md) | 追溯 X Monitor 四个事件策略与 VR 主仓策略的 7 月回测结论、settlement_no 动态 gap 的来历时（注意价格口径偏乐观） | 2026-07-07 |
| [套利方向筛选与 Polymarket 发推数策略讨论纪要](./journal/2026-12-05-arbitrage-direction.md) | 想知道为什么主攻 Polymarket 发推数市场、思路 A–E 各自的评估与当时的下一步清单时 | 2026-12-05 |
| [策略回测重跑（2026-12-06，评估口径改造后：概率打分、按期统计、留出 30 期）](./journal/2026-12-06-backtest-eval-rerun.md) | 想知道结算 NO 线上参数的回测数字为什么从 −0.75% 变成 +0.12%、模型和市场按整条概率分布打分谁更准、或各策略在最近 30 期留出样本上的表现时 | 2026-12-06 |
| [策略回测重跑（2026-12-06，last-trade 口径，11 月样本）](./journal/2026-12-06-strategy-backtest-rerun.md) | 想知道 7 月回测结论在 11 月新样本上是否还成立、「沉默后爆发」与思路 A 为什么被否定、X Monitor 页面哪些模块没有证据支撑时 | 2026-12-06 |
| [策略回测（2026-12-06，BitQuery 逐笔成交口径，112 期）](./journal/2026-12-06-strategy-backtest-trades.md) | 想知道「结算 NO 动态 gap 全胜」为什么被推翻、112 期样本下各策略的胜率与收益、或逐笔成交估算买卖价的方法与局限时 | 2026-12-06 |
| [找策略的两项测量：越线后的过时挂单、市场定价校准（2026-12-07）](./journal/2026-12-07-crossing-and-calibration.md) | 想知道「越线扫过时挂单」为什么不做、市场价格在哪些价位和时点准或不准、「早期热门区间买 NO」「低价区间买 YES」两条假设在留出样本上的结果时 | 2026-12-07 |
| [线上库导出后的三件事：真实盘口回测、成交估价校准、线上提醒的实际战绩（2026-12-07）](./journal/2026-12-07-snapshot-backtest-and-live-record.md) | 想知道成交估算的买卖价到底准不准、44 期真实盘口口径下各策略的结果、线上历史提醒实际输赢如何、或结算 NO 线上实现的两个 bug 是怎么发现的时 | 2026-12-07 |
| [xtracker 计数停更 12 小时：影子信号和沉默提醒在旧计数上误触发（2026-12-07）](./journal/2026-12-07-xtracker-lag.md) | 想知道 xtracker 的计数能不能当实时数据用、为什么策略评估前要先和市场价格核对一次、或排查某次沉默提醒 / 结算 NO 信号是不是数据延迟造成的时 | 2026-12-07 |

### 归档 · archive

> 已交付或已被取代。可以读，但不构成当前事实。

| 文档 | 何时读 | 状态 |
| --- | --- | --- |
| [结算 NO 提醒下线：默认关闭，保留代码待盘口数据复验](./archive/settlement-no-retire.md) | 追溯结算 NO 当初为什么先被默认关闭、四个处理方案的取舍时；不代表当前实现（现为影子状态） | shipped → strategy-registry.md |
| [X Monitor 模块原始设计方案](./archive/x-monitor-plan.md) | 追溯 X Monitor 最初的数据源架构、后端设计与策略模板为什么这样定时；不代表当前实现 | shipped → x-monitor |

<!-- docs-index:end -->
