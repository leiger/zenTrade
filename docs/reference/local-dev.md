---
title: 本地开发与线上数据
type: reference
status: active
updated: 2026-12-07
owner: leiger
read_when: 在本机跑起前后端、确认端口与环境变量、或要拿线上历史库在本地跑回测时
---

# 本地开发与线上数据

## 一、启动

首次准备（各做一次）：

```bash
pnpm --dir zentrade-app install
cp zentrade-app/.env.example zentrade-app/.env.local     # 里面的 AUTH_JWT_SECRET 与后端默认值一致
cd zentrade-backend && python3 -m venv venv && ./venv/bin/pip install -r requirements.txt
```

日常启动，二选一：

- **根目录 `npm run dev`**：同时起后端（`dev:api`）和前端（`dev:web`）。
- **Claude Code 预览**：`.claude/launch.json` 里的配置，用 `preview_start` 按名字启动。

| 配置名 | 命令 | 端口 | 说明 |
| --- | --- | --- | --- |
| `zentrade-api` | `npm run dev:api` | 8000 | uvicorn `--reload`，只监听 `127.0.0.1` |
| `zentrade-dev` | `npm run dev:web` | 5175 | `next dev -p 5175`，端口写死，不要改成 3000 或自动端口 |
| `zentrade-prod` | `pnpm --dir zentrade-app start` | 3100（autoPort） | 跑生产构建，需要先 `npm run build` |

要点：

- `dev:api` 在没设 `AUTH_JWT_SECRET` 时用默认的开发密钥；前端中间件用 `zentrade-app/.env.local` 里的同名变量校验登录态，两边必须一致。
- 前端所有页面都要登录。本地库的 `auth_users` 是空的，第一次先去 `http://localhost:5175/register` 注册一个本地账号。注册接口默认关闭（返回 403），只有后端环境变量 `AUTH_ALLOW_REGISTRATION=1` 时开放；`dev:api` 默认带上它，生产不设即为关闭。
- 前端默认请求同源 `/api`（`NEXT_PUBLIC_API_URL` 未设置时的代码默认值，见 `zentrade-app/src/lib/api-base.ts`）。本地由 `zentrade-app/next.config.ts` 的 fallback rewrite 转发到 `API_URL`（默认 `http://127.0.0.1:8000`），WebSocket `/api/xmonitor/ws` 也走这条路；生产由 Nginx 把 `/api/` 直接转给后端。不要把 `NEXT_PUBLIC_API_URL` 设成跨域绝对地址，那样浏览器不带会话 cookie，接口全部 401。
- 后端 `/api/*` 全部要求有效会话（`zentrade-backend/app/security.py` 的 `require_session`，在 `app/main.py` 挂到每个业务路由，含 WebSocket 和 web-push 订阅接口），只有 `/api/auth/login`、`/api/auth/register` 和 `/health` 公开。凭证是登录签发的 JWT，两种带法都认：浏览器的 HttpOnly cookie `zentrade_session`，或 `Authorization: Bearer <token>`。
- 本地用 curl 调接口要先拿 token：`TOKEN=$(npm run -s dev:token)`，再 `curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/api/...`。`dev:token` 用与 `dev:api` 相同的开发密钥签发，只对本地后端有效。
- 后端测试：`npm run test:api`（在 `zentrade-backend/venv` 里跑 pytest，开发依赖放 `zentrade-backend/requirements-dev.txt`）。

## 二、Python 版本

| 环境 | 版本 | 依据 |
| --- | --- | --- |
| 本地 `zentrade-backend/venv` | Python 3.9 | 本机 venv 实际版本 3.9.6 |
| 线上镜像 | Python 3.13 | `zentrade-backend/Dockerfile`：`FROM python:3.13-slim` |

代码和测试都必须在 3.9 下能跑。现有代码在注解里写 `str | None`，靠文件顶部的
`from __future__ import annotations` 加上 `requirements.txt` 里的 `eval_type_backport` 在 3.9 下工作；
注解以外的 3.10+ 语法（`match` 语句、运行时的 `X | Y` 类型表达式）不能用。

## 三、数据库

- 路径由环境变量 `DB_PATH` 决定，默认是 `zentrade-backend/zentrade.db`（`app/database.py`）。
- `*.db` 已在 `.gitignore` 里，仓库不带数据库。新 clone 首次启动后端时自动建表，内容为空。
- 后端启动时会同时开启 X Monitor 与 Musk Quant 两个轮询器，本地后端跑着就会往本地库写推文、快照。
  所以本地库只有「本地后端开着的那段时间」的数据，不能当线上历史用。

### 线上历史库

- 线上后端容器里的库在 `/data/zentrade.db`（`docker-compose.yml`：命名卷 `db-data` 挂到 `/data`，`DB_PATH=/data/zentrade.db`）。
- 服务器上的仓库目录是 `~/zenTrade`（`.github/workflows/deploy.yml` 的部署脚本）。
- 导出可以由 Claude 通过 SSH 在服务器上做（导出本身是只读的，不影响线上服务），连接方式见 [线上服务器](./production-server.md)。
- 用 SQLite 的在线备份导出一份一致的副本（直接拷 `.db` 文件可能缺最近的写入）。下面的做法 2026-12-07 实测过：
  备份写到容器自己的 `/tmp`（不占数据卷），压缩后经 SSH 直接流回本机，877 MB 的库约 2 分钟、传输 88 MB。

  ```bash
  ssh -o BatchMode=yes -o IdentitiesOnly=yes -i ~/.ssh/id_ed25519 root@43.167.202.33 'cd ~/zenTrade && docker compose exec -T backend python -c "
  import sqlite3,sys
  s=sqlite3.connect(\"file:/data/zentrade.db?mode=ro\",uri=True)
  d=sqlite3.connect(\"/tmp/zentrade-export.db\")
  s.backup(d,pages=20000,sleep=0.05)
  print(d.execute(\"PRAGMA integrity_check\").fetchone()[0],file=sys.stderr)
  " && docker compose exec -T backend sh -c "gzip -1 -c /tmp/zentrade-export.db"' > scripts/out/zentrade-export.db.gz
  gunzip scripts/out/zentrade-export.db.gz
  ```

  `scripts/out/` 与 `*.db` 都已 gitignore，不要提交。容器里的 `/tmp/zentrade-export.db` 会留到容器重建；删除它属于改动线上状态，先问用户。

## 四、跑回测

脚本：`scripts/backtest-strategies.py`。它会 import `zentrade-backend/app/quant` 的引擎代码，并联网拉
Polymarket gamma、CLOB 价格历史和 xtracker 推文，所以要用后端 venv 跑：

```bash
zentrade-backend/venv/bin/python scripts/backtest-strategies.py \
  --db /path/to/zentrade-export.db \
  --days 130 --max-events 40 \
  --out scripts/out/backtest_detail.json
```

| 参数 | 默认值 | 含义 |
| --- | --- | --- |
| `--db` | 无 | 含 `quant_price_snapshots` 的 SQLite 库。给了就优先用 bid/ask 快照，缺快照的区间回退 CLOB 最近成交价 |
| `--trades-dir` | 无 | BitQuery 逐笔成交目录（`<slug>.jsonl.gz`）。有文件的市场用成交估算 bid/ask：主动买入的成交价当卖一、主动卖出的当买一。这是估算值，不是盘口；优先级低于快照 |
| `--days` | 130 | 推文历史回溯天数 |
| `--max-events` | 40 | 最多回测的已结算市场数 |
| `--holdout` | 30 | 留出最近 N 期：结果另按 `tune` / `holdout` 各报一遍，参数只看 `tune` 挑，`holdout` 只做验证；0 = 不拆 |
| `--out` | `scripts/out/backtest_detail.json` | 逐笔明细输出路径（`scripts/out/` 已 gitignore） |

逐笔成交用 `scripts/fetch-bitquery-trades.py --slug <event slug>` 拉取，输出到 `scripts/out/bitquery/`（已 gitignore）。
密钥只从环境变量 `BITQUERY_ACCESS_TOKEN` 读；BitQuery 归档从 2025-09-01 起，只有成交、没有盘口。
按实测约每万笔成交消耗 40 点。

读结果和写结论的方法见 `backtest` skill（`.claude/skills/backtest/SKILL.md`）。
