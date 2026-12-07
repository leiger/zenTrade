---
title: 后端加固：行情口径、数据可信度与文档 / skill 体系
type: proposal
status: active
updated: 2026-12-06
owner: leiger
read_when: 改动 X Monitor / Musk Quant 的策略判断、价格快照、推文计数，或想知道 2026-12 这轮修复为什么这么改时
---

# 后端加固：行情口径、数据可信度与文档 / skill 体系

> 起因：[2026-12-05 套利方向讨论](../journal/2026-12-05-arbitrage-direction.md) 定了主攻 Polymarket 发推数市场，
> 2026-12-06 对照代码梳理出 8 类问题。本稿是这轮修复的设计，不含任何新交易动作。

## 一、目标与边界

**目标**：让线上提醒和回测用的是同一套可成交口径，让采集到的数据可以被信任（知道它新不新、全不全）。

**不做**（原因写明，避免以后误以为漏了）：

| 不做的事 | 原因 |
|---|---|
| 沉默期买入 / 卖出的交易动作 | 2026-12-06 重测：公平对照下「沉默后爆发」在发推数量上没有优势（恢复后 2h 6.02 条 vs 任意一条推之后 6.57 条）。价格是否反应过度还没测，测之前不做动作 |
| 条件概率表 | 属于新研究产物，需要线上历史库同步到本地后再做 |
| 直接监控推特的第二数据源 | 需要申请官方接口密钥；本轮只把「对账」的落点准备好 |
| 思路 A 的价格回测 | 依赖线上 `quant_price_snapshots`，等库同步 |
| 前端改动 | 本轮接口只增字段不改语义，前端无需跟进 |

## 二、改动清单

### F1 扫尾策略改用可成交买价

- 现状：`tail_sweep` 用 `yes_price`（最近成交价）判断 YES ≥ 99，另外两个策略 7 月已改盘口价。
- 改为：优先 `yes_ask`，缺失时回退 `yes_price`。提醒文案与 `trigger_data` 里写明用的是哪个口径（`price_source: ask | last`）。
- 位置：`zentrade-backend/app/xmonitor/strategy.py`

### F2 行情新鲜度与单市场失败可见

- 现状：策略用的是最多 5 分钟前的缓存行情，不带时间戳；单个市场拉取失败只打日志，健康状态仍是 ok。
- 改为：
  - `market_data[tid]` 带 `fetched_at`（UTC ISO）。
  - `_run_strategies` 中，行情超过 `MARKET_STALE_SECONDS`（默认 600）时，该市场本轮不传区间给依赖价格的策略（`tail_sweep` / `settlement_no` / `panic_fade`）；`silent_period` 不依赖价格，照常评估。
  - 本轮所有有 `marketLink` 的市场都拉取失败 → 健康状态记 `error`；部分失败 → 状态仍 ok，但 `polymarket_error` 写明失败的市场数。
- 位置：`xmonitor/poller.py`、`xmonitor/clients.py`

### F3 沉默时长按账号算，提醒里带上盘口

- 现状：沉默时长取「当前计数周期内最后一条推」。新周期刚开始、周期内还没推文时为空，提醒会漏。
- 改为：
  - 沉默时长按账号全局最后一条推算：取所有活跃周期的最后一条里最新的那条；都为空时回退 `xmonitor_historical_posts` 里最新的 `created_at`。
  - 提醒的 `trigger_data` 增加 `brackets_snapshot`：当前计数所在区间及其上方相邻两个区间的 `bracket / yes_bid / yes_ask`。只做信息展示，不构成买入建议，文案不变。
  - 顺带修一个节流缺陷：现在任一周期沉默不足阈值就 `reset_all_for_strategy`，会清掉该策略在所有周期的节流。改成只清本周期的键。
- 位置：`xmonitor/strategy.py`、`xmonitor/poller.py`

### F4 快照记录挂单量

- 现状：`quant_price_snapshots` 只有最优买卖价，算不了「卖出时盘口深度够不够」。
- 改为：表增加四列（均可空）：`bid_size`、`ask_size`（最优档数量）、`bid_depth`、`ask_depth`（距最优价 3¢ 以内的累计数量）。
  - 数据来自 Polymarket CLOB 订单簿接口，按 `clob_token_id` 取。**实现前先实测接口形状与批量能力**，以实测为准。
  - 订单簿拉取失败不影响价格快照落库，对应列留空。限并发，单轮总耗时不得拖过快照间隔。
  - 老库用「列不存在才 `ALTER TABLE ADD COLUMN`」迁移，幂等。
  - `GET /api/quant/snapshots` 返回里带上新字段（驼峰）。
- 位置：`quant/clients.py`、`quant/database.py`、`quant/poller.py`、`quant/router.py`
- 不做：亚分钟级采集。思路 B 需要的 1 秒 / 10 秒粒度要接实时流，另开稿。

### F5 快照连续性接口

- 新增 `GET /api/quant/snapshots/health`：每个市场的快照数、首末时间、超过 15 分钟的断档数、最大断档时长、距今最后一次快照的秒数。
- 断档统计逻辑与 `scripts/backtest-strategies.py` 的 `load_snapshot_series` 保持同一口径（15 分钟）。

### F6 推文计数对账

- 现状：计数 = xtracker 推文接口返回条数，没有任何交叉校验；被删的推不留痕。
- 改为：
  - **先实测** xtracker 带日期范围的推文接口有没有单次条数上限。有上限就补分页，没有就在代码注释里写明实测日期与结论。
  - 每轮把「接口返回条数」与同一周期 `stats.total` 比较，不一致时记 warning，并在状态里暴露 `count_mismatch`（两个数都给出）。
  - `xmonitor_historical_posts` 增加两列：`last_seen_at`、`missing_since`。某周期窗口内、库里有但本轮接口没返回的推，`missing_since` 记当前时间；再次出现则清空。
  - 防误标：仅当本轮返回非空、且与 `stats.total` 一致时才执行缺失标记。
- 位置：`xmonitor/poller.py`、`xmonitor/database.py`、`xmonitor/models.py`

### F7 提醒节流持久化

- 现状：节流状态在内存里，后端一重启会把所有提醒重发一遍。
- 改为：启动时从 `xmonitor_alerts` 按 `(strategy_instance_id, tracking_id, bracket)` 取最近一条的时间和条数，灌回节流表。`silent_period` / `panic_fade` 的键不含区间，灌回时按策略类型归并。
- 位置：`xmonitor/strategy.py`、`xmonitor/database.py`、`xmonitor/poller.py`

### F8 后端测试

- 新增 `zentrade-backend/tests/`，pytest，不联网、不依赖真实库。
- 覆盖：区间标签解析、`parse_brackets`、四个策略的触发与不触发、节流与灌回、行情过期时的跳过、泊松与 bootstrap 的基本性质、快照迁移的幂等。
- 开发依赖放 `zentrade-backend/requirements-dev.txt`，不进线上镜像。
- 本地是 Python 3.9、线上 3.13，测试与实现都必须在 3.9 下可跑。

## 三、文档与 skill 体系

照搬 chain-trace-frontend 的方案，去掉与其 GitHub issue 流程绑定的部分。

**文档**：按生命周期分五个桶（`reference / decisions / proposals / journal / archive`），每篇带 frontmatter，
索引由脚本从 frontmatter 生成，`docs:lint` 检查目录归属、过期与断链。契约见 [docs/README.md](../README.md)。

**Skill**（`.claude/skills/`）：

| Skill | 来源 | 用途 |
|---|---|---|
| `verify` | 改写自 chain-trace | 验收流水线：前端 lint + build、后端 pytest、预览冒烟、文档 lint |
| `ui-check` | 改写自 chain-trace | 按 CLAUDE.md 的视觉规范过一遍 UI 改动 |
| `backtest` | 新写 | 跑策略回测并把结论写成一篇 journal |
| `data-health` | 对应 chain-trace 的 `daily-sweep` | 巡检数据源健康、快照连续性、计数对账，加文档 lint |

不搬：`issue-sweep`、`bjgaoleng-*`、`api-drift`、`chain-trace-map`。它们绑定的是多人仓库的 issue / 分支 / OpenAPI 流程，本仓库是单人仓库，没有对应物。

**红线**（写进 skill 与 CLAUDE.md）：本仓库 push 到 `main` 会触发自动部署到线上，任何自动化不得 push。

## 四、验收

1. `zentrade-backend` 下 pytest 全绿。
2. 前端 `lint` 与 `build` 通过（本轮不改前端，作为回归）。
3. `docs:lint` 退出码 0。
4. 本地重启后：`/api/quant/snapshots/health` 有数据且断档数可解释；新快照行带挂单量；X Monitor 状态里推文计数与 `stats.total` 一致或给出 `count_mismatch`。
5. 重启不重发已发过的提醒。
