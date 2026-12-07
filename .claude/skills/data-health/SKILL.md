---
name: data-health
description: zenTrade 数据健康巡检（只读）——后端存活、X Monitor 数据源健康、价格快照连续性、推文计数对账、文档 lint，最后输出一份中文报告。不改任何代码。用户要求「巡检」「数据健康检查」「看看采集正不正常」或定时任务调用时使用。
---

# Data Health — 数据健康巡检

纯巡检：只发 GET 请求、只读数据库、只跑 lint。**不改代码、不改数据、不提交、不 push。**
五个部分都要跑；某一部分失败就在报告里写明失败原因，然后继续下一部分，不要让一处失败吞掉其他部分。

## 0. 巡检对象与鉴权

- **默认巡检本地后端** `http://127.0.0.1:8000`。没在跑就用 `preview_start` 启动 launch 配置 `zentrade-api`。
  本地后端只有它开着那段时间的数据，报告里要写明「本地口径，不代表线上」。
- **鉴权**：先确认现状，不要假设。读 `zentrade-backend/app/main.py`、各 router 是否有 `Depends(...)` 鉴权依赖，
  以及 `zentrade-backend/app/routers/auth.py`。截至 2026-12-06：后端业务接口没有鉴权依赖，登录校验只在
  Next.js 中间件（`zentrade-app/src/middleware.ts`）里做，所以直接 `curl` 后端即可，不需要凭据。
  如果以后加了鉴权：不要编造账号密码，也不要向用户索要真实密码；本地可以按 `auth.py` 的规则注册一个本地测试账号，
  否则就在报告里写「需要鉴权，跳过」。
- **线上**：只有用户在对话里明确要求、并给出域名时才巡检线上，且只发下面列出的 GET。
  不读 `.env.production`，不 SSH 到服务器。
- 只允许 GET。`POST /api/xmonitor/refresh` 会触发外部拉取，属于有副作用的操作，不要调用。

## 1. 后端存活

`curl -s http://127.0.0.1:8000/health` → 期望 `{"status":"ok"}`。失败则后面 2–4 部分都标「后端不可达」，直接跳到第 5 部分。

## 2. 数据源健康（X Monitor）

`GET /api/xmonitor/status`，看：

- `api_health.xtracker` / `api_health.polymarket`：`ok | error | unknown`，以及 `*_error`、`*_last_success`。
  `last_success` 距今超过 10 分钟算异常（轮询器正常应持续成功）。
- `last_polled_at` 距今多久；`active_trackings` 是否为空（为空说明拉不到活跃计数周期）。
- 设计稿 F2 交付后，`polymarket_error` 会写明拉取失败的市场数，原样报出。

## 3. 价格快照连续性（Musk Quant）

优先 `GET /api/quant/snapshots/health`（设计稿 F5 新增，可能尚未上线）：每个市场的快照数、首末时间、
超过 15 分钟的断档数、最大断档时长、距今最后一次快照的秒数。

- 返回 404：报告写「F5 接口未上线」，退回 `GET /api/quant/snapshot-slugs`（每个市场的 `snapshots`、`firstTs`、`lastTs`），
  只能给出覆盖范围，给不出断档数。
- 判定：正在交易的市场，最后一次快照距今超过 15 分钟算采集中断；断档数多的市场单独列出。

## 4. 推文计数对账

依据设计稿 F6（`docs/proposals/backend-hardening.md`）：

- `GET /api/xmonitor/status` 里出现 `count_mismatch` 时，原样给出两个数（接口返回条数 vs `stats.total`）和涉及的周期。
  字段尚不存在就写「F6 未上线，无法对账」，不要自己拼一个口径冒充。
- 本地库可补充只读核对（`sqlite3 'file:zentrade-backend/zentrade.db?mode=ro'`）：`xmonitor_historical_posts` 有
  `missing_since` 列时，统计 `missing_since IS NOT NULL` 的条数（疑似被删的推）。列不存在就跳过。

## 5. 文档巡检

根目录 `npm run docs:lint`：

- **错误**：列出来，并给出修法（重新生成索引用 `npm run docs:index`；`shipped` 的设计稿要收敛进 `archive/`；断链改路径）。本 skill 不动手改。
- **提醒**：过期的 `reference/`、太久没动的 `proposals/` 等，每条一句建议动作（复核 / 推进 / 关掉 / 拆分）。

## 报告（中文，一条消息）

1. **巡检对象** — 本地 / 线上，时间（UTC 与北京时间）。
2. **后端存活** — 一行。
3. **数据源** — xtracker / polymarket 状态表；异常写原因与最后成功时间。
4. **快照连续性** — 每个活跃市场一行：快照数 | 断档数 | 最大断档 | 距今；接口未上线要写明。
5. **计数对账** — 一致 / 不一致（给两个数）/ 无法对账（原因）。
6. **文档** — 全绿一行「文档无问题」，否则错误与提醒清单。
7. **建议动作** — 最多 5 条，按紧急程度排序。

## 红线

- 不改代码、不改数据、不提交。
- **绝不 `git push`**：本仓库 push 到 `main` 会触发 GitHub Actions（`.github/workflows/deploy.yml`）部署到线上 VPS。
