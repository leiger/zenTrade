---
name: backtest
description: 跑 scripts/backtest-strategies.py 重放已结算的 Polymarket 马斯克发推数市场，读懂 RESULT_JSON（尤其是价格口径），并把结论写成一篇新的带日期 journal。用户要求「跑回测」「重测策略」「用快照口径验证」时使用。
---

# Backtest — 策略回测与结论落档

## 1. 准备

- 先读 `docs/reference/local-dev.md` 第三、四节：参数含义、线上库怎么导出。
- 有没有线上库决定了结论的可信度：
  - 没有 `--db`：全部用 CLOB 最近成交价，**零价差，结论偏乐观**，只能当方向参考。
  - 有 `--db`：优先用 `quant_price_snapshots` 的 bid/ask，缺快照的市场或时段仍回退最近成交价。
  - 本地 `zentrade-backend/zentrade.db` 只有本地后端开着那段时间的快照，覆盖很少。线上库按 `docs/reference/local-dev.md` 第三节的方法导出（只读备份，规范见 `docs/reference/production-server.md`），放在 `scripts/out/`，不要编造路径。

## 2. 运行

```bash
zentrade-backend/venv/bin/python scripts/backtest-strategies.py \
  --db /path/to/export.db --days 130 --max-events 40 \
  --out scripts/out/backtest_detail.json
```

- 参数以脚本里的 `parse_args()` 为准（运行前看一眼，参数可能已经变了）：`--db`、`--days`（默认 130）、`--max-events`（默认 40）、`--holdout`（默认 30，留出最近 N 期）、`--out`（默认 `scripts/out/backtest_detail.json`，该目录已 gitignore）。
- 脚本会联网拉 gamma / CLOB / xtracker，耗时几分钟；网络失败就如实报告，不要拿半截结果下结论。
- 脚本 import `zentrade-backend/app/quant` 的引擎，必须用后端 venv 的 Python。

## 3. 读 RESULT_JSON

stdout 里 `===== RESULT_JSON =====` 之后是汇总 JSON，逐笔明细写在 `--out` 文件里。先看口径，再看收益：

1. **`price_source`** — 全局价格口径说明。
   - `CLOB last-trade（零价差，偏乐观）`：没给 `--db`。
   - `snapshot bid/ask（缺失回退 CLOB last-trade）`：给了 `--db`，但不代表每个市场都有快照。
2. **`coverage`** — `events_with_snapshots` / `events_total`。只有前者覆盖到的市场才是可成交口径；其余仍是 last-trade，**收益偏乐观**。两数差距大时，结论必须分开写或降级为「方向参考」。
3. **`snapshot_continuity`**（给了 `--db` 才有）— 每个市场的快照数、超过 15 分钟的断档数、最大断档小时数。断档多的市场，快照口径也不可靠。
4. 策略结果：
   - `tail_sweep`、`settle_old` / `settle_new` / `settle_dyn2x` / `settle_dyn2_5x` / `settle_dyn3x`：`n`、`win_rate`、`avg_ret_pct`（NO 侧另有 `avg_no_entry`）。
     这类高价入场策略要看三组数：`win_rate_lower`（胜率的 Wilson 95% 下限）对 `breakeven_win_rate`（打平胜率）——下限不高于打平线就不能说正期望；
     `periods` / `loss_periods`（覆盖几期、几期出现亏损）；`period_avg_ret_pct` ± `period_se_pct`（先在每期内取均值再跨期平均，同一期内的信号高度相关，逐笔的 `n` 会夸大样本量）。
   - `vr`：按 `T-72h/48h/24h/12h` 分组，另分 `vr>=1.2` / `vr<1.2`。均值会被单笔高倍命中左右，同时看 `median_ret_pct`。
   - `center`：中心区间命中率与 `fav_win_rate`。
   - `score`：模型与市场两条概率分布的打分。`logloss_diff` = 模型对数损失 − 市场对数损失，**正数表示模型比市场差**；
     它是每期一个的配对差值，`logloss_diff_se` 是标准误，差值不到 2 倍标准误就写「无差别」。`model_better_pct` 是模型更好的期数占比。
   - `silent`：沉默期统计。比较时用公平对照（`after_resume_next_2h` vs `after_any_post_next_2h`），`legacy_avg_posts_next_2h` vs `baseline_2h` 是 7 月报告的旧口径，会高估。
   - `panic`：只有信号数。
5. **样本量**：`n` 小于 10 的结论只写「样本不足」，不给胜率结论。
6. **`split`** — `tune`（较早的市场）与 `holdout`（最近 `--holdout` 期）各一份同样结构的汇总。
   参数只允许看 `tune` 来挑；`holdout` 只用来验证事先定好的参数，不能在里面比较多组参数再选最好的。
   `tune` 为正、`holdout` 为负的结论按不成立写。

字段名以实际输出为准；脚本改过就以脚本为准，不要套用这里的旧名字。

## 4. 写结论

- **新写一篇** `docs/journal/YYYY-MM-DD-<主题>.md`（日期用运行当天），不要回头改旧报告（例如 `docs/journal/2026-07-07-strategy-backtest.md`）——journal 写完即冻结。
- frontmatter：`type: journal`、`status: frozen`、`date: YYYY-MM-DD`（文件名必须以它开头）、`title`、`owner: leiger`、`read_when`（写具体场景）。
- 正文至少包含：运行命令与参数、`price_source` 与 `coverage` 原样数字、各策略结果表、和上一篇报告结论的差异、哪些结论因样本或口径不足而不成立。
- 写完跑 `npm run docs:index` 与 `npm run docs:lint`，lint 退出码必须为 0。
- 如果结论要改线上策略参数，那是代码改动：写进 `docs/proposals/` 的设计稿或直接和用户确认，不要在回测 skill 里顺手改策略代码。

## 红线

- 本 skill 不提交、**绝不 `git push`**：本仓库 push 到 `main` 会触发 GitHub Actions 部署到线上 VPS。提交与推送由用户决定。
- 回测结果只是历史统计，不构成交易建议；不要基于结果替用户下单或改仓位。
